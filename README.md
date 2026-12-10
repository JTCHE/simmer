# simmer

Cook Houdini caches from the terminal, with a live progress board.

A File Cache SOP or a TOP network gives you almost nothing to look at while it
runs: no count of caches finished, no frames-per-cache, no ETA. simmer runs the
cook under `hython` and draws a board that answers those questions once a
second.

```
  + Environment_Collider     [████████████████████████████] 100.0%  73/73   took 4m12s
  > Skin_Simulation          [█████████▓▒░░░░░░░░░░░░░░░░░]  34.4%  55/160  last 18s
    Aura_Walking             [░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0.0%  0/160
    Aura_Hole                [░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0.0%  0/73
    Main_Char_Walking_Trail  [░░░░░░░░░░░░░░░░░░░░░░░░░░░░]   0.0%  0/160
  ------------------------------------------
    TOTAL                    [██████▒░░░░░░░░░░░░░░░░░░░░░]  22.6%  128/566  21m04s  ETA 1h48m [Tue 23:41]  RAM 41/64GB
```

## Requirements

- Windows with Houdini installed (`hython` runs simmer; no other dependency).
- Plain Python 3 only to run the tests or build the `.exe`.

## Install

```bat
git clone https://github.com/JTCHE/simmer.git
```

## Use

```bat
simmer.bat --hip scene.hip --top /obj/geo1/cache_all
simmer.bat --hip scene.hip --rop /obj/geo1/mycache --rop /obj/geo1/other
simmer.bat --hip scenes_dir --render /stage --exclude /stage/usdrender_final
```

Run `python simmer.py` (or `simmer.bat` with no flags) to print the help.

The launcher runs the Houdini that saved the scene (read from
`_HIP_SAVEVERSION` in the `.hip` by `hip_version.ps1`). A newer Houdini opens an
older scene without the plug-ins built for it, so the scene can fail to load.
When that install is missing, it falls back to the newest one. Set `HYTHON` to
a `hython.exe` path to skip the search (`simmer.exe` only).

A project keeps a one-line `.bat` of its own:

```bat
@echo off
call "C:\tools\simmer\simmer.bat" --hip "%~dp0houdini" --top /obj/fx/cache_all %*
```

### Optional: one portable simmer.exe

`simmer_exe.py` does the launcher's job in one file you can copy to any PC
with Houdini, without this folder:

```bat
python -m pip install pyinstaller
python -m PyInstaller --onefile --name simmer --add-data "simmer.py;." --add-data "simmerlib\*.py;simmerlib" simmer_exe.py
```

The result is `dist\simmer.exe`; it takes the same flags as `simmer.bat`.

## Flags

| Flag | What it does |
| --- | --- |
| `--hip PATH` | Scene to load. Required. A directory means the newest `.hip` inside it, so a project `.bat` survives a version bump. |
| `--top PATH` | TOP network to cook. Every `ropfetch` that its output (display) node pulls becomes a watched cache; one wired out of that chain is not cooked and not watched. PDG decides the order. |
| `--rop PATH` | File Cache SOP to cook directly. Repeatable; cooked in the order given. |
| `--render PATH` | USD Render ROP, or a network (e.g. `/stage`) whose render ROPs all run, in network order. Bypassed ROPs are skipped. Repeatable. |
| `--exclude PATTERN` | Render ROP path not to run (fnmatch), e.g. `/stage/usdrender_final`. Repeatable. |
| `--keep-version` | Render to the version the scene names; do not pick one from disk. |
| `--frames START [END]` | Cook this range, or one frame (a hero frame), instead of the range each cache node carries. A hero frame goes into the render version already started. Replaces `f1`/`f2`, expressions included. |
| `--env NAME=VALUE` | Set a Houdini variable after the scene loads, e.g. `JOB=D:/projects/shot`. A `.hip` keeps the `$JOB` of the PC that saved it. Repeatable. |
| `--set PARM=VALUE` | Write a parameter before cooking, e.g. `--set "/obj/geo1/cache/version=8"`. Repeatable. Replaces an expression when it finds one, and says so. Quote it: `cmd` splits an unquoted argument at the `=`. |
| `--step N` | Every Nth frame of the range (sets `f3`). A render only fills the frames that are missing, so `--step 2` then `--step 1` renders the odd frames, then only the even ones. |
| `--interleave N` | Render N frames of each render ROP in turn, so all layers grow together (`1` = one frame of each). Default `0`: each ROP end to end. Each turn starts husk again and loads the scene: measured on a 6-layer Karma XPU shot, 23 s per layer frame interleaved against 12 s in one husk process. Use it for a run you comp while it renders, not under a deadline. |
| `--resume-parm PARM` | Sim restart frame parameter, e.g. `/obj/sim/solver/resume_frame`. On a resume of a `--rop` cache, simmer sets it to the last complete file on disk and cooks from the frame after it (the last file may be cut off by the stop, so it is cooked again). 0 when the cache starts from scratch. The scene must restart the sim from that cached frame. |
| `--resume-dop DOPNET` | DOP network that writes checkpoints. On a resume, the sim loads the newest checkpoint before the first missing frame, so new frames continue the exact state on disk (no pop). |
| `--wedge PARM=V1,V2` | Cook every `--rop` once per value of `PARM`, one board row each, in one Houdini session. A row whose files are all on disk is skipped. |
| `--follow COMMAND` | Command to run beside the cook at low priority (e.g. a live playblast). Stopped when the cook ends. |
| `--dry-run` | Print the resolved targets and what is already on disk. Cook nothing. |
| `--allow-existing` | Cook even when a target already has files on disk. Without it simmer refuses (exit 2), so a finished cache is never replaced by accident. Needed to resume a run. |
| `--log PATH` | File that gets everything Houdini and the renderer print. Its last lines show under the board. Default: `simmer.log` in the temp folder. |
| `--no-tui` | No full-screen view: one plain status line each time the progress changes (`19:42:10  render 1005 (1003-1007) 12.5% 1/3 done  elapsed 14m02s  ETA 21m56s (Thu 20:04)`). husk's own lines stay in its Output Log (its path is printed once). Used on its own when the output is not a console. |
| `-y` / `--yes` | Launcher only: no pause at the end, so scripts can chain. |

## Render versions

With `--render`, simmer reads the file each ROP writes (the `productName` of
its render settings' products) and finds the `vNNN` folder in that path. It
looks at the newest `vNNN` folder on disk next to it:

- it holds some but not all of these ROPs' frames: the last render was cut
  off, so simmer finishes it, from the frame before the first missing one;
- it holds none of them, or all of them: simmer renders into the next
  version, so a finished render is never written over.

It writes the chosen version over the old one in every string parameter under
the `--render` network (folder and file name), in memory only: the `.hip` is
not saved. A project keeps one `.bat` that never changes on a version bump.

## Full-screen view

In a console, simmer takes the whole window (the alternate screen, as `less`
or `htop` do) and repaints it once a second: the board on top, the last lines
of the log below. Everything Houdini, husk and Python print goes to the log
file, so nothing can scroll the board away. On exit the console comes back as
it was, with the result and the log path.

Each frame that lands adds one line to the log, such as
`09:12:41  Main_Water  frame 1004  2m29s`: which frame, and how long it took.
Each run starts with one line per target that says what it skips and what is
left, such as `17:31:05  render  start  18 of 25 on disk, skipped; to do 7: 1011-1023 by 2`.
A render's first frame is timed from when husk got the job, so it ends in
`(with scene init)`. The USD Render ROP's own `render frame 1011 (1 of 7)` lines
only mean queued (all at once, to one husk): they stay in the file, hidden under the board.

A render's bar moves inside a frame too: simmer turns on the ROP's husk Output Log
(or reads the one already set) and follows it. husk's `>>> Render ... frame: 1005`
line says which frame it starts, and its `12.5% Lap= ...` progress lines (`-V 3a`
or higher) give the percent of that frame. Under the ROP's row, one row per frame:
done frames with their time (from husk's frame start to the file), the frame
rendering now with its percent, running time and time left at its measured rate,
and the frames to do. The ETA is the rest of the current frame at that rate, plus
each frame left at the median measured frame time. simmer runs husk with
`PYTHONUNBUFFERED=1`: Karma's progress lines come from Python, which holds a whole
frame of them in its buffer when they go to a file.

## Files

| File | What it holds |
| --- | --- |
| `simmer.bat` | Launcher: picks the Houdini that saved the scene, runs `simmer.py`. |
| `hip_version.ps1` | Reads the Houdini version that saved a `.hip`, for the launcher. |
| `simmer_exe.py` | Same launcher as one Python file, the source of `simmer.exe`. |
| `simmer.py` | The run order. |
| `simmerlib/cli.py` | Flags and help. |
| `simmerlib/caches.py` | File Cache SOP targets, TOP and ROP cooks. |
| `simmerlib/checkpoints.py` | Restart a DOP sim from its checkpoint files. |
| `simmerlib/renders.py` | USD Render ROP targets, version picking, frames to render. |
| `simmerlib/scene.py` | Which `.hip` to load, its Houdini version, `--set` and `--frames`. |
| `simmerlib/display.py` | The board and the full-screen view. |
| `simmerlib/eta.py` | Time left per target from measured frame times. |
| `simmerlib/system.py` | Console modes, sleep, crash dialogs, RAM, VRAM. |
| `tests/test_simmer.py` | Self-check without Houdini: `python tests/test_simmer.py`. |

## How progress is measured

From the filesystem. simmer resolves the exact path each target will write for
each frame, then counts the files that exist, once a second. That signal is the
same whether PDG batches the frames, runs them out of process, or a File Cache
ROP writes them in a single blocking call — and it stays honest across a
restart, because the files that are already there are already counted.

Frame cost is tracked per target with a reactive moving average (a late pyro
frame costs several times an early one, so a slow average lies about the
remaining time). A target that has not written anything yet is estimated with
the mean cost of the frames written so far this session.

## Known ceilings

- No process restart between frames to release DOP memory. A long pyro sim
  driven by `--rop` in one `hython` grows its RAM until the machine gives up. In
  `--top` mode, a scheduler that runs work items out of process avoids that.
  Add a restart loop if `--rop` mode turns out to need one.
- Resume for `--rop` cooks from the first missing frame to the end. A hole in
  the middle of a cached range is re-cooked along with everything after it.
- `--frames` and `--set` never write the `.hip`. In `--top` mode the work items
  cook out of process and load a scene from disk, so simmer saves the changed
  scene as `.simmer_<name>.hip` next to it and cooks that. Without this the
  overrides were silently ignored. `--hip <folder>` skips these copies.
- A run that ends with frames missing exits 1 and names the caches, even when
  PDG reports success (another version or range was written).
- The board shows GPU memory (`nvidia-smi`). Axiom slows down several times
  when the card is full and it spills into system RAM.
- simmer keeps Windows awake while it runs, so an overnight cook is not
  stopped by sleep.
