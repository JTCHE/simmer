"""USD Render ROPs: their output files, the version folder to write, the frames to render."""

import fnmatch
import glob
import os
import re

import hou

from .caches import Target


# A version folder or file token: v024 in ".../Final/v024/..." or "_v024_".
VERSION_TOKEN = r"(?<![A-Za-z0-9])%s(?![0-9])"


VERSION_DIR = re.compile(r"^v(\d+)$")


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


def render_frames(target, frames):
    for start, end, step in frame_runs(frames):
        target.node.render(frame_range=(start, end, step),
                           verbose=True, output_progress=True)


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
