"""Restart a DOP sim from its own checkpoint (.sim) files.

A sim that cooks again from its start frame does not land on the same state:
the frames after the restart jump away from the frames already on disk (a pop).
A checkpoint holds the exact state that wrote its frame, so the cook loads the
newest one before the first missing frame and steps on from there.

The DOP network writes checkpoints as <base>.<$SF>.sim ($SF counts from its
start frame). A resumed cook starts at another frame, so it writes
<base>_from<start>.<$SF>.sim: names never collide, and each name gives its frame.
"""

import os
import re

import hou


def unlock(node):
    """Make the DOP network editable when it sits inside a locked asset (the SOP FLIP Solver)."""
    while node.isInsideLockedHDA():
        ancestor = node.parent()
        while not ancestor.isLockedHDA():
            ancestor = ancestor.parent()
        ancestor.allowEditingOfContents()


def checkpoint_frames(base, suffix, original_start):
    """{frame: path} of every checkpoint of this sim, resumed ones included."""
    folder = os.path.dirname(base)
    if not os.path.isdir(folder):
        return {}
    pattern = re.compile(re.escape(os.path.basename(base)) + r"(?:_from(\d+))?\.(\d+)" + re.escape(suffix) + "$")
    found = {}
    for name in os.listdir(folder):
        match = pattern.match(name)
        if not match:
            continue
        start = int(match.group(1)) if match.group(1) else original_start
        found[start + int(match.group(2)) - 1] = os.path.join(folder, name)
    return found


def complete(found):
    """Drop checkpoints cut off by a stop: empty, or far smaller than the others."""
    sizes = sorted(os.path.getsize(path) for path in found.values())
    if not sizes:
        return {}
    typical = sizes[len(sizes) // 2]
    return {frame: path for frame, path in found.items()
            if os.path.getsize(path) > 0.5 * typical}


def pick_checkpoint(found, first_frame, first_missing):
    """Newest checkpoint before the first missing frame, or None."""
    usable = [frame for frame in found if first_frame <= frame < first_missing]
    return max(usable) if usable else None


class DopResume(object):
    """Points one DOP network at a checkpoint, or back at a cook from its start frame."""

    def __init__(self, path):
        self.dopnet = hou.node(path)
        if self.dopnet is None or self.dopnet.parm("explicitcachename") is None:
            raise SystemExit("--resume-dop needs a DOP network with checkpoints: %s" % path)
        unlock(self.dopnet)
        self.name = self.dopnet.parm("explicitcachename")
        self.initial = self.dopnet.parm("initialstate")
        self.start = self.dopnet.parm("startframe")
        self.saved = {parm: (parm.unexpandedString() if parm.parmTemplate().type() == hou.parmTemplateType.String else None,
                             self.expression(parm), parm.eval())
                      for parm in (self.name, self.initial, self.start)}

    @staticmethod
    def expression(parm):
        try:
            return parm.expression(), parm.expressionLanguage()
        except hou.OperationFailed:
            return None

    def restore(self):
        for parm, (text, expression, value) in self.saved.items():
            parm.deleteAllKeyframes()
            if expression:
                parm.setExpression(*expression)
            elif text is not None:
                parm.set(text)
            else:
                parm.set(value)

    def prepare(self, first_frame, first_missing):
        """Cook from the original start, or load a checkpoint. Returns the first frame to cook."""
        self.restore()
        expanded = self.name.eval()
        if "$SF" not in expanded:
            raise SystemExit("--resume-dop: checkpoint name has no $SF: %s" % expanded)
        prefix, suffix = expanded.split("$SF", 1)
        base = prefix.rstrip(".")
        original_start = int(round(self.start.eval()))
        found = complete(checkpoint_frames(base, suffix, original_start))
        frame = pick_checkpoint(found, first_frame, first_missing)
        if frame is None:
            print("  no checkpoint before frame %d: sim from frame %d" % (first_missing, first_frame))
            return first_frame
        self.initial.set(found[frame].replace("\\", "/"))
        self.start.deleteAllKeyframes()
        self.start.set(frame)
        self.name.deleteAllKeyframes()
        self.name.set("%s_from%d.$SF%s" % (base, frame, suffix))
        print("  resume from checkpoint %s (frame %d), cooking from frame %d"
              % (os.path.basename(found[frame]), frame, frame + 1))
        return frame + 1
