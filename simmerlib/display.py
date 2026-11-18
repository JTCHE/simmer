"""What a person sees: the progress board, and the full-screen view around it."""

import ctypes
import json
import datetime
import os
import re
import sys
import time

from .system import get_ram_gb, get_vram_gb


# A bar is one thin line: the done part in colour, the rest dim. Shade blocks
# (the old look) render as a dotted grid in Cascadia and most console fonts.
BAR_CELL = "━"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
DONE_MARK = "✓"

RESET = "\033[0m"
DIM = "\033[90m"
BOLD = "\033[1m"
CYAN = "\033[36m"
GREEN = "\033[32m"
ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def visible_len(text):
    return len(ESCAPE.sub("", text))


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
    return "ETA %s (%s %s)" % (fmt_duration(seconds), end.strftime("%a"), end.strftime("%H:%M"))


def frame_line(target, frame):
    """'09:12:41  Main_Water  frame 1004  2m29s': which frame landed, and its cost."""
    label = "%d" % frame if frame == int(frame) else "%g" % frame
    return "%s  %s  frame %s  %s" % (time.strftime("%H:%M:%S"), target.name, label,
                                     fmt_duration(target.last_frame_time))


def make_bar(fraction, width, colour=CYAN):
    """A bar of exactly `width` cells: the done part in `colour`, the rest dim."""
    filled = int(round(width * max(0.0, min(1.0, fraction))))
    return "%s%s%s%s%s" % (colour, BAR_CELL * filled, DIM, BAR_CELL * (width - filled), RESET)


class Board(object):
    """One row per target, a total row and a status line.

    `lines(width)` builds the rows; render() polls the targets and draws them,
    full screen through a Screen, or in place under the text already printed.
    """

    def __init__(self, targets, header, screen=None, state_path=None):
        self.targets = targets
        self.header = header
        self.screen = screen
        self.started_at = time.time()
        # Time spent by earlier runs of the same job, so "elapsed" survives a resume.
        self.state_path = state_path
        self.previous_elapsed, self.previous_frames = load_previous_run(state_path, header, screen.log_path if screen is not None else None)
        self.state_saved_at = 0.0
        self.lines_drawn = 0
        self.tick = 0
        self.vram = (-1.0, -1.0)
        # The filesystem cannot say which target a scheduler is working on
        # before that target writes its first file. The last one that gained a
        # frame is the only honest guess, so nothing is marked until then.
        self.last_gainer = None
        self.name_width = max([len(t.name) for t in targets] + [len("TOTAL")])
        # Frames already on disk are not work done by this run: without this
        # baseline they made the time per frame, and so the ETA, far too low.
        for target in targets:
            target.seen = set(target.frames_on_disk())
            target.done = len(target.seen)
            target.baseline = target.done
            if target.done >= target.total:
                target.finished_at = self.started_at

    def save_state(self, now, force=False):
        if not self.state_path or (not force and now - self.state_saved_at < 30):
            return
        self.state_saved_at = now
        done_here = sum(t.done - getattr(t, "baseline", 0) for t in self.targets)
        state = {"header": self.header, "elapsed": self.previous_elapsed + now - self.started_at,
                 "frames": self.previous_frames + done_here}
        try:
            with open(self.state_path, "w", encoding="utf-8") as handle:
                json.dump(state, handle)
        except OSError:
            pass

    def _row(self, mark, label, done, total, extra, bar_width, colour, bold=False):
        fraction = done / float(total) if total else 0.0
        name = "%-*s" % (self.name_width, label)
        if bold:
            name = BOLD + name + RESET
        return "  %s %s  %s  %5.1f%%  %*d/%d%s" % (
            mark, name, make_bar(fraction, bar_width, colour),
            fraction * 100, len(str(total)), done, total, extra)

    def lines(self, width):
        now = time.time()
        for target in self.targets:
            if target.poll(now):
                self.last_gainer = target
                if self.screen is not None:
                    # Goes to the log, so the tail under the board lists each frame.
                    for frame in target.new_frames:
                        print(frame_line(target, frame))

        done_total = sum(t.done for t in self.targets)
        grand_total = sum(t.total for t in self.targets)
        done_here = sum(t.done - getattr(t, "baseline", 0) for t in self.targets)
        elapsed = now - self.started_at
        # Remaining frames at this run's overall rate. A sum of per-target
        # rates counts the same hour once per target when targets take turns
        # (--interleave) or cook in parallel (TOP): 6 layers showed 19 h for 3.
        remaining = sum(t.remaining for t in self.targets)
        # Earlier runs of the same job count too, so a resume starts with a real ETA.
        frames_timed = self.previous_frames + done_here
        time_spent = self.previous_elapsed + elapsed
        eta = remaining * time_spent / frames_timed if frames_timed else -1.0

        # The rest of the row after the bar: "  100.0%  75/75  took 1h02m" at most.
        bar_width = max(10, min(48, width - self.name_width - 40))
        spinner = SPINNER[self.tick % len(SPINNER)]
        rows = []
        for target in self.targets:
            finished = target.remaining == 0
            active = target is self.last_gainer and not finished
            extra = ""
            if target.last_frame_time >= 0 and not finished:
                extra = "  last %s" % fmt_duration(target.last_frame_time)
            elif finished and target.finished_at and target.started_at:
                extra = "  took %s" % fmt_duration(target.finished_at - target.started_at)
            if finished:
                mark, colour = GREEN + DONE_MARK + RESET, GREEN
            elif active:
                mark, colour = CYAN + spinner + RESET, CYAN
            else:
                mark, colour = " ", CYAN
            rows.append(self._row(mark, target.name, target.done, target.total, extra,
                                  bar_width, colour))

        rows.append("  " + DIM + "─" * (self.name_width + bar_width + 20) + RESET)
        # The total row always spins: the sign that simmer is alive even while
        # a target renders its first frame and writes nothing.
        total_mark = GREEN + DONE_MARK + RESET if done_total >= grand_total else spinner
        rows.append(self._row(total_mark, "TOTAL", done_total, grand_total, "", bar_width,
                              GREEN if done_total >= grand_total else CYAN, bold=True))

        ram_used, ram_total = get_ram_gb()
        # nvidia-smi costs a process launch, so read it every fifth tick only.
        if self.tick % 5 == 0:
            self.vram = get_vram_gb()
        self.save_state(now)
        status = ["elapsed %s" % fmt_duration(self.previous_elapsed + elapsed), fmt_eta(eta)]
        if ram_total > 0:
            status.append("RAM %.0f/%.0f GB" % (ram_used, ram_total))
        if self.vram[1] > 0:
            status.append("VRAM %.1f/%.0f GB" % self.vram)
        rows.append("    " + DIM + "   ".join(status) + RESET)
        return rows

    def live_line(self):
        """'09:31:07  FLIP_Water  frame 1000  4m12s ...': the frame cooking now and its running time.

        Before the first frame starts, the time since launch is scene init
        (loading the hip, and a checkpoint on a resume)."""
        try:
            from . import caches
        except ImportError:
            return None
        now = time.time()
        current = caches.current
        if current["started_at"] is None:
            return "%s  scene init  %s" % (time.strftime("%H:%M:%S"), fmt_duration(now - caches.PROCESS_STARTED_AT))
        frame = current["frame"]
        label = "%d" % round(frame) if abs(frame - round(frame)) < 1e-4 else "%g" % frame
        return "%s  %s  frame %s  %s ..." % (time.strftime("%H:%M:%S"), current["target"].name, label,
                                            fmt_duration(now - current["started_at"]))

    def render(self):
        if self.screen is not None:
            self.screen.draw(self.header, self.lines(self.screen.size().columns - 1), self.live_line())
        else:
            columns = os.get_terminal_size().columns if sys.stdout.isatty() else 120
            lines = [""] + self.lines(columns - 1) + [""]
            out = []
            if self.lines_drawn:
                out.append("\033[%dA" % self.lines_drawn)
            for line in lines:
                out.append("\r\033[2K" + line + "\n")
            sys.stdout.write("".join(out))
            sys.stdout.flush()
            self.lines_drawn = len(lines)
        self.tick += 1


class Screen(object):
    """The full-screen view: the board on top, the tail of the log below, newest line first.

    Everything Houdini, husk and Python print goes to the log file instead of
    the console (file descriptors 1 and 2 and the Windows std handles are
    pointed at it), so nothing can scroll the board or print over it. The
    board is drawn from the top-left corner of the alternate screen on every
    tick. close() gives the console back as it was.
    """

    # Husk prints one of these per frame; the frame lines already say it.
    LOG_NOISE = ("ALF_PROGRESS",)

    def __init__(self, log_path):
        self.log_path = os.path.abspath(log_path)
        self.console = open("CONOUT$" if os.name == "nt" else "/dev/tty", "w",
                            encoding="utf-8", errors="replace")
        self.old_cp = None
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            self.old_cp = kernel32.GetConsoleOutputCP()
            kernel32.SetConsoleOutputCP(65001)
        # The log keeps earlier runs, so a resume still shows the frames cooked before it.
        resumed = os.path.isfile(self.log_path) and os.path.getsize(self.log_path) > 0
        self.log = open(self.log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        if resumed:
            self.log.write("%s  resumed\n" % datetime.datetime.now().strftime("%H:%M:%S"))
        sys.stdout.flush()
        sys.stderr.flush()
        self.saved = (os.dup(1), os.dup(2), sys.stdout, sys.stderr)
        os.dup2(self.log.fileno(), 1)
        os.dup2(self.log.fileno(), 2)
        self._set_std_handles(self.log.fileno())
        sys.stdout = sys.stderr = self.log
        self.console.write("\033[?1049h\033[?25l\033[2J")
        self.console.flush()

    @staticmethod
    def _set_std_handles(fd):
        """Child processes (husk) take the Windows std handles, not the C fds."""
        if os.name != "nt":
            return
        import msvcrt
        handle = msvcrt.get_osfhandle(fd)
        for std in (-11, -12):  # stdout, stderr
            ctypes.windll.kernel32.SetStdHandle(std, handle)

    def size(self):
        # On Windows os.get_terminal_size takes only fds 0-2, and those now
        # point at the log: ask the console handle itself.
        if os.name == "nt":
            import msvcrt
            from ctypes import wintypes

            class ScreenInfo(ctypes.Structure):
                _fields_ = [("size", wintypes._COORD), ("cursor", wintypes._COORD),
                            ("attributes", wintypes.WORD),
                            ("window", wintypes.SMALL_RECT),
                            ("max_size", wintypes._COORD)]

            info = ScreenInfo()
            handle = msvcrt.get_osfhandle(self.console.fileno())
            if ctypes.windll.kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                return os.terminal_size((info.window.Right - info.window.Left + 1,
                                         info.window.Bottom - info.window.Top + 1))
            return os.terminal_size((120, 30))
        try:
            return os.get_terminal_size(self.console.fileno())
        except OSError:
            return os.terminal_size((120, 30))

    def log_tail(self, count, width):
        if count <= 0:
            return []
        try:
            with open(self.log_path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 32768))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return []
        lines = []
        for line in text.splitlines():
            line = ESCAPE.sub("", line).split("\r")[-1].rstrip()
            if line.strip() and not line.lstrip().startswith(self.LOG_NOISE):
                lines.append(line[:width])
        # Newest line on top, older lines below it.
        return lines[-count:][::-1]

    def draw(self, header, board_lines, live_line=None):
        size = self.size()
        width = size.columns - 1
        clock = time.strftime("%H:%M:%S")
        title = " %ssimmer%s  %s" % (BOLD, RESET, header)
        gap = max(1, width - visible_len(title) - len(clock) - 1)
        top = [title + " " * gap + DIM + clock + RESET,
               " " + DIM + "─" * (width - 1) + RESET, ""]
        path = self.log_path
        if len(path) > width - 7:
            path = "…" + path[-(width - 8):]
        log_head = ["", " %slog%s  %s%s%s" % (BOLD, RESET, DIM, path, RESET),
                    " " + DIM + "─" * (width - 1) + RESET]
        room = size.lines - len(top) - len(board_lines) - len(log_head) - 1
        tail = ["   " + DIM + line + RESET for line in self.log_tail(room - (1 if live_line else 0), width - 3)]
        if live_line:
            # The cooking frame on top, bright, above the frames already written.
            tail.insert(0, "   " + BOLD + live_line[:width - 3] + RESET)
        lines = (top + board_lines + log_head + tail)[:size.lines - 1]
        self.console.write("\033[H" + "".join(line + "\033[K\n" for line in lines) + "\033[J")
        self.console.flush()

    def close(self):
        self.console.write("\033[?25h\033[?1049l")
        self.console.flush()
        sys.stdout.flush()
        out, err, sys.stdout, sys.stderr = self.saved
        os.dup2(out, 1)
        os.dup2(err, 2)
        self._set_std_handles(1)
        if os.name == "nt" and self.old_cp:
            ctypes.windll.kernel32.SetConsoleOutputCP(self.old_cp)
        self.log.close()
        self.console.close()


def watch(board, stop_event, interval=1.0):
    """Redraw once a second. A drawing error must not end the redraws: it
    goes to the log once and the next tick tries again."""
    failed = False
    while True:
        try:
            board.render()
        except Exception:
            if not failed:
                import traceback
                traceback.print_exc()
                failed = True
        if stop_event.wait(interval):
            break
    try:
        board.render()
    except Exception:
        pass


def parse_duration(text):
    """Seconds in a frame time such as "41m32s", "16s" or "1h02m"; None for "--" or anything else."""
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", text)
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (int(group or 0) for group in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def load_logged_frames(log_path):
    """(seconds, frames) summed from the frame lines of a simmer log, else (0, 0)."""
    total, frames = 0.0, 0
    try:
        with open(log_path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.split()
                if len(parts) >= 5 and parts[2] == "frame":
                    seconds = parse_duration(parts[4])
                    if seconds is not None:
                        total += seconds
                        frames += 1
    except (OSError, TypeError):
        return 0.0, 0
    return total, frames


def load_previous_run(state_path, header, log_path=None):
    """(seconds, frames cooked) by earlier runs with the same header (same hip and targets).
    Without a matching state file, the frame times written in the log are used, so a resume
    of a log whose state file was lost still starts with a real ETA."""
    try:
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
        if state.get("header") == header:
            return float(state.get("elapsed", 0.0)), int(state.get("frames", 0))
    except (OSError, TypeError, ValueError):
        pass
    return load_logged_frames(log_path) if log_path else (0.0, 0)
