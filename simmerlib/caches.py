"""File Cache SOPs: one target per cache, cooked directly or through a TOP network."""

import os
import time

import hou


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
        self._last_event = None
        # Measured seconds per frame, and the wait before the first frame of a work item (for the ETA).
        self.frame_times = {}
        self.first_wait = None
        self.first_frame = None

    @property
    def directory(self):
        return os.path.dirname(self.paths[0]) if self.paths else ""

    def exists(self, path):
        return os.path.exists(path)

    def frames_on_disk(self):
        return [f for f, p in zip(self.frames, self.paths) if self.exists(p)]

    def count_on_disk(self):
        return len(self.frames_on_disk())

    def poll(self, now):
        """Re-count files on disk and update timing. Returns frames gained.

        new_frames lists the frames that appeared since the last poll, so the
        board can log which frames were written, not only how many.
        """
        on_disk = self.frames_on_disk()
        seen = getattr(self, "seen", set())
        self.new_frames = [f for f in on_disk if f not in seen]
        self.seen = set(on_disk)
        count = len(on_disk)
        gained = count - self.done
        if gained <= 0:
            return 0
        # The first frame has no earlier file to time from: time it from its PreFrame event.
        previous_event = self._last_event
        if previous_event is None:
            previous_event = getattr(self, "first_frame_started_at", None)
        if previous_event is not None:
            per_frame = (now - previous_event) / gained
            self.last_frame_time = per_frame
            for frame in self.new_frames:
                self.frame_times[frame] = per_frame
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
    """Children of a TOP network sorted by their wiring, inputs first.

    Only the nodes that the output node pulls: cook_top cooks the output node,
    so a cache wired out of that chain never cooks and must not be watched (or
    its finished files would make the run refuse to start).
    """
    output = top.displayNode()
    children = [output] if output is not None else [
        c for c in top.children() if c.type().name() != "localscheduler"]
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


def top_wedge(top):
    """The --wedge spec of the Wedge TOP upstream of the ROP Fetches in this TOP network, e.g. "/obj/tiles/CONTROLS/tile=4,7,3".

    A Wedge TOP with Export Parm pushes each value onto a parameter while its
    work item cooks. Generating its work items here lists the values in cook
    order, whatever the wedge type (range, value list, random).
    """
    fetches = [child for child in ordered_top_children(top) if child.type().name() == "ropfetch"]
    for wedge in upstream_wedges(fetches):
        for index in range(1, wedge.parm("wedgeattributes").eval() + 1):
            if not wedge.parm("exportchannel%d" % index).eval():
                continue
            channel = wedge.parm("channel%d" % index).eval()
            parm = hou.parm(channel) if channel.startswith("/") else wedge.parm(channel)
            if parm is None:
                continue
            name = wedge.parm("name%d" % index).eval()
            wedge.generateStaticWorkItems(True)
            values = [item.attribValue(name) for item in wedge.getPDGNode().workItems]
            return "%s=%s" % (parm.path(), ",".join(str(value) for value in values))
    return None


def upstream_wedges(nodes):
    """Wedge TOPs wired above these nodes, nearest first."""
    found = []
    seen = set()
    pending = list(nodes)
    while pending:
        node = pending.pop(0)
        for parent in node.inputs():
            if parent is None or parent.path() in seen:
                continue
            seen.add(parent.path())
            if parent.type().name() == "wedge":
                found.append(parent)
            pending.append(parent)
    return found


def wedge_targets(nodes, wedge):
    """One target per node and per value of the --wedge parameter, e.g. "/obj/tiles/CONTROLS/tile=4,6,8".

    Each target reads its file paths with the parameter at its value, and
    cook_rops sets the value again before it cooks that target.
    """
    from simmerlib.scene import coerce, force_set
    path, _, values = wedge.partition("=")
    parm = hou.parm(path)
    if parm is None:
        raise SystemExit("--wedge parameter not found: %s" % path)
    targets = []
    for node in nodes:
        for value in [coerce(item) for item in values.split(",") if item]:
            force_set(parm, value)
            target = Target(node)
            target.wedge = (parm, value)
            target.name = "%s %s" % (parm.name(), value)
            targets.append(target)
    return targets


def resume_point(frames, missing_first):
    """Where a stopped sim restarts: (restart frame or None, first frame to cook).

    The last file on disk may be cut off by the stop, so the sim restarts from
    the file before it and cooks the last one again. With fewer than two files
    on disk there is nothing safe to restart from: cook from the first frame.
    """
    index = frames.index(missing_first)
    if index < 2:
        return None, frames[0]
    return frames[index - 2], frames[index - 1]


# What the cook is doing now, for the live line of the board: the scene loads
# until the first PreFrame event, then each PreFrame starts a frame's timer.
PROCESS_STARTED_AT = time.time()
current = {"target": None, "frame": None, "started_at": None}


def frame_started(target, frame):
    now = time.time()
    current.update(target=target, frame=frame, started_at=now)
    if getattr(target, "first_frame_started_at", None) is None:
        target.first_frame_started_at = now


def cook_rops(targets, resume_parm=None, resume_dop=None):
    resume = None
    if resume_dop:
        from simmerlib.checkpoints import DopResume
        resume = DopResume(resume_dop)
    for target in targets:
        missing = [f for f, p in zip(target.frames, target.paths)
                   if not os.path.exists(p)]
        if not missing:
            continue
        first = missing[0]
        # The wedge value comes first: it can change the checkpoint names.
        wedge = getattr(target, "wedge", None)
        if wedge:
            from simmerlib.scene import force_set
            force_set(*wedge)
            print("  %s = %s" % (wedge[0].path(), wedge[1]))
        if resume is not None:
            first = resume.prepare(target.frames[0], missing[0])
        elif resume_parm:
            restart, first = resume_point(target.frames, missing[0])
            parm = hou.parm(resume_parm)
            if parm is None:
                raise SystemExit("--resume-parm not found: %s" % resume_parm)
            parm.set(restart or 0)
            print("  %s = %s, cooking from frame %s" % (resume_parm, restart or 0, first))
        render = target.node.node("render") or target.node
        load = target.node.parm("loadfromdisk")
        was_loading = load.eval()
        load.set(0)
        step = max(1, int(target.node.parm("f3").eval()))
        if target.node.parm("substeps"):
            step = step / float(max(1, int(target.node.parm("substeps").eval())))
        def on_event(rop, event, event_time, target=target):
            if event == hou.ropRenderEventType.PreFrame:
                frame_started(target, hou.timeToFrame(event_time))

        # Not every node that renders is a ROP (a test double, an old File Cache): no live timer then.
        tracked = hasattr(render, "addRenderEventCallback")
        if tracked:
            render.addRenderEventCallback(on_event)
        try:
            render.render(frame_range=(first, target.frames[-1], step),
                          ignore_inputs=False)
        finally:
            # Load the files just written: a later target that reads this cache
            # must not recook it live (Cloth_Sim rebuilt its collider at every
            # substep, 6x slower).
            load.set(was_loading)
            if tracked:
                render.removeRenderEventCallback(on_event)


def top_parallel(top):
    """How many work items the TOP network's local scheduler cooks at once (1 for any other scheduler)."""
    scheduler = top.node(top.parm("topscheduler").eval()) if top.parm("topscheduler") else None
    if scheduler is None or scheduler.type().name() != "localscheduler":
        return 1
    cpus = os.cpu_count() or 1
    slots = {"0": max(1, cpus // 4), "-1": max(1, cpus - 1), "1": scheduler.parm("maxprocs").eval()}
    return max(1, int(slots.get(scheduler.parm("maxprocsmenu").evalAsString(), 1)))
