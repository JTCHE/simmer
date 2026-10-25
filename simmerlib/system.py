"""The machine: console modes, crash dialogs, sleep, RAM, VRAM, a running Houdini GUI."""

import ctypes
import os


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


def houdini_gui_running():
    if os.name != "nt":
        return False
    try:
        import subprocess
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq houdini.exe", "/NH"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return "houdini.exe" in out.lower()
    except Exception:
        return False
