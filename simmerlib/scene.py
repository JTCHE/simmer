"""The .hip file: which one to load, which Houdini saved it, and the overrides written into it."""

import os

import hou


def force_set(parm, value):
    """Write a parameter, even one that carries an expression or keys.

    A plain parm.set() on an expression is accepted and changes nothing, which
    is how a test run silently cooks the production version instead.
    """
    had_expression = False
    try:
        parm.expression()
        had_expression = True
    except hou.OperationFailed:
        pass
    if had_expression:
        parm.deleteAllKeyframes()
    parm.set(value)
    return had_expression


def coerce(value):
    for cast in (int, float):
        try:
            return cast(value)
        except ValueError:
            pass
    return value


OVERRIDE_PREFIX = ".simmer_"


def save_override_copy(hip):
    """Save the scene, overrides included, as a copy next to `hip`.

    Same folder, so $HIP and paths relative to it do not move. The name starts
    with OVERRIDE_PREFIX, which newest_hip skips, and the copy is overwritten
    by the next run. The original .hip is never written.
    """
    folder, name = os.path.split(os.path.abspath(hip))
    copy = os.path.join(folder, OVERRIDE_PREFIX + name)
    hou.hipFile.save(copy, save_to_recent_files=False)
    return copy


def newest_hip(path):
    """Accept a .hip file, or a directory whose newest .hip is wanted."""
    if not os.path.isdir(path):
        return path
    hips = [os.path.join(path, f) for f in os.listdir(path)
            if f.lower().endswith((".hip", ".hipnc", ".hiplc"))
            and not f.startswith(OVERRIDE_PREFIX)]
    if not hips:
        raise SystemExit("No .hip file in %s" % path)
    return max(hips, key=os.path.getmtime)


def hip_houdini_version(path):
    """The Houdini version that saved a .hip, e.g. "21.0.829", or None.

    It sits in the first few kilobytes of the file as _HIP_SAVEVERSION.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(64 * 1024).decode("latin-1")
    except OSError:
        return None
    marker = "_HIP_SAVEVERSION = '"
    at = head.find(marker)
    if at < 0:
        return None
    return head[at + len(marker):head.find("'", at + len(marker))]


def warn_if_wrong_houdini(hip):
    """Say so when this Houdini is not the one that saved the scene.

    A newer Houdini opens an older scene with its own node versions and without
    the plug-ins (Axiom) built for the older one. The launcher picks the
    matching install; this catches a direct hython call that did not.
    """
    wanted = hip_houdini_version(hip)
    running = hou.applicationVersionString()
    if wanted and wanted != running:
        print("  WARNING: scene saved by Houdini %s, running %s" % (wanted, running))


def apply_variables(assignments):
    """--env NAME=VALUE: a Houdini variable such as $JOB, set after the scene load replaced it."""
    for assignment in assignments:
        name, _, value = assignment.partition("=")
        if not name or not _:
            raise SystemExit("--env needs NAME=VALUE, got: %s" % assignment)
        hou.hscript('setenv %s = "%s"' % (name, value))
        print("  $%s = %s" % (name, value))
    hou.hscript("varchange")


def apply_overrides(overrides):
    for override in overrides:
        if "=" not in override:
            raise SystemExit("--set needs PARM=VALUE, got: %s" % override)
        path, _, value = override.partition("=")
        parm = hou.parm(path)
        if parm is None:
            raise SystemExit("Parameter not found: %s" % path)
        replaced = force_set(parm, coerce(value))
        print("  set %s = %s%s"
              % (path, value, "  (replaced an expression)" if replaced else ""))


def apply_frame_range(nodes, start, end):
    for node in nodes:
        if node.parm("trange") is not None:
            node.parm("trange").set(1)  # Render Frame Range
        force_set(node.parm("f1"), start)
        force_set(node.parm("f2"), end)
        print("  range %s = %d-%d" % (node.path(), start, end))
