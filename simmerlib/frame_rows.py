"""The rows under a render ROP's row on the board: one per frame, the frame husk renders now with its percent."""

from .display import CYAN, DIM, DONE_MARK, GREEN, RESET, fmt_duration, frame_label, make_bar

# Finished and waiting frames shown around the frame rendering now; the rest is one summary row each.
DONE_SHOWN = 3
WAITING_SHOWN = 3
BAR_WIDTH = 20


def frame_rows(target, now, spinner, indent):
    """'✓ 1003  41m12s', '⠋ 1005  ━━━━  12.5%  4m10s  left 28m', '  1007  to do', and '… 40 more done' rows."""
    frames = list(target.frames)
    if len(frames) < 2 and target.remaining == 0:
        return []
    label_width = max(len(frame_label(frame)) for frame in frames)
    current = target.rendering_frame if target.remaining else None
    done = [frame for frame in frames if frame in target.seen]
    waiting = [frame for frame in frames if frame not in target.seen and frame != current]
    pad = " " * indent
    rows = []
    if len(done) > DONE_SHOWN:
        rows.append("%s  %s… %d more done%s" % (pad, DIM, len(done) - DONE_SHOWN, RESET))
    for frame in done[-DONE_SHOWN:]:
        seconds = target.frame_times.get(frame)
        rows.append("%s%s%s%s %-*s  %s" % (pad, GREEN, DONE_MARK, RESET, label_width, frame_label(frame),
                                          fmt_duration(seconds)))
    if current is not None:
        rows.append(current_row(target, current, now, spinner, pad, label_width))
    for frame in waiting[:WAITING_SHOWN]:
        rows.append("%s  %s%-*s  to do%s" % (pad, DIM, label_width, frame_label(frame), RESET))
    if len(waiting) > WAITING_SHOWN:
        rows.append("%s  %s… %d more to do%s" % (pad, DIM, len(waiting) - WAITING_SHOWN, RESET))
    return rows


def current_row(target, frame, now, spinner, pad, label_width):
    """'⠋ 1005  ━━━━━━  12.5%  4m10s  left 28m': husk's percent of the frame, its running time, and the time left at its rate."""
    elapsed = fmt_duration(now - target.frame_started_at) if target.frame_started_at else "--"
    head = "%s%s%s%s %-*s" % (pad, CYAN, spinner, RESET, label_width, frame_label(frame))
    if target.loading:
        return "%s  loading scene  %s" % (head, elapsed)
    left = ""
    if target.frame_seconds_left is not None:
        left = "  left %s" % fmt_duration(target.frame_seconds_left)
    return "%s  %s  %5.1f%%  %s%s" % (head, make_bar(target.frame_percent / 100.0, BAR_WIDTH),
                                      target.frame_percent, elapsed, left)
