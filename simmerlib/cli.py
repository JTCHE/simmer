"""Command-line flags. No hou import, so the help prints under plain Python."""

import argparse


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
    parser.add_argument("--render", action="append", default=[], metavar="PATH",
                        help="USD Render ROP, or a network (e.g. /stage) whose "
                             "render ROPs all run. Bypassed ROPs are skipped. "
                             "Repeatable. The output version is picked from "
                             "disk: the last render is finished if incomplete, "
                             "else a new version folder is made.")
    parser.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                        help="Render ROP path (fnmatch pattern) not to run, "
                             "e.g. /stage/usdrender_final. Repeatable.")
    parser.add_argument("--keep-version", action="store_true",
                        help="Render to the version the scene names, without "
                             "picking one from disk.")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                        help="Set a Houdini variable after the scene loads, "
                             "e.g. JOB=D:/projects/shot. A .hip keeps the $JOB "
                             "of the PC that saved it; this points it at this PC. "
                             "Repeatable.")
    parser.add_argument("--set", action="append", default=[], metavar="PARM=VALUE",
                        help="Set a parameter before cooking, e.g. "
                             "/obj/geo1/cache/version=8. Repeatable.")
    parser.add_argument("--frames", nargs="+", type=int, default=None,
                        metavar="FRAME",
                        help="Cook START END instead of the range each cache "
                             "node carries, or one frame (e.g. a hero frame). "
                             "Overwrites f1/f2 on every target, expressions "
                             "included.")
    parser.add_argument("--step", type=int, default=None, metavar="N",
                        help="Every Nth frame of the range (sets f3). Run with "
                             "--step 2 for a full pass on every 2nd frame, then "
                             "--step 1: a render only fills the frames missing.")
    parser.add_argument("--log", default=None, metavar="PATH",
                        help="File that gets everything Houdini and the renderer "
                             "print. Default: simmer.log in the temp folder.")
    parser.add_argument("--no-tui", action="store_true",
                        help="No full-screen view: one plain status line per change "
                             "of progress (frame, percent, elapsed, ETA). husk's own "
                             "lines stay in its Output Log.")
    parser.add_argument("--interleave", type=int, default=0, metavar="N",
                        help="Render N frames of each render ROP in turn, so all "
                             "layers grow together (1 = one frame of each). "
                             "Default 0: each ROP end to end, one after the other.")
    parser.add_argument("--resume-parm", default=None, metavar="PARM",
                        help="Sim restart frame parameter, e.g. a solver's "
                             "resume_frame. On a resume of a --rop cache, "
                             "simmer sets it to the last complete file on disk "
                             "(the last one may be cut off) and cooks from the "
                             "frame after it. 0 when it starts from scratch.")
    parser.add_argument("--resume-dop", default=None, metavar="DOPNET",
                        help="DOP network that writes checkpoints (e.g. a SOP "
                             "FLIP Solver's dopnet1). On a resume, the sim "
                             "loads the newest checkpoint before the first "
                             "missing frame and steps on from it, so the new "
                             "frames continue the exact state on disk (no pop). "
                             "No checkpoint: it cooks from its start frame.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Resolve and print the targets, cook nothing.")
    parser.add_argument("--allow-existing", action="store_true",
                        help="Cook even when a target already has files on disk. "
                             "Without it, simmer refuses, so a finished cache is "
                             "never replaced by accident.")
    parser.add_argument("--wedge", default=None, metavar="PARM=V1,V2",
                        help="Cook every --rop once per value of PARM, one "
                             "board row each, in one Houdini session (the "
                             "scene loads once). e.g. "
                             "\"/obj/tiles/CONTROLS/tile=4,6,8\". A row whose "
                             "files are all on disk is skipped.")
    parser.add_argument("--follow", default=None, metavar="COMMAND",
                        help="Command to run beside the cook at low priority, "
                             "e.g. a live playblast that reads finished frames. "
                             "Stopped when the cook ends.")
    args = parser.parse_args(argv)
    if args.frames is not None:
        if len(args.frames) > 2:
            parser.error("--frames takes one frame or START END")
        args.frames = [args.frames[0], args.frames[-1]]
    if not args.top and not args.rop and not args.render:
        parser.error("give --top, --rop or --render")
    return args
