"""Time left per target, predicted from the frame times measured so far.

A running target follows the frame curve of the most similar target that is
ahead of it (tiles of one shot share wave and checkpoint timing), scaled by
the median ratio of their recent frames, so a few stalled frames (paging,
a playblast beside the sim) do not move the estimate. Without such a target
it extrapolates its own newest times with a robust line: the median slope of
all frame pairs (Theil-Sen) and the mean level, over the last TREND_WINDOW
frames only, so a ramp-up that has levelled off (whitewater filling up to its
lifespan) is not extended forever. A target with no frames yet
borrows the median of the others, frame by frame, and pays the start cost
measured on them (scene load, checkpoint load).

Before its own trend, a target follows earlier runs of the same node (the
frame lines of other logs in its log folder): the run whose recent frames fit
its own best, scaled to its speed. A straight trend cannot see a sim that peaks
and then gets cheaper (foam dying after the wave); an earlier run of the same
shot can. Spike frames (checkpoint writes) are split into work, which scales,
and a fixed overhead, which this run measures itself.
"""

import math
import statistics

# Fewer frames than this give no trend (a spike in 5 frames tripled the estimate): hold the mean.
TREND_FRAMES = 6
# The trend reads only the newest frames: a sim that ramps up and then levels off keeps its early slope out of the ETA.
TREND_WINDOW = 12
# The speed ratio to another target: the median over this many newest shared frames, and the fewest that count.
RATIO_FRAMES = 5
RATIO_MIN_FRAMES = 3
# A frame over this many times its neighbours' median is a spike (a checkpoint write): the extra time is overhead, not work.
SPIKE_FACTOR = 1.5


def robust_line(points):
    """(slope, intercept): median pairwise slope (never negative), intercept from the mean level."""
    slopes = [(seconds_b - seconds_a) / (frame_b - frame_a)
              for index, (frame_a, seconds_a) in enumerate(points)
              for frame_b, seconds_b in points[index + 1:] if frame_b != frame_a]
    # ponytail: a falling cost (a plateau) is held flat; fit a curve if sims shrink a lot.
    slope = max(0.0, statistics.median(slopes)) if len(points) >= TREND_FRAMES and slopes else 0.0
    return slope, sum(seconds - slope * frame for frame, seconds in points) / len(points)


def frame_cost_model(frame_times):
    """Seconds per frame: the measured time, else the robust trend of all measured frames. None without data."""
    if not frame_times:
        return None
    slope, intercept = robust_line(sorted(frame_times.items())[-TREND_WINDOW:])

    def cost(frame):
        if frame in frame_times:
            return frame_times[frame]
        return max(0.0, slope * frame + intercept)
    return cost


def speed_ratio(frame_times, reference_times):
    """Median of own / reference seconds over the newest shared frames. None with too few."""
    shared_frames = sorted(frame for frame in frame_times if reference_times.get(frame))[-RATIO_FRAMES:]
    if len(shared_frames) < RATIO_MIN_FRAMES:
        return None
    return statistics.median(frame_times[frame] / reference_times[frame] for frame in shared_frames) or None


def scaled_cost_model(target, targets):
    """The cost curve of the most similar target that is further ahead, scaled to this target's speed. None without one."""
    best = None
    for reference in targets:
        ahead = reference.frame_times and max(reference.frame_times) > max(target.frame_times, default=float("inf"))
        ratio = speed_ratio(target.frame_times, reference.frame_times) if ahead else None
        if ratio is None:
            continue
        if best is None or abs(math.log(ratio)) < abs(math.log(best[0])):
            best = (ratio, frame_cost_model(reference.frame_times))
    if best is None:
        return None
    ratio, reference_cost = best

    def cost(frame):
        if frame in target.frame_times:
            return target.frame_times[frame]
        return ratio * reference_cost(frame)
    return cost


def split_spikes(frame_times):
    """({frame: work seconds}, {frame: overhead seconds}). A spike's work is the median of the 2 frames on each side."""
    work = {}
    overhead = {}
    for frame, seconds in frame_times.items():
        near = [frame_times[other] for other in (frame - 2, frame - 1, frame + 1, frame + 2) if other in frame_times]
        level = statistics.median(near) if near else seconds
        if seconds > SPIKE_FACTOR * level:
            work[frame] = level
            overhead[frame] = seconds - level
        else:
            work[frame] = seconds
    return work, overhead


def history_cost_model(target, histories):
    """Cost of a missing frame from earlier runs of the same node ({frame: seconds} each), None for a frame none of them has.

    Runs are tried by how well their work matches this run's over the newest shared frames (spread of the
    log ratio); the first run that has the frame gives its work times this run's speed ratio, plus this run's
    own spike overhead where that run spiked. None without a run that shares enough frames.
    """
    own_work, own_overhead = split_spikes(target.frame_times)
    newest_overheads = [own_overhead[frame] for frame in sorted(own_overhead)][-RATIO_FRAMES:]
    overhead = statistics.median(newest_overheads) if newest_overheads else 0.0
    fits = []
    for times in histories:
        work, spikes = split_spikes(times)
        shared = sorted(frame for frame in own_work if work.get(frame) and own_work[frame] > 0)[-TREND_WINDOW:]
        if len(shared) < RATIO_MIN_FRAMES:
            continue
        logs = [math.log(own_work[frame] / work[frame]) for frame in shared]
        centre = statistics.median(logs)
        spread = statistics.median(abs(value - centre) for value in logs)
        ratio = math.exp(statistics.median(logs[-RATIO_FRAMES:]))
        fits.append((spread, ratio, work, spikes))
    if not fits:
        return None
    fits.sort(key=lambda fit: fit[0])

    def cost(frame):
        if frame in target.frame_times:
            return target.frame_times[frame]
        for _spread, ratio, work, spikes in fits:
            if frame in work:
                return ratio * work[frame] + (overhead if frame in spikes else 0.0)
        return None
    return cost


def target_cost_model(target, targets):
    """A sibling of this session that is ahead, else earlier runs of the node, else the target's own trend."""
    sibling = scaled_cost_model(target, targets)
    if sibling:
        return sibling
    trend = frame_cost_model(target.frame_times)
    history = history_cost_model(target, getattr(target, "histories", ()))
    if history is None or trend is None:
        return trend

    def cost(frame):
        value = history(frame)
        return trend(frame) if value is None else value
    return cost


def shared_cost_model(models):
    if not models:
        return None
    return lambda frame: statistics.median(model(frame) for model in models)


def startup_seconds(targets, models):
    """Mean time a target waits before its first frame, minus that frame's own cost."""
    samples = []
    for target in targets:
        if target.first_wait is None:
            continue
        model = models[target]
        first_cost = model(target.first_frame) if model else 0.0
        samples.append(max(0.0, target.first_wait - first_cost))
    return sum(samples) / len(samples) if samples else 0.0


def finish_times(targets, now, last_progress_at, parallel=1):
    """Seconds from now until each target is done, cooked in board order, `parallel` at a time.

    None for a target (and every target after it) when nothing is measured yet.
    The first unfinished target is the one in progress: the time since the last
    frame landed counts against its next frame.
    """
    models = dict((target, target_cost_model(target, targets)) for target in targets)
    shared = shared_cost_model([model for model in models.values() if model])
    startup = startup_seconds(targets, models)
    waited = now - last_progress_at
    clock = 0.0
    result = {}
    for target in targets:
        missing = [frame for frame in target.frames if frame not in target.seen]
        if not missing:
            result[target] = 0.0
            continue
        cost = models[target] or shared
        if cost is None or clock is None:
            clock = None
            result[target] = None
            continue
        start = startup if target._last_event is None else 0.0
        seconds = start + sum(cost(frame) for frame in missing)
        if waited is not None:
            seconds -= min(waited, start + cost(missing[0]))
            waited = None
        clock += seconds / parallel
        result[target] = clock
    return result
