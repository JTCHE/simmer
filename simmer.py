"""simmer - cook Houdini caches and renders, with a full-screen progress view.

Runs under hython. Point it at a .hip plus a TOP network, File Cache SOPs or
USD Render ROPs, and it cooks them while it draws a live board in the console:
frames written, percentage, last frame time, RAM, VRAM, elapsed and ETA, with
the tail of the Houdini output (sent to --log) below it.

Progress is read from the filesystem (the cache files as they appear), not from
Houdini's own reporting. That is the only signal that is identical for a File
Cache ROP cook, a TOP network cook, batched or unbatched work items, in-process
or out-of-process schedulers.

Usage:
    hython simmer.py --hip scene.hip --top /obj/geo1/cache_all
    hython simmer.py --hip scene.hip --rop /obj/geo1/mycache --rop /obj/geo1/other
    hython simmer.py --hip scenes_dir --render /stage --exclude /stage/usdrender_final
"""

import os
import subprocess
import sys
import tempfile
import threading
import time

from simmerlib.cli import parse_args

if __name__ == "__main__" and len(sys.argv) < 2:
    parse_args(["--help"])
try:
    import hou
except ImportError:
    sys.exit("simmer runs under hython: use simmer.bat, simmer.exe or 'hython simmer.py'.")

from simmerlib.caches import Target, cook_rops, cook_top, resolve_nodes, top_parallel, top_wedge, wedge_targets
from simmerlib.display import Board, Screen, fmt_duration, run_line, watch
from simmerlib.renders import (RenderTarget, choose_version, cook_renders, is_render_rop,
                               resolve_renders, retarget_version)
from simmerlib.scene import (apply_frame_range, apply_overrides, apply_variables, force_set, newest_hip,
                            save_override_copy, warn_if_wrong_houdini)
from simmerlib.system import (enable_vt_mode, houdini_gui_running, keep_awake,
                             suppress_crash_dialogs)


EXIT_INTERRUPTED = 130


def start_follower(command):
    """Start the --follow command at below-normal priority, so it never slows the cook."""
    if not command:
        return None
    lowPriority = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    return subprocess.Popen(command, shell=True, creationflags=lowPriority,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main(argv):
    enable_vt_mode()
    suppress_crash_dialogs()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

    args = parse_args(argv)
    args.hip = newest_hip(args.hip)
    warn_if_wrong_houdini(args.hip)
    keep_awake()

    print("\nLoading %s" % args.hip)
    hou.hipFile.load(args.hip, suppress_save_prompt=True, ignore_load_warnings=True)
    if args.env:
        apply_variables(args.env)
    if args.set:
        apply_overrides(args.set)

    top_nodes, rop_nodes = resolve_nodes(args.top, args.rop)
    render_nodes = resolve_renders(args.render, args.exclude)
    if render_nodes and houdini_gui_running():
        print("  WARNING: the Houdini GUI is open. It holds GPU memory: Karma then"
              " runs slower, and can crash (segmentation fault). Close it first.")
    if args.frames:
        apply_frame_range(top_nodes + rop_nodes + render_nodes, *args.frames)
    if args.step:
        for node in top_nodes + rop_nodes + render_nodes:
            force_set(node.parm("f3"), max(1, args.step))
            print("  step %s = %d" % (node.path(), max(1, args.step)))

    # A Wedge TOP that pushes a parameter cooks each node once per value: one board row per value.
    top_wedge_spec = top_wedge(hou.node(args.top)) if args.top else None
    top_targets = wedge_targets(top_nodes, top_wedge_spec) if top_wedge_spec else [Target(n) for n in top_nodes]
    rop_targets = wedge_targets(rop_nodes, args.wedge) if args.wedge else [Target(n) for n in rop_nodes]
    render_targets = [RenderTarget(n) for n in render_nodes]
    if render_targets and not args.keep_version:
        picked = choose_version(render_targets)
        if picked is None:
            print("  no single version folder in the render outputs: rendering where the scene says")
        else:
            current, chosen = picked
            if chosen != current:
                changed = set()
                # A ROP named directly reads its paths from the LOP network
                # around it, so retarget that whole network.
                networks = {n.parent() if is_render_rop(n) else n
                            for n in (hou.node(p) for p in args.render)}
                for network in networks:
                    changed.update(retarget_version(network, current, chosen))
                print("  version %s -> %s (%d parms)" % (current, chosen, len(changed)))
                render_targets = [RenderTarget(n) for n in render_nodes]
            else:
                print("  version %s" % chosen)
    targets = top_targets + rop_targets + render_targets
    if not targets:
        raise SystemExit("Nothing to cook.")

    print("\n  %s" % os.path.basename(args.hip))
    for target in targets:
        print("    %-24s %d-%d (%d frames)  %s"
              % (target.name, target.frames[0], target.frames[-1], target.total,
                 target.directory))
    print("    %-24s %d frames total" % ("", sum(t.total for t in targets)))

    if args.dry_run:
        for target in targets:
            print("    %-24s %d already on disk" % (target.name, target.count_on_disk()))
        return 0

    # Render targets pick their own version, so their files on disk are a resume.
    on_disk = [t for t in top_targets + rop_targets if t.count_on_disk()]
    if on_disk and not args.allow_existing:
        # An overnight run must never replace a finished cache by accident,
        # e.g. a version slider left on the version the scene reads.
        print("\n  REFUSED: these caches already have files on disk:")
        for target in on_disk:
            print("    %-24s %d/%d  %s" % (target.name, target.count_on_disk(),
                                          target.total, target.directory))
        print("  Use a new version, or pass --allow-existing to write over them"
              " (also needed to resume a run).")
        return 2

    if args.top and (args.set or args.frames):
        # TOP work items cook out of process and load the .hip from disk, so
        # overrides made only in memory would never reach them.
        print("  overrides saved to %s" % save_override_copy(args.hip))

    # Full screen when a person watches the console; one plain status line per change
    # with --no-tui, or when the output goes to a pipe or a file.
    screen = None
    if sys.stdout.isatty() and not args.no_tui:
        screen = Screen(args.log or os.path.join(tempfile.gettempdir(), "simmer.log"))
    header = "%s  %d targets" % (os.path.basename(args.hip), len(targets))
    state_path = (screen.log_path + ".state.json") if screen is not None else None
    parallel = top_parallel(hou.node(args.top)) if args.top else 1
    board = Board(targets, header, screen, state_path, parallel)
    if screen is not None:
        for target in targets:
            print(run_line(target))
    stop = threading.Event()
    watcher = threading.Thread(target=watch, args=(board, stop), daemon=True)
    watcher.start()

    follower = start_follower(args.follow)
    status = 0
    failure = None
    try:
        if args.top:
            cook_top(args.top)
        if rop_targets:
            cook_rops(rop_targets, args.resume_parm, args.resume_dop)
        if render_targets:
            cook_renders(render_targets, args.interleave)
    except KeyboardInterrupt:
        status = EXIT_INTERRUPTED
        print("\n  Stopped by user.")
    except Exception as err:
        status = 1
        failure = "FAILED: %s" % err
        print("\n  " + failure)
    finally:
        stop.set()
        watcher.join(timeout=5.0)
        if follower is not None:
            # Give it time to show the last frames, then stop it.
            try:
                follower.wait(timeout=60)
            except subprocess.TimeoutExpired:
                follower.terminate()
        if screen is not None:
            screen.close()
            if status == EXIT_INTERRUPTED:
                print("\n  Stopped by user.")
            if failure:
                print("\n  " + failure)
            print("  log: %s" % screen.log_path)

    done = sum(t.done for t in targets)
    total = sum(t.total for t in targets)
    board.save_state(time.time(), force=True)
    elapsed = board.previous_elapsed + time.time() - board.started_at
    print("  %d/%d frames in %s" % (done, total, fmt_duration(elapsed)))
    if status == 0 and done < total:
        # The cook can report success while writing other files than the ones
        # expected (another version, another range): count that as a failure.
        status = 1
        for target in targets:
            if target.remaining:
                print("  MISSING: %s has %d/%d frames in %s"
                      % (target.name, target.done, target.total, target.directory))
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
