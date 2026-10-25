"""simmer - watch Houdini caches cook, from the terminal.

Runs under hython. Point it at a .hip plus either a TOP network or one or more
File Cache SOPs, and it cooks them while drawing a live per-cache progress
board: frames written, percentage, last frame time, RAM, elapsed and ETA.

Progress is read from the filesystem (the cache files as they appear), not from
Houdini's own reporting. That is the only signal that is identical for a File
Cache ROP cook, a TOP network cook, batched or unbatched work items, in-process
or out-of-process schedulers.

Usage:
    hython simmer.py --hip scene.hip --top /obj/geo1/cache_all
    hython simmer.py --hip scene.hip --rop /obj/geo1/mycache --rop /obj/geo1/other
"""

import argparse
import ctypes
import datetime
import os
import shutil
import sys
import threading
import time

import hou

EXIT_INTERRUPTED = 130

BAR_WAVE = "░▒▓▒"
BAR_FILL = "█"
BAR_EMPTY = "░"


# ---------------------------------------------------------------------------
# Windows console plumbing
# ---------------------------------------------------------------------------

def enable_vt_mode():
    """Turn on ANSI escape processing in the current console.

    A console launched from an elevated cmd or from legacy conhost does not
    have ENABLE_VIRTUAL_TERMINAL_PROCESSING on, so every cursor move we emit is
    printed as literal junk and the board duplicates itself on every tick.
    """
    if os.name != "nt":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        for std in (-11, -12):  # stdout, stderr
            handle = kernel32.GetStdHandle(std)
            if not handle or handle == ctypes.c_void_p(-1).value:
                continue
            mode = ctypes.c_ulong()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                continue
            kernel32.SetConsoleMode(handle, mode.value | 0x0004 | 0x0001 | 0x0002)
    except Exception:
        pass


def suppress_crash_dialogs():
    """Stop Windows and the CRT from popping a modal when Houdini dies.

    An unattended overnight cook that hits a native crash must exit with a code
    the launcher can see, not sit on a dialog waiting for a click.
    """
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)
    except Exception:
        pass


def keep_awake():
    """Stop Windows from sleeping while simmer runs.

    An overnight cook started from a console does not count as activity, so the
    machine sleeps after its idle timeout and the cook stops with it. The flag
    lasts until this process exits.
    """
    if os.name != "nt":
        return
    try:
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception:
        pass


def get_vram_gb():
    """Return (used_gb, total_gb) of the first GPU, or (-1, -1).

    Axiom keeps its fields on the GPU and spills into system RAM over PCIe when
    the card is full, which makes every frame several times slower. A full card
    is the first thing to look at when a frame time jumps.
    """
    try:
        import subprocess
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        used, total = out.splitlines()[0].split(",")
        return float(used) / 1024, float(total) / 1024
    except Exception:
        return -1.0, -1.0


def get_ram_gb():
    """Return (used_gb, total_gb) of physical RAM, or (-1, -1)."""
    if os.name != "nt":
        return -1.0, -1.0
    try:
        class MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(stat)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total = stat.ullTotalPhys / (1024 ** 3)
        used = (stat.ullTotalPhys - stat.ullAvailPhys) / (1024 ** 3)
        return used, total
    except Exception:
        return -1.0, -1.0


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def fmt_duration(seconds):
    if seconds is None or seconds < 0:
        return "--"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return "%dh%02dm" % (hours, minutes)
    if minutes:
        return "%dm%02ds" % (minutes, secs)
    return "%ds" % secs


def fmt_eta(seconds):
    if seconds is None or seconds < 0:
        return "ETA --"
    end = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
    return "ETA %s [%s %s]" % (fmt_duration(seconds), end.strftime("%a"),
                              end.strftime("%H:%M"))


def make_bar(fraction, width, tick=None):
    """A bar of `width` cells. `tick` animates the empty part while working."""
    filled = int(round(width * max(0.0, min(1.0, fraction))))
    empty = width - filled
    if tick is None or empty == 0:
        return BAR_FILL * filled + BAR_EMPTY * empty
    wave = "".join(BAR_WAVE[(i - tick) % len(BAR_WAVE)] for i in range(empty))
    return BAR_FILL * filled + wave


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------

class Target(object):
    """One File Cache SOP, and the files it is expected to write."""

    def __init__(self, node):
        self.node = node
        self.name = node.name()
        output = node.parm("sopoutput")
        start = int(node.parm("f1").eval())
        end = int(node.parm("f2").eval())
        step = max(1, int(node.parm("f3").eval()))
        # A File Cache with Substeps writes one file per sub-frame too.
        sub = max(1, int(node.parm("substeps").eval())) if node.parm("substeps") else 1
        self.frames = [f + i / float(sub) for f in range(start, end + 1, step)
                       for i in range(sub) if f + i / float(sub) <= end]
        # Resolve every expected path once. sopoutput is frame dependent, so a
        # per-frame eval is the only honest way to know the name; doing it on
        # every poll instead would cost a cook of the expression each second.
        self.paths = [output.evalAtFrame(f) for f in self.frames]
        self.total = len(self.frames)

        self.done = 0
        self.started_at = None
        self.finished_at = None
        self.last_frame_time = -1.0
        self.ema = 0.0
        self._last_event = None

    @property
    def directory(self):
        return os.path.dirname(self.paths[0]) if self.paths else ""

    def count_on_disk(self):
        return sum(1 for p in self.paths if os.path.exists(p))

    def poll(self, now):
        """Re-count files on disk and update timing. Returns frames gained."""
        count = self.count_on_disk()
        gained = count - self.done
        if gained <= 0:
            return 0
        if self._last_event is not None:
            per_frame = (now - self._last_event) / gained
            self.last_frame_time = per_frame
            # Reactive EMA: late pyro frames cost several times an early one,
            # so a slow-moving average lies about the remaining time.
            self.ema = per_frame if self.ema == 0 else 0.55 * per_frame + 0.45 * self.ema
        self._last_event = now
        if self.started_at is None:
            self.started_at = now
        self.done = count
        if self.done >= self.total:
            self.finished_at = now
        return gained

    @property
    def remaining(self):
        return max(0, self.total - self.done)

    def eta(self, fallback_per_frame):
        per_frame = self.ema if self.ema > 0 else fallback_per_frame
        if per_frame <= 0:
            return -1.0
        return self.remaining * per_frame


def resolve_nodes(top_path, rop_paths):
    """Return (top_nodes, rop_nodes): the File Cache SOPs to cook.

    The TOP ones are cooked by PDG, which already knows the dependency order.
    The ones named with --rop are cooked here, one after the other.
    """
    top_nodes = []
    if top_path:
        top = hou.node(top_path)
        if top is None:
            raise SystemExit("TOP network not found: %s" % top_path)
        for child in ordered_top_children(top):
            if child.type().name() != "ropfetch":
                continue
            rop = child.parm("roppath").evalAsNode()
            if rop is None:
                continue
            # A File Cache SOP holds its ROP in a child named "render"; a ROP
            # given directly is used as-is.
            top_nodes.append(rop.parent() if rop.name() == "render" else rop)

    rop_nodes = []
    for path in rop_paths:
        node = hou.node(path)
        if node is None:
            raise SystemExit("Cache node not found: %s" % path)
        rop_nodes.append(node)

    for node in top_nodes + rop_nodes:
        if node.parm("sopoutput") is None:
            raise SystemExit("%s has no sopoutput parameter - not a File Cache SOP"
                             % node.path())
    return top_nodes, rop_nodes


def ordered_top_children(top):
    """Children of a TOP network sorted by their wiring, inputs first."""
    children = [c for c in top.children() if c.type().name() != "localscheduler"]
    ordered = []
    seen = set()

    def visit(node):
        if node.path() in seen:
            return
        seen.add(node.path())
        for parent in node.inputs():
            if parent is not None and parent.parent() == top:
                visit(parent)
        ordered.append(node)

    for child in children:
        visit(child)
    return ordered


# ---------------------------------------------------------------------------
# The board
# ---------------------------------------------------------------------------

class Board(object):
    """Redraws a fixed block of lines in place, one line per target."""

    def __init__(self, targets, header):
        self.targets = targets
        self.header = header
        self.started_at = time.time()
        self.lines_drawn = 0
        self.tick = 0
        # The filesystem cannot say which target a scheduler is working on
        # before that target writes its first file. The last one that gained a
        # frame is the only honest guess, so nothing is marked until then.
        self.last_gainer = None
        self.name_width = max([len(t.name) for t in targets] + [len("TOTAL")])

    def _row(self, label, done, total, extra, active):
        fraction = done / float(total) if total else 0.0
        cols = shutil.get_terminal_size(fallback=(120, 24)).columns
        mark = "+" if total and done >= total else (">" if active else " ")
        head = "  %s %-*s " % (mark, self.name_width, label)
        tail = " %5.1f%%  %s/%s%s" % (fraction * 100, done, total, extra)
        width = max(8, min(28, cols - len(head) - len(tail) - 4))
        bar = make_bar(fraction, width, self.tick if active else None)
        line = "%s[%s]%s" % (head, bar, tail)
        return line[:cols - 1]

    def render(self):
        now = time.time()
        for target in self.targets:
            if target.poll(now):
                self.last_gainer = target

        done_total = sum(t.done for t in self.targets)
        grand_total = sum(t.total for t in self.targets)
        elapsed = now - self.started_at

        # A target that has not written anything yet has no measured cost, so
        # borrow the mean cost of the frames written so far this session.
        fallback = elapsed / done_total if done_total else 0.0
        eta = sum(t.eta(fallback) for t in self.targets) if done_total else -1.0

        ram_used, ram_total = get_ram_gb()
        ram = "  RAM %.0f/%.0fGB" % (ram_used, ram_total) if ram_total > 0 else ""
        # nvidia-smi costs a process launch, so read it every fifth tick only.
        if self.tick % 5 == 0:
            self.vram = get_vram_gb()
        vram_used, vram_total = getattr(self, "vram", (-1.0, -1.0))
        if vram_total > 0:
            ram += "  VRAM %.1f/%.0fGB" % (vram_used, vram_total)

        lines = [""]
        for target in self.targets:
            active = target is self.last_gainer and target.remaining > 0
            extra = ""
            if target.last_frame_time >= 0 and target.remaining:
                extra = "  last %s" % fmt_duration(target.last_frame_time)
            elif target.finished_at and target.started_at:
                extra = "  took %s" % fmt_duration(target.finished_at - target.started_at)
            lines.append(self._row(target.name, target.done, target.total, extra, active))
        lines.append("  " + "-" * (self.name_width + 34))
        # The total bar always animates: it is the sign that simmer is alive
        # even while a target cooks its first frame and writes nothing.
        lines.append(self._row("TOTAL", done_total, grand_total,
                               "  %s  %s%s" % (fmt_duration(elapsed), fmt_eta(eta), ram),
                               done_total < grand_total))
        lines.append("")

        out = []
        if self.lines_drawn:
            out.append("\033[%dA" % self.lines_drawn)
        for line in lines:
            out.append("\r\033[2K" + line + "\n")
        sys.stdout.write("".join(out))
        sys.stdout.flush()
        self.lines_drawn = len(lines)
        self.tick += 1

def watch(board, stop_event, interval=1.0):
    board.render()
    while not stop_event.wait(interval):
        board.render()
    board.render()


# ---------------------------------------------------------------------------
# Cooking
# ---------------------------------------------------------------------------

def cook_top(top_path):
    import pdg

    top = hou.node(top_path)
    # Cooking the network itself generates nothing. The output node is what the
    # Cook button drives, and cooking it pulls the whole chain behind it.
    node = top.displayNode() if top.isNetwork() else top
    if node is None:
        raise SystemExit("%s has no output node to cook" % top_path)

    node.cookWorkItems(block=True)

    # cookWorkItems comes back while work items that the scheduler runs out of
    # process are still writing their caches. Leaving at that point orphans
    # them: the launcher reports success, and the frames keep appearing for
    # minutes afterwards with nobody watching.
    context = top.getPDGGraphContext()
    while context is not None and context.cooking:
        time.sleep(1.0)

    failed = [w for w in all_work_items(top)
              if w.state == pdg.workItemState.CookedFail]
    if failed:
        raise RuntimeError("%d work item(s) failed - see the log above" % len(failed))


def all_work_items(top):
    items = []
    for node in top.children():
        try:
            items.extend(node.getPDGNode().workItems)
        except Exception:
            pass
    return items


def cook_rops(targets):
    for target in targets:
        missing = [f for f, p in zip(target.frames, target.paths)
                   if not os.path.exists(p)]
        if not missing:
            continue
        render = target.node.node("render") or target.node
        load = target.node.parm("loadfromdisk")
        was_loading = load.eval()
        load.set(0)
        step = max(1, int(target.node.parm("f3").eval()))
        if target.node.parm("substeps"):
            step = step / float(max(1, int(target.node.parm("substeps").eval())))
        try:
            render.render(frame_range=(missing[0], target.frames[-1], step),
                          ignore_inputs=False)
        finally:
            # Load the files just written: a later target that reads this cache
            # must not recook it live (Cloth_Sim rebuilt its collider at every
            # substep, 6x slower).
            load.set(was_loading)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="simmer",
        description="Cook Houdini caches with a live progress board.")
    parser.add_argument("--hip", required=True,
                        help="Scene file to load. A directory means the newest "
                             ".hip in it, so a project .bat does not need "
                             "editing on every version bump.")
    parser.add_argument("--top", default=None,
                        help="TOP network to cook, e.g. /obj/geo1/cache_all")
    parser.add_argument("--rop", action="append", default=[], metavar="PATH",
                        help="File Cache SOP to cook. Repeatable.")
    parser.add_argument("--set", action="append", default=[], metavar="PARM=VALUE",
                        help="Set a parameter before cooking, e.g. "
                             "/obj/geo1/cache/version=8. Repeatable.")
    parser.add_argument("--frames", nargs=2, type=int, default=None,
                        metavar=("START", "END"),
                        help="Cook this frame range instead of the range each "
                             "cache node carries. Overwrites f1/f2 on every "
                             "target, expressions included.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Resolve and print the targets, cook nothing.")
    parser.add_argument("--allow-existing", action="store_true",
                        help="Cook even when a target already has files on disk. "
                             "Without it, simmer refuses, so a finished cache is "
                             "never replaced by accident.")
    args = parser.parse_args(argv)
    if not args.top and not args.rop:
        parser.error("give --top or at least one --rop")
    return args


def force_set(parm, value):
    """Write a parameter, even one that carries an expression or keys.

    A plain parm.set() on an expression is accepted and changes nothing, which
    is how a test run silently cooks the production version instead.
    """
    had_expression = False
    try:
        parm.expression()
        had_expression = True
    except hou.OperationFailed:
        pass
    if had_expression:
        parm.deleteAllKeyframes()
    parm.set(value)
    return had_expression


def coerce(value):
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


OVERRIDE_PREFIX = ".simmer_"


def save_override_copy(hip):
    """Save the scene, overrides included, as a copy next to `hip`.

    Same folder, so $HIP and paths relative to it do not move. The name starts
    with OVERRIDE_PREFIX, which newest_hip skips, and the copy is overwritten
    by the next run. The original .hip is never written.
    """
    folder, name = os.path.split(os.path.abspath(hip))
    copy = os.path.join(folder, OVERRIDE_PREFIX + name)
    hou.hipFile.save(copy, save_to_recent_files=False)
    return copy


def newest_hip(path):
    """Accept a .hip file, or a directory whose newest .hip is wanted."""
    if not os.path.isdir(path):
        return path
    hips = [os.path.join(path, f) for f in os.listdir(path)
            if f.lower().endswith((".hip", ".hipnc", ".hiplc"))
            and not f.startswith(OVERRIDE_PREFIX)]
    if not hips:
        raise SystemExit("No .hip file in %s" % path)
    return max(hips, key=os.path.getmtime)


def hip_houdini_version(path):
    """The Houdini version that saved a .hip, e.g. "21.0.829", or None.

    It sits in the first few kilobytes of the file as _HIP_SAVEVERSION.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(64 * 1024).decode("latin-1")
    except OSError:
        return None
    marker = "_HIP_SAVEVERSION = '"
    at = head.find(marker)
    if at < 0:
        return None
    return head[at + len(marker):head.find("'", at + len(marker))]


def warn_if_wrong_houdini(hip):
    """Say so when this Houdini is not the one that saved the scene.

    A newer Houdini opens an older scene with its own node versions and without
    the plug-ins (Axiom) built for the older one. The launcher picks the
    matching install; this catches a direct hython call that did not.
    """
    wanted = hip_houdini_version(hip)
    running = hou.applicationVersionString()
    if wanted and wanted != running:
        print("  WARNING: scene saved by Houdini %s, running %s" % (wanted, running))


def apply_overrides(overrides):
    for override in overrides:
        if "=" not in override:
            raise SystemExit("--set needs PARM=VALUE, got: %s" % override)
        path, _, value = override.partition("=")
        parm = hou.parm(path)
        if parm is None:
            raise SystemExit("Parameter not found: %s" % path)
        replaced = force_set(parm, coerce(value))
        print("  set %s = %s%s"
              % (path, value, "  (replaced an expression)" if replaced else ""))


def apply_frame_range(nodes, start, end):
    for node in nodes:
        if node.parm("trange") is not None:
            node.parm("trange").set(1)  # Render Frame Range
        force_set(node.parm("f1"), start)
        force_set(node.parm("f2"), end)
        print("  range %s = %d-%d" % (node.path(), start, end))


def main(argv):
    enable_vt_mode()
    suppress_crash_dialogs()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    args = parse_args(argv)
    args.hip = newest_hip(args.hip)
    warn_if_wrong_houdini(args.hip)
    keep_awake()

    print("\nLoading %s" % args.hip)
    hou.hipFile.load(args.hip, suppress_save_prompt=True, ignore_load_warnings=True)
    if args.set:
        apply_overrides(args.set)

    top_nodes, rop_nodes = resolve_nodes(args.top, args.rop)
    if args.frames:
        apply_frame_range(top_nodes + rop_nodes, *args.frames)

    top_targets = [Target(n) for n in top_nodes]
    rop_targets = [Target(n) for n in rop_nodes]
    targets = top_targets + rop_targets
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

    on_disk = [t for t in targets if t.count_on_disk()]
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

    board = Board(targets, os.path.basename(args.hip))
    stop = threading.Event()
    watcher = threading.Thread(target=watch, args=(board, stop), daemon=True)
    watcher.start()

    status = 0
    try:
        if args.top:
            cook_top(args.top)
        if rop_targets:
            cook_rops(rop_targets)
    except KeyboardInterrupt:
        status = EXIT_INTERRUPTED
        print("\n  Stopped by user.")
    except Exception as err:
        status = 1
        print("\n  FAILED: %s" % err)
    finally:
        stop.set()
        watcher.join(timeout=5.0)

    done = sum(t.done for t in targets)
    total = sum(t.total for t in targets)
    elapsed = time.time() - board.started_at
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
