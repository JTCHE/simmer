"""USD Render ROPs: their output files, the version folder to write, the frames to render."""

import fnmatch
import glob
import os
import re
import sys
import tempfile
import threading
import time

import hou

from .caches import Target


# A version folder or file token: v024 in ".../Final/v024/..." or "_v024_".
VERSION_TOKEN = r"(?<![A-Za-z0-9])%s(?![0-9])"


VERSION_DIR = re.compile(r"^v(\d+)$")


# husk's Karma stats callback (karma_stats.py), a few times per frame: "[12:52:47]  12.5% Lap= 0:01:21.80 Left= ...",
# and with several frames in one husk "[12:52:47]  12.5% (2/3, 37.5%) Lap= ...": the first percent is the frame's.
# Not its ALF_PROGRESS lines: the ROP prints the same tag for the frames of the range.
HUSK_PROGRESS = re.compile(r"(\d+(?:\.\d+)?)%(?:\s+\([^)]*\))?\s+Lap=")

# The same callback at the start of each frame: "[03:57:05] >>> Render <image> (1 of 3) - 1920x1080 <usd> frame: 1012".
HUSK_FRAME_START = re.compile(r">>> Render .*\bframe:\s*(-?\d+(?:\.\d+)?)\s*$")


def is_render_rop(node):
    return node.type().name().startswith("usdrender")


def resolve_renders(paths, excludes):
    """Render ROPs to run: each path is a ROP or a network searched for them.

    A bypassed ROP is skipped, and so is one whose path matches an --exclude
    pattern (fnmatch, e.g. /stage/usdrender_final or */usdrender_rop*).
    """
    rops = []
    for path in paths:
        node = hou.node(path)
        if node is None:
            raise SystemExit("Render node not found: %s" % path)
        found = [node] if is_render_rop(node) else [
            n for n in node.allSubChildren(recurse_in_locked_nodes=False) if is_render_rop(n)]
        for rop in found:
            if rop.isBypassed():
                print("  skip %s (bypassed)" % rop.path())
            elif any(fnmatch.fnmatch(rop.path(), pattern) for pattern in excludes):
                print("  skip %s (excluded)" % rop.path())
            elif rop not in rops:
                rops.append(rop)
    return rops


def product_names(rop, frame):
    """The file paths a USD Render ROP writes at `frame`, main product first."""
    hou.setFrame(frame)
    lop = rop.parm("loppath").evalAsNode() if rop.parm("loppath") else None
    lop = lop or (rop.inputs()[0] if rop.inputs() else None)
    if lop is None:
        raise SystemExit("%s has no LOP input" % rop.path())
    stage = lop.stage()
    settings_path = rop.parm("rendersettings").eval() if rop.parm("rendersettings") else ""
    settings = stage.GetPrimAtPath(settings_path or "/Render/rendersettings")
    if not settings or settings.GetTypeName() != "RenderSettings":
        settings = next((p for p in stage.Traverse() if p.GetTypeName() == "RenderSettings"), None)
    if settings is None:
        raise SystemExit("%s: no RenderSettings prim on its stage" % rop.path())
    names = []
    for target in settings.GetRelationship("products").GetForwardedTargets():
        attr = stage.GetPrimAtPath(target).GetAttribute("productName")
        # The name is time-sampled ($F4 in it): a Get() at the default time is None.
        name = attr.Get(frame) if attr else None
        # With "Render all frames with a single process" the name keeps a
        # literal $F4 for husk to expand; expand it here the same way.
        if name and "$" in str(name):
            name = hou.text.expandStringAtFrame(str(name), frame)
        if name:
            names.append(os.path.normpath(str(name)))
    if not names:
        raise SystemExit("%s: its render settings have no products" % rop.path())
    return names


class RenderTarget(Target):
    """One USD Render ROP, and the main product file it writes per frame."""

    # All frames go to one husk at once: PreFrame events fire together, before the scene loads.
    queues_all_frames = True

    def __init__(self, node):
        self.node = node
        self.name = node.name()
        start, end = int(node.parm("f1").eval()), int(node.parm("f2").eval())
        self.step = max(1, int(node.parm("f3").eval()))
        self.frames = list(range(start, end + 1, self.step))
        # The stage is cooked at one frame only (a cook per frame costs
        # seconds); the frame number in the file name is swapped for the others.
        first = product_names(node, start)[0]
        folder, base = os.path.split(first)
        match = None
        for match in re.finditer(r"\d+", base):
            pass
        if match is None or int(match.group()) != start:
            raise SystemExit("%s: no frame number in %s" % (node.path(), first))
        width = len(match.group())
        self.paths = [os.path.join(folder, base[:match.start()] + str(f).zfill(width)
                                   + base[match.end():]) for f in self.frames]
        self.total = len(self.frames)
        self.done = 0
        self.started_at = None
        self.finished_at = None
        self.last_frame_time = -1.0
        self._last_event = None
        # Measured seconds per frame, and the wait before the first frame of a work item (for the ETA).
        self.frame_times = {}
        self.first_wait = None
        self.first_frame = None
        # The frame husk renders now, when it started, and whether husk is still loading the scene.
        self.rendering_frame = None
        self.frame_started_at = None
        self.loading = False
        self.started_frames = {}
        self.reset_frame_progress()

    def start_frame(self, frame, now, loading):
        """husk starts `frame` (loading: the scene loads first, no frame heading yet)."""
        self.rendering_frame = frame
        self.frame_started_at = now
        self.loading = loading
        if not loading:
            self.started_frames[frame] = now
        self.reset_frame_progress()

    def reset_frame_progress(self):
        # husk's progress through the frame rendering now, and the time and percent it started measuring from.
        self.frame_percent = 0.0
        self.progress_start = None
        self.frame_seconds = None
        self.frame_seconds_left = None

    def note_output(self, line, now=None):
        """Read the frame husk starts, and its progress through that frame, from one line of its output."""
        now = time.time() if now is None else now
        heading = HUSK_FRAME_START.search(line)
        if heading is not None:
            frame = float(heading.group(1))
            self.start_frame(int(frame) if frame.is_integer() else frame, now, loading=False)
            return
        match = HUSK_PROGRESS.search(line)
        if match is None:
            return
        percent = float(match.group(1))
        # A lower percent is the next frame.
        if self.progress_start is None or percent < self.frame_percent:
            self.progress_start = (now, percent)
        self.frame_percent = percent
        start_time, start_percent = self.progress_start
        if now > start_time and percent > start_percent:
            rate = (percent - start_percent) / (now - start_time)
            self.frame_seconds = 100.0 / rate
            self.frame_seconds_left = (100.0 - percent) / rate

    def poll(self, now):
        gained = Target.poll(self, now)
        # A frame husk announced is timed from its heading to its file, without the scene load.
        for frame in getattr(self, "new_frames", []) if gained else []:
            if frame in self.started_frames:
                self.frame_times[frame] = now - self.started_frames[frame]
                self.last_frame_time = self.frame_times[frame]
        if gained and self.rendering_frame in self.seen:
            self.rendering_frame = None
            self.reset_frame_progress()
        return gained

    def exists(self, path):
        # An empty file is a frame that husk opened and never wrote.
        return frame_on_disk(path)

    def version(self):
        """(render root, version folder name) of the main product, or None."""
        parts = self.paths[0].split(os.sep)
        for index in range(len(parts) - 2, -1, -1):
            if VERSION_DIR.match(parts[index]):
                return os.sep.join(parts[:index]), parts[index]
        return None


def frame_on_disk(path):
    return os.path.exists(path) and os.path.getsize(path) > 0


def with_version(path, old, new):
    return re.sub(VERSION_TOKEN % re.escape(old), new, path)


def choose_version(targets):
    """Pick the output version: finish the last render, or start a new one.

    The newest version folder in the render root is resumed when it holds some
    but not all of these targets' frames. Otherwise (empty for these targets,
    or complete) the run goes to the version after it, so a finished render is
    never written over. Returns (current, chosen), or None when the outputs
    carry no version folder.
    """
    versions = set(t.version() for t in targets)
    if None in versions or len(versions) != 1:
        return None
    root, current = versions.pop()
    width = len(current) - 1
    on_disk = []
    if os.path.isdir(root):
        on_disk = [int(VERSION_DIR.match(d).group(1)) for d in os.listdir(root)
                   if VERSION_DIR.match(d) and os.path.isdir(os.path.join(root, d))]
    if not on_disk:
        return current, current
    latest = "v%0*d" % (width, max(on_disk))
    paths = [with_version(p, current, latest) for t in targets for p in t.paths]
    # Any frame of these targets, not only the ones asked for: a single hero
    # frame belongs to the render already started, not to a new version.
    started = any(glob.glob(any_frame(p)) for p in paths)
    if started and not all(frame_on_disk(p) for p in paths):
        return current, latest
    return current, "v%0*d" % (width, max(on_disk) + 1)


def any_frame(path):
    """`path` with the frame number in its file name made a glob wildcard."""
    folder, base = os.path.split(path)
    match = None
    for match in re.finditer(r"\d+", base):
        pass
    if match is None:
        return path
    return os.path.join(glob.escape(folder), glob.escape(base[:match.start()]) + "*"
                        + glob.escape(base[match.end():]))


def retarget_version(network, old, new):
    """Write `new` over the `old` version token in every string parm under
    `network` (output folders and file names). Returns the parms changed.
    A parm with an expression or keys is left alone: it reads a changed one."""
    pattern = re.compile(VERSION_TOKEN % re.escape(old))
    changed = []
    for node in [network] + list(network.allSubChildren(recurse_in_locked_nodes=False)):
        for parm in node.parms():
            if parm.parmTemplate().type() != hou.parmTemplateType.String or parm.keyframes():
                continue
            raw = parm.unexpandedString()
            if pattern.search(raw):
                parm.set(pattern.sub(new, raw))
                changed.append(parm.path())
    return changed


def frame_runs(frames):
    """Split sorted frames into (start, end, step) runs that one render call
    can take: [1002, 1004, 1006, 1009] -> [(1002, 1006, 2), (1009, 1009, 1)].
    A pass on every 2nd frame, then a pass on the rest, is two single runs."""
    runs = []
    index = 0
    while index < len(frames):
        start = frames[index]
        if index + 1 == len(frames):
            runs.append((start, start, 1))
            break
        step = frames[index + 1] - start
        end_index = index + 1
        while end_index + 1 < len(frames) and frames[end_index + 1] - frames[end_index] == step:
            end_index += 1
        runs.append((start, frames[end_index], step))
        index = end_index + 1
    return runs


def frames_to_render(frames, paths):
    """The frames with no file, or with a file under half the median size: a
    file cut off when the last run stopped."""
    sizes = [os.path.getsize(p) for p in paths if frame_on_disk(p)]
    floor = sorted(sizes)[len(sizes) // 2] * 0.5 if sizes else 0
    return [f for f, p in zip(frames, paths)
            if not frame_on_disk(p) or os.path.getsize(p) < floor]


def husk_log_path(rop):
    """The file husk writes its output to: the ROP's own Output Log, else one simmer sets in the temp folder.

    Without a log, husk writes to the console hython started with, past any redirect made
    since (the full screen view's log never got a husk line), so simmer could not read it.
    None for a ROP without the parms.
    """
    log_toggle = rop.parm("husk_log")
    if log_toggle is None or rop.parm("husk_stdout") is None:
        return None
    if log_toggle.eval() and rop.parm("husk_stdout").eval():
        return rop.parm("husk_stdout").eval()
    path = os.path.join(tempfile.gettempdir(), "simmer_husk_%d_%s.log" % (os.getpid(), rop.name()))
    try:
        log_toggle.set(1)
        rop.parm("husk_stdout").set(path)
        # One husk per frame must not overwrite the lines of the one before.
        if rop.parm("husk_logappend") is not None:
            rop.parm("husk_logappend").set(1)
    except Exception as e:
        # A locked or referenced parm: render without the progress, never fail the render for it.
        print("  no husk progress: %s" % e)
        return None
    return path


def follow_lines(path, on_line, stop_event, interval=0.5):
    """Call on_line for each line written to `path` until stop_event is set, then read the rest.

    Lines end with \\n or a lone \\r (a progress line redrawn in place). Lines of earlier runs
    (a log appended to) are skipped. A file that shrinks was started again.
    """
    try:
        position = os.path.getsize(path)
    except OSError:
        position = 0
    pending = ""
    while True:
        stopping = stop_event.wait(interval)
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        if size < position:
            position = 0
        if size > position:
            with open(path, "rb") as handle:
                handle.seek(position)
                data = handle.read(size - position)
            position += len(data)
            lines = re.split(r"\r\n|\r|\n", pending + data.decode("utf-8", "replace"))
            pending = lines.pop()
            for line in lines:
                on_line(line)
        if stopping:
            break
    if pending:
        on_line(pending)


def is_progress_line(line):
    return HUSK_PROGRESS.search(line) is not None or "ALF_PROGRESS" in line


def render_frames(target, frames):
    # husk's progress lines come from Python (karma_stats.py): to a file they are held in an
    # 8 KB buffer, a whole frame of them, unless Python writes each line at once.
    os.environ["PYTHONUNBUFFERED"] = "1"
    log_path = husk_log_path(target.node)
    stop_event = threading.Event()
    # A console (--no-tui) gets only simmer's status lines: husk's stay in its own log.
    # The full screen view's log (or a file) gets them, without the progress lines the board shows.
    echo = not sys.stdout.isatty()
    if log_path and not echo:
        print("  husk log: %s" % log_path)

    def show(line):
        if echo and not is_progress_line(line):
            print(line)
        target.note_output(line)

    follower = None
    if log_path:
        follower = threading.Thread(target=follow_lines, args=(log_path, show, stop_event), daemon=True)
        follower.start()
    try:
        for start, end, step in frame_runs(frames):
            target.start_frame(start, time.time(), loading=True)
            target.node.render(frame_range=(start, end, step),
                               verbose=True, output_progress=True)
    finally:
        stop_event.set()
        if follower is not None:
            follower.join(timeout=10.0)


def cook_renders(targets, interleave=0):
    """Render the frames each target is missing.

    interleave 0: each ROP end to end, one after the other. interleave N:
    N frames of each ROP in turn (round robin), so every render layer grows
    together and a comp can start on all of them. Each turn starts husk
    again, which costs a few seconds per call.
    """
    queues = [[target, frames_to_render(target.frames, target.paths)] for target in targets]
    if interleave <= 0:
        for target, frames in queues:
            render_frames(target, frames)
        return
    while any(frames for _, frames in queues):
        for queue in queues:
            target, frames = queue
            queue[1] = frames[interleave:]
            if frames[:interleave]:
                render_frames(target, frames[:interleave])
