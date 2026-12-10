"""simmer.exe - portable launcher. One file to copy to any PC with Houdini.

Finds hython, then runs the simmer.py bundled inside the exe with every argument.
The same job as simmer.bat + hip_version.ps1, without needing this folder.

    simmer.exe --hip scene.hip --rop /obj/geo1/mycache
    -y / --yes     no pause at the end, so scripts can chain
    HYTHON=path    use this hython, skip the search

Build: build_exe.bat (PyInstaller, one file in dist\).
"""
import glob
import os
import re
import subprocess
import sys

HIP_EXTENSIONS = (".hip", ".hipnc", ".hiplc")
INSTALL_PATTERNS = (
    r"C:\Program Files\Side Effects Software\Houdini*\bin\hython.exe",
    r"C:\Houdini*\bin\hython.exe",
)


def bundle_folder():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def newest_hip(path):
    """A directory means its newest .hip, the same rule simmer.py uses."""
    if not os.path.isdir(path):
        return path
    hips = [os.path.join(path, name) for name in os.listdir(path)
            if name.endswith(HIP_EXTENSIONS) and not name.startswith(".simmer_")]
    return max(hips, key=os.path.getmtime) if hips else None


def hip_version(path):
    """Houdini version that saved the scene, e.g. 21.0.829, or None."""
    hip = newest_hip(path)
    if not hip or not os.path.isfile(hip):
        return None
    with open(hip, "rb") as handle:
        head = handle.read(65536).decode("latin-1")
    match = re.search(r"_HIP_SAVEVERSION = '([^']+)'", head)
    return match.group(1) if match else None


def version_numbers(hythonPath):
    folder = os.path.basename(os.path.dirname(os.path.dirname(hythonPath)))
    return tuple(int(number) for number in re.findall(r"\d+", folder))


def find_hython(savedVersion):
    """Returns (hython path, why). Prefers the Houdini that saved the scene, then its major version, then the newest."""
    if os.environ.get("HYTHON"):
        return os.environ["HYTHON"], "HYTHON"
    installs = [path for pattern in INSTALL_PATTERNS for path in glob.glob(pattern)]
    installs.sort(key=version_numbers, reverse=True)
    if not installs:
        return None, ""
    if savedVersion:
        wanted = tuple(int(number) for number in savedVersion.split("."))
        for path in installs:
            if version_numbers(path) == wanted:
                return path, "saved the scene"
        for path in installs:
            if version_numbers(path)[:1] == wanted[:1]:
                return path, "same major version as the scene (%s)" % savedVersion
    return installs[0], "newest"


def main(argv):
    # A farm worker sends this output to a file, where Python holds lines until exit.
    sys.stdout.reconfigure(line_buffering=True)
    skipPause = any(argument in ("-y", "--yes") for argument in argv)
    simmerArgs = [argument for argument in argv if argument not in ("-y", "--yes")]
    hip = simmerArgs[simmerArgs.index("--hip") + 1] if "--hip" in simmerArgs[:-1] else None
    hython, why = find_hython(hip_version(hip) if hip else None)
    if not hython:
        print("ERROR: no Houdini found. Set HYTHON to the hython.exe path.")
        exitCode = 1
    else:
        print("Houdini: %s (%s)" % (hython, why))
        os.system("title simmer")
        script = os.path.join(bundle_folder(), "simmer.py")
        # Every Python under it (simmer.py, husk's Karma stats callback) then writes each line at once.
        exitCode = subprocess.call([hython, script] + simmerArgs,
                                   env=dict(os.environ, PYTHONUNBUFFERED="1"))
        print("\n  Done." if exitCode == 0 else "\n  FAILED with exit code %d." % exitCode)
    if not skipPause:
        input("Press Enter to close.")
    return exitCode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
