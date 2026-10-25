"""What a person sees: the progress board, and the full-screen view around it."""

import ctypes
import datetime
import os
import re
import shutil
import sys
import time

from .system import get_ram_gb, get_vram_gb


BAR_WAVE = "░▒▓▒"


BAR_FILL = "█"


BAR_EMPTY = "░"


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


class Board(object):
    """Redraws a fixed block of lines in place, one line per target."""

    def __init__(self, targets, header, screen=None):
        self.targets = targets
        self.header = header
        self.screen = screen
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

        if self.screen is not None:
            self.screen.draw(self.header, lines)
        else:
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
    """The full-screen view: the board on top, the tail of the log below.

    Everything Houdini, husk and Python print goes to the log file instead of
    the console (file descriptors 1 and 2 and the Windows std handles are
    pointed at it), so nothing can scroll the board or print over it. The
    board is drawn from the top-left corner of the alternate screen on every
    tick. close() gives the console back as it was.
    """

    ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")

    def __init__(self, log_path):
        self.log_path = os.path.abspath(log_path)
        self.console = open("CONOUT$" if os.name == "nt" else "/dev/tty", "w",
                            encoding="utf-8", errors="replace")
        self.old_cp = None
        if os.name == "nt":
            kernel32 = ctypes.windll.kernel32
            self.old_cp = kernel32.GetConsoleOutputCP()
            kernel32.SetConsoleOutputCP(65001)
        self.log = open(self.log_path, "a", encoding="utf-8", errors="replace", buffering=1)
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
        try:
            with open(self.log_path, "rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - 32768))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return []
        lines = []
        for line in text.splitlines():
            line = self.ESCAPE.sub("", line).split("\r")[-1].rstrip()
            if line:
                lines.append(line[:width])
        return lines[-count:] if count > 0 else []

    def draw(self, header, board_lines):
        size = self.size()
        width = size.columns - 1
        clock = time.strftime("%H:%M:%S")
        title = " simmer  %s" % header
        top = [title + " " * max(1, width - len(title) - len(clock)) + clock,
               " " + "=" * (width - 1)]
        body = [line[:width] for line in board_lines]
        log_head = [" log  %s" % self.log_path, " " + "-" * (width - 1)]
        room = size.lines - len(top) - len(body) - len(log_head) - 1
        tail = ["   " + line for line in self.log_tail(room, width - 3)]
        lines = (top + body + log_head + tail)[:size.lines - 1]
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
