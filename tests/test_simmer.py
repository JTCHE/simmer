"""Self-check for the parts of simmer that do not need Houdini.

Run with any Python 3: `python tests/test_simmer.py`. A stub `hou` module is put in
place first, because simmer imports hou at module level and the point here is
to check the arithmetic and the formatting, not Houdini.
"""

import os
import sys
import tempfile
import time
import types

sys.modules.setdefault("hou", types.ModuleType("hou"))
sys.modules["hou"].OperationFailed = type("OperationFailed", (Exception,), {})

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from simmerlib import caches, display, renders, scene  # noqa: E402


def test_fmt_duration():
    assert display.fmt_duration(-1) == "--"
    assert display.fmt_duration(45) == "45s"
    assert display.fmt_duration(90) == "1m30s"
    assert display.fmt_duration(3725) == "1h02m"


def test_make_bar():
    for fraction, filled in ((0.0, 0), (1.0, 10), (0.5, 5), (2.0, 10), (-1.0, 0)):
        bar = display.make_bar(fraction, 10)
        # Always exactly 10 cells on screen, whatever the fraction.
        assert display.visible_len(bar) == 10
        assert display.ESCAPE.sub("", bar.split(display.DIM)[0]) == display.BAR_CELL * filled


def test_coerce():
    assert scene.coerce("8") == 8
    assert scene.coerce("0.02") == 0.02
    assert scene.coerce("custom") == "custom"


def test_newest_hip(tmp):
    a = os.path.join(tmp, "scene_v001.hip")
    b = os.path.join(tmp, "scene_v002.hip")
    for path, mtime in ((a, 1000), (b, 2000)):
        open(path, "w").close()
        os.utime(path, (mtime, mtime))
    assert scene.newest_hip(tmp) == b
    assert scene.newest_hip(a) == a
    # The override copy simmer saves must never be picked as the scene.
    copy = os.path.join(tmp, scene.OVERRIDE_PREFIX + "scene_v002.hip")
    open(copy, "w").close()
    os.utime(copy, (3000, 3000))
    assert scene.newest_hip(tmp) == b


def test_hip_houdini_version(tmp):
    hip = os.path.join(tmp, "versioned.hip")
    with open(hip, "wb") as handle:
        handle.write(b"070707\x00junk\nset -g _HIP_SAVEVERSION = '21.0.829'\nmore")
    assert scene.hip_houdini_version(hip) == "21.0.829"
    blank = os.path.join(tmp, "blank.hip")
    open(blank, "w").close()
    assert scene.hip_houdini_version(blank) is None
    assert scene.hip_houdini_version(os.path.join(tmp, "missing.hip")) is None


class FakeTarget(caches.Target):
    """A Target built from a list of paths instead of from a Houdini node."""

    def __init__(self, paths):
        self.node = None
        self.name = "fake"
        self.frames = list(range(len(paths)))
        self.paths = paths
        self.total = len(paths)
        self.done = 0
        self.started_at = None
        self.finished_at = None
        self.last_frame_time = -1.0
        self._last_event = None
        self.frame_times = {}
        self.first_wait = None
        self.first_frame = None


def test_target_progress(tmp):
    paths = [os.path.join(tmp, "f%d.bgeo.sc" % i) for i in range(4)]
    target = FakeTarget(paths)

    assert target.poll(100.0) == 0
    assert target.remaining == 4

    open(paths[0], "w").close()
    assert target.poll(110.0) == 1
    # The first file gives no interval to measure, so no cost is claimed yet.
    assert target.last_frame_time == -1.0

    open(paths[1], "w").close()
    assert target.poll(120.0) == 1
    assert target.last_frame_time == 10.0

    # Two files appearing between two polls is one event of two frames.
    open(paths[2], "w").close()
    open(paths[3], "w").close()
    assert target.poll(130.0) == 2
    assert target.new_frames == [2, 3]
    assert target.last_frame_time == 5.0
    assert display.frame_line(target, 3).endswith("fake  frame 3  5s")
    assert target.remaining == 0
    assert target.finished_at == 130.0

    # With a PreFrame event, the first frame is timed from the start of its cook.
    first = FakeTarget([os.path.join(tmp, "g0.bgeo.sc")])
    first.first_frame_started_at = 100.0
    open(first.paths[0], "w").close()
    assert first.poll(145.0) == 1
    assert first.last_frame_time == 45.0

    # Each target row shows its frame range.
    assert "  0-3  " in display.Board([target], "header").lines(110)[0]


def test_cook_rops_restores_load(tmp):
    # A cache written in this run must load from disk afterwards, or a later
    # target that reads it recooks it live.
    class Parm:
        def __init__(self, value): self.value = value
        def eval(self): return self.value
        def set(self, value): self.value = value

    class Node:
        def __init__(self):
            self.parms = {"loadfromdisk": Parm(1), "f3": Parm(1), "substeps": Parm(1)}
            self.load_during_render = None
        def parm(self, name): return self.parms.get(name)
        def node(self, name): return None
        def render(self, frame_range, ignore_inputs):
            self.load_during_render = self.parms["loadfromdisk"].eval()

    node = Node()
    target = types.SimpleNamespace(node=node, frames=[1, 2],
                                   paths=[os.path.join(tmp, "missing%d" % i) for i in range(2)])
    caches.cook_rops([target])
    assert node.load_during_render == 0
    assert node.parm("loadfromdisk").eval() == 1


def test_previous_elapsed_survives_a_resume():
    from simmerlib.display import Board, load_previous_run
    path = os.path.join(tempfile.mkdtemp(), "run.log.state.json")
    assert load_previous_run(path, "job") == (0.0, 0)
    board = Board([], "job", None, path)
    board.started_at -= 100
    board.save_state(time.time(), force=True)
    seconds, frames = load_previous_run(path, "job")
    assert 99 < seconds < 102 and frames == 0
    assert load_previous_run(path, "other job") == (0.0, 0)


def test_resume_point():
    frames = [962, 963, 964, 965, 966]
    # Nothing or one file on disk: start over.
    assert caches.resume_point(frames, 962) == (None, 962)
    assert caches.resume_point(frames, 963) == (None, 962)
    # 962-964 on disk, 964 may be cut off: restart from 963, cook 964 again.
    assert caches.resume_point(frames, 965) == (963, 964)


def test_ordered_top_children_skips_unwired():
    # A cache wired out of the output chain never cooks, so it is not watched.
    class Node:
        def __init__(self, name, top, inputs=()):
            self.name, self.top, self._inputs = name, top, list(inputs)
        def path(self): return "/top/" + self.name
        def parent(self): return self.top
        def inputs(self): return self._inputs
        def type(self): return types.SimpleNamespace(name=lambda: "ropfetch")

    top = types.SimpleNamespace()
    cloth = Node("cloth", top)
    aura = Node("aura", top)
    trail = Node("trail", top, [aura])
    out = Node("out", top, [trail])
    top.children = lambda: [cloth, aura, trail, out]
    top.displayNode = lambda: out
    assert [n.name for n in caches.ordered_top_children(top)] == ["aura", "trail", "out"]


def test_upstream_wedges_finds_wedge_above_fetch():
    # The Wedge TOP may sit several nodes above the ROP Fetch; other nodes are walked through.
    class Node:
        def __init__(self, name, kind, inputs=()):
            self.name, self.kind, self._inputs = name, kind, list(inputs)
        def path(self): return "/top/" + self.name
        def inputs(self): return self._inputs
        def type(self): return types.SimpleNamespace(name=lambda: self.kind)

    wedge = Node("tile_wedge", "wedge")
    attributes = Node("attributes", "attributecreate", [wedge])
    fetch = Node("cook_tile", "ropfetch", [attributes, None])
    assert [node.name for node in caches.upstream_wedges([fetch])] == ["tile_wedge"]
    assert caches.upstream_wedges([wedge]) == []


def test_checkpoint_resume_pick(tmp):
    from simmerlib import checkpoints
    folder = os.path.join(tmp, "checkpoints")
    os.makedirs(folder)
    sizes = {"tile_v3.32.sim": 100, "tile_v3.33.sim": 100, "tile_v3.34.sim": 100,
             "tile_v3_from1010.5.sim": 100, "tile_v3_from1010.6.sim": 0, "other_v3.40.sim": 100}
    for name, size in sizes.items():
        with open(os.path.join(folder, name), "wb") as handle:
            handle.write(b"x" * size)
    found = checkpoints.checkpoint_frames(os.path.join(folder, "tile_v3"), ".sim", 977)
    assert sorted(found) == [1008, 1009, 1010, 1014, 1015], sorted(found)
    found = checkpoints.complete(found)
    assert 1015 not in found
    assert checkpoints.pick_checkpoint(found, 977, 1011) == 1010
    assert checkpoints.pick_checkpoint(found, 977, 1020) == 1014
    assert checkpoints.pick_checkpoint(found, 977, 1008) is None


def test_launcher_streams_child_output(tmp):
    """A farm worker sends simmer.exe's output to a file, not a console: a line of
    the child (hython, and husk under it) must land in that file while the child
    still runs, and the launcher's own line must come before it, not at exit."""
    import subprocess
    bundle = os.path.join(tmp, "fake_bundle")
    os.makedirs(bundle)
    release = os.path.join(tmp, "release_child")
    # The fake hython prints without a flush, as husk's Python stats callback does.
    with open(os.path.join(bundle, "simmer.py"), "w") as handle:
        handle.write("import os, time\nprint('child line')\n"
                     "while not os.path.exists(%r):\n    time.sleep(0.1)\n" % release)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = ("import sys\nsys.path.insert(0, %r)\nimport simmer_exe\n"
            "simmer_exe.bundle_folder = lambda: %r\nsys.exit(simmer_exe.main(['-y']))" % (root, bundle))
    environment = dict(os.environ, HYTHON=sys.executable)
    environment.pop("PYTHONUNBUFFERED", None)
    log = os.path.join(tmp, "launcher.log")
    with open(log, "w") as output:
        child = subprocess.Popen([sys.executable, "-c", code], stdout=output, stderr=subprocess.STDOUT,
                                 env=environment)
    text = ""
    try:
        deadline = time.time() + 30
        while "child line" not in text and child.poll() is None and time.time() < deadline:
            time.sleep(0.1)
            with open(log, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        assert child.poll() is None, "child exited before the check: %r" % text
        assert "child line" in text, "child line not in the log while the child runs: %r" % text
        assert text.index("Houdini:") < text.index("child line"), text
    finally:
        open(release, "w").close()
        child.wait(timeout=30)


def render_target(tmp, frames):
    """A RenderTarget built from frames and a temp folder instead of from a Houdini node."""
    target = renders.RenderTarget.__new__(renders.RenderTarget)
    FakeTarget.__init__(target, [os.path.join(tmp, "render.%d.exr" % frame) for frame in frames])
    target.name = "render"
    target.frames = list(frames)
    target.rendering_frame = None
    target.frame_started_at = None
    target.loading = False
    target.started_frames = {}
    target.reset_frame_progress()
    return target


class FakeParm(object):
    def __init__(self, value):
        self.value = value

    def eval(self):
        return self.value

    def set(self, value):
        self.value = value


class FakeRenderRop(object):
    """A USD Render ROP whose render() starts a child that writes husk-style output to the ROP's Output Log."""

    def __init__(self, parms, husk_output):
        self.parms = dict((name, FakeParm(value)) for name, value in parms.items())
        self.husk_output = husk_output

    def name(self):
        return "render"

    def parm(self, name):
        return self.parms.get(name)

    def render(self, frame_range, **kwargs):
        import subprocess
        # Pieces with pauses, so the follower reads the log while the child still writes it.
        child_code = ("import sys, time\nwith open(sys.argv[1], 'ab') as log:\n"
                      "    for piece in %r:\n        log.write(piece)\n        log.flush()\n"
                      "        time.sleep(0.3)\n" % (self.husk_output,))
        subprocess.check_call([sys.executable, "-c", child_code, self.parms["husk_stdout"].eval()])


def test_husk_progress_reaches_the_target(tmp):
    """husk writes to its Output Log, set on the ROP. Its progress lines, ended by CR or by LF,
    must reach the target while it renders, and be printed where simmer prints."""
    import io
    own_log = os.path.join(tmp, "own_husk.log")
    with open(own_log, "wb") as handle:
        handle.write(b"[09:00:00]  99.0% Lap= 0:30:00.00 Left= 0:00:10  (an earlier run)\n")
    husk_output = [b"[03:57:05] >>> Render C:/out/render.1007.exr - 1920x1080 C:/scene.usdc frame: 1007\n",
                   b"[12:51:58]   0.0% Lap= 0:00:32.43 Left= 900:53:59 Mem= 12.30 GiB\n",
                   b"[12:52:23]   3.1% Lap= 0:00:57.58 Left= 0:29:45\r",
                   b"[12:52:31]  12.5% Lap= 0:01:05.50 Left= 0:16:22\r\n",
                   b"ALF_PROGRESS 80%\n",
                   b"[12:52:39]  25.0% Lap= 0:01:13.67 Left= 0:11:52\r"]
    target = render_target(tmp, [1007])
    target.node = FakeRenderRop({"husk_log": 1, "husk_stdout": own_log, "husk_logappend": 0}, husk_output)
    percents = []
    note_output = target.note_output

    def recording(line):
        note_output(line)
        percents.append(target.frame_percent)

    target.note_output = recording
    printed = io.StringIO()
    saved = sys.stdout
    sys.stdout = printed
    try:
        renders.render_frames(target, [1007])
    finally:
        sys.stdout = saved
    # Printed to a log (not a console): husk's lines, without the progress lines the board already shows.
    assert ">>> Render C:/out/render.1007.exr" in printed.getvalue(), printed.getvalue()
    assert "Lap=" not in printed.getvalue() and "ALF_PROGRESS" not in printed.getvalue(), printed.getvalue()
    assert "earlier run" not in printed.getvalue(), printed.getvalue()
    # husk read the Karma stats callback unbuffered, or its lines reach the log a whole frame late.
    assert os.environ.get("PYTHONUNBUFFERED") == "1"
    assert target.rendering_frame == 1007 and not target.loading and 1007 in target.started_frames
    # ALF_PROGRESS is also the ROP's tag for the frames of a range: not read as husk's progress.
    assert sorted(set(percents)) == [0.0, 3.1, 12.5, 25.0], percents
    assert target.frame_percent == 25.0
    # The ROP's own log is kept; a ROP without one gets a log in the temp folder, appended to.
    assert target.node.parm("husk_stdout").eval() == own_log
    rop = FakeRenderRop({"husk_log": 0, "husk_stdout": "", "husk_logappend": 0}, [])
    path = renders.husk_log_path(rop)
    assert path.startswith(tempfile.gettempdir()) and rop.parm("husk_stdout").eval() == path
    assert rop.parm("husk_log").eval() == 1 and rop.parm("husk_logappend").eval() == 1

    # The ETA comes from the rate: 10% in 10 s leaves 90 s of this frame, and 100 s for the next.
    target = render_target(tmp, [2001, 2002])
    target.note_output("[12:00:00]   0.0% Lap= 0:00:30.00 Left= 900:00:00", now=100.0)
    target.note_output("[12:00:10]  10.0% Lap= 0:00:40.00 Left= 0:01:30", now=110.0)
    assert target.frame_seconds_left == 90.0 and target.frame_seconds == 100.0
    board = display.Board([target], "header")
    rows = board.lines(150)
    assert "  5.0%" in rows[0] and board.eta == 190.0, (rows[0], board.eta)
    # A lower percent is the next frame: the rate is measured again from there.
    target.note_output("[12:01:50]   0.0% Lap= 0:02:20.00", now=200.0)
    assert target.progress_start == (200.0, 0.0) and target.frame_percent == 0.0


def test_no_tui_board_prints_one_line_per_change(tmp):
    """Without the full screen, the board prints one plain line when the progress changes:
    no cursor moves, which husk's lines tore into a block repeated down the pane."""
    import io
    target = render_target(tmp, [1007])
    board = display.Board([target], "header")
    output = io.StringIO()
    saved = sys.stdout
    sys.stdout = output
    try:
        for _ in range(3):
            board.render()
        target.note_output("[12:52:31]  12.5% Lap= 0:01:05.50 Left= 0:16:22")
        board.render()
        board.render()
    finally:
        sys.stdout = saved
    lines = output.getvalue().splitlines()
    assert "\033" not in output.getvalue(), repr(output.getvalue())
    assert len(lines) == 2, lines
    assert "  render 1007 0.0%  elapsed " in lines[0] and "  render 1007 12.5%  elapsed " in lines[1], lines

    # Several frames: the frame husk renders now, the range, husk's percent of that frame and the frames done.
    target = render_target(tmp, [1003, 1005, 1007])
    target.start_frame(1003, 100.0, loading=True)
    assert display.status_part(target) == "render 1003 (1003-1007) loading scene 0/3 done"
    target.note_output("[03:57:05] >>> Render C:/out/render.1005.exr (2 of 3) - 64x64 C:/s.usd frame: 1005", now=150.0)
    target.note_output("[03:58:05]  40.0% (2/3, 46.7%) Lap= 0:01:00.00 Left= 0:01:30", now=160.0)
    target.done = 1
    assert display.status_part(target) == "render 1005 (1003-1007) 40.0% 1/3 done", display.status_part(target)


def test_frame_label_one_number_for_one_frame(tmp):
    """'1007' for a single frame, never '1007-1007'; a range shows the frame working now first, in renders and caches."""
    single = render_target(tmp, [1007])
    assert display.frame_range(single) == "1007"
    single.start_frame(1007, 0.0, loading=False)
    assert display.frame_range(single) == "1007"
    several = render_target(tmp, [1003, 1004, 1005])
    assert display.frame_range(several) == "1003-1005"
    several.start_frame(1004, 0.0, loading=False)
    assert display.frame_range(several) == "1004 (1003-1005)"
    cache = FakeTarget([os.path.join(tmp, "c%d.bgeo.sc" % i) for i in range(4)])
    assert display.frame_range(cache) == "0-3"
    caches.current.update(target=cache, frame=2, started_at=0.0)
    try:
        assert display.frame_range(cache) == "2 (0-3)"
    finally:
        caches.current.update(target=None, frame=None, started_at=None)


def test_render_board_one_row_per_rop_and_one_per_frame(tmp):
    """The full screen board: one row for the ROP, then a row per frame: done with its time, the one husk renders
    with its percent and running time, the ones to do. The ETA comes from husk's measured rate."""
    target = render_target(tmp, [1003, 1005, 1007])
    board = display.Board([target], "header")
    open(target.paths[0], "wb").write(b"exr")
    target.note_output("[03:57:05] >>> Render a (1 of 3) - 64x64 s.usd frame: 1003", now=time.time() - 600)
    board.lines(150)
    assert target.frame_times[1003] > 590 and target.rendering_frame is None
    # Timed from husk's frame start: no scene load in that time, so no "(with scene init)".
    assert not display.frame_line(target, 1003, first_of_run=True).endswith(")")
    now = time.time()
    target.note_output("[03:57:05] >>> Render a (2 of 3) - 64x64 s.usd frame: 1005", now=now - 120)
    target.note_output("[03:57:06]   0.0% (2/3, 33.3%) Lap= 0:10:00.00 Left= 0:20:00", now=now - 100)
    target.note_output("[03:57:07]  25.0% (2/3, 41.7%) Lap= 0:10:50.00 Left= 0:15:00", now=now)
    assert target.frame_percent == 25.0 and target.frame_seconds_left == 300.0
    rows = [display.ESCAPE.sub("", row) for row in board.lines(150)]
    # Exactly one row names the ROP; the frame rows under it hold frame numbers only.
    assert sum("render" in row for row in rows) == 1, rows
    assert "1005 (1003-1007)" in rows[0], rows[0]
    assert rows[1].strip().startswith("✓ 1003") and "10m" in rows[1], rows
    assert rows[2].strip()[2:].startswith("1005") and "25.0%" in rows[2] and "2m00s" in rows[2] and "left 5m00s" in rows[2], rows
    assert rows[3].strip() == "1007  to do", rows
    # Measured, not guessed: 300 s left of this frame, then the 1003 frame time for 1007.
    assert 900 <= board.eta <= 910, board.eta


def test_clip_keeps_colour_codes():
    line = display.CYAN + "abcdef" + display.RESET + "ghij"
    assert display.clip(line, 4) == display.CYAN + "abcd" + display.RESET
    assert display.visible_len(display.clip(line, 8)) == 8


def main():
    tmp = tempfile.mkdtemp(prefix="simmer_test_")
    test_launcher_streams_child_output(tmp)
    test_ordered_top_children_skips_unwired()
    test_upstream_wedges_finds_wedge_above_fetch()
    test_cook_rops_restores_load(tmp)
    test_resume_point()
    test_fmt_duration()
    test_make_bar()
    test_coerce()
    test_newest_hip(tmp)
    test_hip_houdini_version(tmp)
    test_target_progress(tmp)
    test_choose_version(tmp)
    test_frame_runs()
    test_previous_run_falls_back_to_log_frame_times()
    test_interleave(tmp)
    test_checkpoint_resume_pick(tmp)
    test_eta_follows_each_target_trend()
    test_eta_ignores_a_finished_ramp_up()
    test_eta_follows_a_finished_sibling_despite_stalls()
    test_eta_follows_an_earlier_run_that_peaks()
    test_logged_frame_times_with_spaces(tmp)
    test_run_line_says_what_is_skipped_and_left()
    test_rop_queue_lines_hidden_frame_lines_kept()
    test_std_handles_given_to_children_are_inheritable()
    test_husk_progress_reaches_the_target(tmp)
    test_no_tui_board_prints_one_line_per_change(tmp)
    test_frame_label_one_number_for_one_frame(tmp)
    test_render_board_one_row_per_rop_and_one_per_frame(tmp)
    test_clip_keeps_colour_codes()
    print("all checks passed")


def test_interleave(tmp):
    calls = []

    class Node(object):
        def __init__(self, name):
            self.name = name

        def render(self, frame_range, **kwargs):
            calls.append((self.name, frame_range))

        def parm(self, name):
            return None

    def target(name):
        t = renders.RenderTarget.__new__(renders.RenderTarget)
        t.node = Node(name)
        t.frames = [1001, 1003, 1005]
        t.paths = [os.path.join(tmp, "%s.%d.exr" % (name, f)) for f in t.frames]
        return t

    renders.cook_renders([target("a"), target("b")], interleave=1)
    assert calls == [("a", (1001, 1001, 1)), ("b", (1001, 1001, 1)),
                     ("a", (1003, 1003, 1)), ("b", (1003, 1003, 1)),
                     ("a", (1005, 1005, 1)), ("b", (1005, 1005, 1))], calls
    del calls[:]
    renders.cook_renders([target("a"), target("b")], interleave=0)
    assert calls == [("a", (1001, 1005, 2)), ("b", (1001, 1005, 2))], calls


def test_frame_runs():
    assert renders.frame_runs([]) == []
    assert renders.frame_runs([1100]) == [(1100, 1100, 1)]
    assert renders.frame_runs(list(range(1001, 1151, 2))) == [(1001, 1149, 2)]
    assert renders.frame_runs([1002, 1004, 1006, 1009]) == [(1002, 1006, 2), (1009, 1009, 1)]
    evens = [f for f in range(1001, 1151) if f % 2 == 0]
    assert renders.frame_runs(evens) == [(1002, 1150, 2)]


def test_choose_version(tmp):
    root = os.path.join(tmp, "Final")

    def target(version, layer):
        t = renders.RenderTarget.__new__(renders.RenderTarget)
        t.paths = [os.path.join(root, version, layer, "%s_%s.%d.exr" % (layer, version, f))
                   for f in (1001, 1002)]
        return t

    def write(version, layer, frame):
        folder = os.path.join(root, version, layer)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "%s_%s.%d.exr" % (layer, version, frame)), "w") as f:
            f.write("x")

    targets = [target("v024", "water"), target("v024", "trunk")]
    assert renders.choose_version(targets) == ("v024", "v024")  # nothing on disk yet
    write("v024", "beauty", 1001)  # another ROP's files: not ours, so a new version
    assert renders.choose_version(targets) == ("v024", "v025")
    write("v025", "water", 1001)  # ours, incomplete: finish it
    assert renders.choose_version(targets) == ("v024", "v025")
    for layer in ("water", "trunk"):
        for frame in (1001, 1002):
            write("v025", layer, frame)
    assert renders.choose_version(targets) == ("v024", "v026")  # complete: never overwrite
    assert renders.with_version("a/v025/x_v025_y.exr", "v025", "v026") == "a/v026/x_v026_y.exr"
    assert renders.with_version("a/v0250/x.exr", "v025", "v026") == "a/v0250/x.exr"



def test_wedge_targets():
    # Each row reads its paths with the wedge value set, and keeps the value to set again before its cook.
    import hou

    class Parm:
        value = 0
        def name(self): return "tile"
        def path(self): return "/tiles/CONTROLS/tile"
        def expression(self): raise hou.OperationFailed()
        def set(self, value): Parm.value = value

    parm = Parm()
    hou.parm = lambda path: parm if path == parm.path() else None
    original = caches.Target
    caches.Target = lambda node: types.SimpleNamespace(paths=["tile_%d" % Parm.value])
    try:
        targets = caches.wedge_targets(["cache"], "/tiles/CONTROLS/tile=4,16")
    finally:
        caches.Target = original
    assert [target.paths for target in targets] == [["tile_4"], ["tile_16"]]
    assert [target.name for target in targets] == ["tile 4", "tile 16"]
    assert targets[1].wedge == (parm, 16)


def test_previous_run_falls_back_to_log_frame_times():
    from simmerlib.display import load_previous_run, parse_duration
    assert parse_duration("41m32s") == 2492
    assert parse_duration("16s") == 16
    assert parse_duration("1h02m") == 3720
    assert parse_duration("--") is None
    folder = tempfile.mkdtemp()
    log = os.path.join(folder, "run.log")
    lines = ["01:24:31  FLIP_Water  frame 977  --", "01:34:09  FLIP_Water  frame 978  9m38s",
             "01:45:51  FLIP_Water  frame 979  11m41s", "08:19:20  resumed"]
    with open(log, "w", encoding="utf-8") as handle:
        handle.write(chr(10).join(lines) + chr(10))
    assert load_previous_run(log + ".state.json", "job", log) == (578 + 701, 2)
    assert load_previous_run(log + ".state.json", "job") == (0.0, 0)


def test_eta_follows_each_target_trend():
    from simmerlib.eta import finish_times

    class Timed(object):
        pass

    def target(frames, times, last_event, first_wait=None, first_frame=None):
        timed = Timed()
        timed.__dict__.update(frames=frames, seen=set(times), frame_times=dict(times), _last_event=last_event,
                              first_wait=first_wait, first_frame=first_frame)
        return timed
    # Active: 10 s at 1, rising 10 s per frame (6 frames: enough for a trend); frames 7 and 8 left,
    # 5 s already spent on frame 7.
    measured = dict((frame, 10.0 * frame) for frame in range(1, 7))
    active = target(list(range(1, 9)), measured, 100.0, first_wait=70.0, first_frame=0)
    # Queued, nothing measured: borrows the mean of the others (active trend 70, 80 s and finished 5 s = 37.5 + 42.5 s)
    # and the start cost 70 - 0 = 70 s.
    queued = target([7, 8], {}, None)
    finished = target([1], {1: 5.0}, 50.0)
    finishes = finish_times([active, queued, finished], now=105.0, last_progress_at=100.0)
    assert abs(finishes[active] - (70 + 80 - 5)) < 1e-6, finishes
    assert abs(finishes[queued] - (145 + 70 + 37.5 + 42.5)) < 1e-6, finishes
    assert finishes[finished] == 0.0
    unknown = target([1], {}, None)
    assert finish_times([unknown], 0.0, 0.0)[unknown] is None
    two_at_once = finish_times([active, queued], now=105.0, last_progress_at=100.0, parallel=2)
    assert abs(two_at_once[active] - 145 / 2.0) < 1e-6


def test_eta_ignores_a_finished_ramp_up():
    from simmerlib.eta import frame_cost_model
    # Whitewater full v18: 8 s per frame at the start, ~57 s from frame 40 on (+ a 110 s checkpoint every 5th).
    times = dict((frame, 8.0 + frame * 1.25) for frame in range(0, 40))
    times.update((frame, 110.0 if frame % 5 == 0 else 57.0) for frame in range(40, 52))
    cost = frame_cost_model(times)
    # The level, not the ramp: frame 140 costs about what the last frames cost (the old all-frames trend gave ~170 s).
    assert 55.0 < cost(140) < 75.0, cost(140)


def test_eta_follows_a_finished_sibling_despite_stalls():
    from simmerlib.eta import scaled_cost_model
    from simmerlib.eta import shared_cost_model

    class Timed(object):
        def __init__(self, frame_times):
            self.frame_times = frame_times
    sibling = Timed(dict((frame, 10.0 * frame) for frame in range(1, 21)))
    tiny = Timed(dict((frame, 0.1) for frame in range(1, 21)))
    running = Timed(dict((frame, 12.0 * frame) for frame in range(1, 11)))
    running.frame_times[8] = 900.0
    running.frame_times[9] = 900.0
    cost = scaled_cost_model(running, [tiny, sibling, running])
    assert abs(cost(20) - 240.0) < 1e-6
    assert cost(8) == 900.0
    assert scaled_cost_model(sibling, [tiny, sibling, running]) is None
    assert scaled_cost_model(Timed({}), [sibling]) is None
    assert shared_cost_model([lambda frame: 1.0, lambda frame: 60.0, lambda frame: 900.0])(1) == 60.0


def test_eta_follows_an_earlier_run_that_peaks():
    from simmerlib.eta import target_cost_model
    from simmerlib.eta import split_spikes

    class Timed(object):
        pass
    # Earlier crop run: work rises 1 s per frame to frame 30, then falls to 2 s; a 40 s checkpoint every 5th frame.
    def crop_work(frame):
        return float(frame) if frame <= 30 else 2.0
    crop = dict((frame, crop_work(frame) + (40.0 if frame % 5 == 0 else 0.0)) for frame in range(1, 61))
    work, overhead = split_spikes(crop)
    assert abs(work[20] - 20.0) < 1.5 and abs(overhead[20] - 40.0) < 1.5, (work[20], overhead[20])
    # Full run, 6x the work, 60 s checkpoints, cut at frame 20: still climbing, so a straight trend climbs forever.
    running = Timed()
    running.frame_times = dict((frame, 6.0 * crop_work(frame) + (60.0 if frame % 5 == 0 else 0.0)) for frame in range(1, 21))
    running.histories = [crop]
    cost = target_cost_model(running, [running])
    assert abs(cost(51) - 12.0) < 1.0, cost(51)
    assert abs(cost(55) - 72.0) < 3.0, cost(55)
    assert cost(20) == running.frame_times[20]
    # A frame no earlier run has falls back to the trend.
    assert cost(70) > 0


def test_logged_frame_times_with_spaces(tmp):
    from simmerlib.display import load_logged_frame_times
    log = os.path.join(tmp, "tiles.log")
    with open(log, "w", encoding="utf-8") as handle:
        lines = ["19:06:13  tile 4  frame 989  --", "19:07:05  tile 4  frame 990  51s",
                 "19:08:59  tile 4  frame 991  1m54s", "19:03:23  resumed"]
        handle.write(chr(10).join(lines) + chr(10))
    assert load_logged_frame_times(log) == {"tile 4": {990.0: 51, 991.0: 114}}


def test_run_line_says_what_is_skipped_and_left():
    target = types.SimpleNamespace(name="render", frames=list(range(977, 1026, 2)), total=25)
    target.seen = set(target.frames) - set(range(1011, 1024, 2))
    line = display.run_line(target)
    assert line.endswith("render  start  18 of 25 on disk, skipped; to do 7: 1011-1023 by 2"), line
    target.seen = set(target.frames)
    assert "all 25 frames on disk (977-1025 by 2), nothing to do" in display.run_line(target)
    assert display.frame_list([1001]) == "1001"


def test_rop_queue_lines_hidden_frame_lines_kept():
    assert display.ROP_QUEUE_LINE.match("17:31:19 render frame 1011 (1 of 7)")
    assert display.ROP_QUEUE_LINE.match("Rendering 7 frames ( from 1011 to 1023 by 2)")
    assert not display.ROP_QUEUE_LINE.match("17:58:02  render  frame 1011  26m43s")
    first = types.SimpleNamespace(name="render", last_frame_time=2900.0, queues_all_frames=True)
    assert display.frame_line(first, 1011, first_of_run=True).endswith("frame 1011  48m20s  (with scene init)")
    assert not display.frame_line(first, 1013).endswith(")")


def test_std_handles_given_to_children_are_inheritable():
    if os.name != "nt":
        return
    import ctypes
    import msvcrt
    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    kernel32.SetStdHandle.argtypes = (ctypes.c_ulong, ctypes.c_void_p)
    saved = [kernel32.GetStdHandle(std) for std in (-11, -12)]
    with tempfile.TemporaryFile() as log:
        try:
            display.Screen._set_std_handles(log.fileno())
            # A non-inheritable handle reaches husk dead: its Output Log stays at 0 bytes.
            assert os.get_handle_inheritable(msvcrt.get_osfhandle(log.fileno()))
        finally:
            for std, handle in zip((-11, -12), saved):
                kernel32.SetStdHandle(std, handle)


if __name__ == "__main__":
    main()
