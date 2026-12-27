"""Digits, shift plan and worker poses of the clock crew.

Port of ``Segments.hpp`` and ``Crew.hpp`` from SegmentCrew, Copyright (c) 2026
SegmentCrew contributors, MIT license (see ``LICENSE`` in this directory). The
arithmetic follows the original, integer truncation included, so a plan and its
poses can be compared with it (one difference: ``SURPLUS_PICKUP``). Added here: a :class:`Stage`, so the same crew works
on a row of two digits, on a lower floor and past the sides of the scene.

Times are milliseconds relative to second 50 of the outgoing minute.
"""

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

A, B, C, D, E, F, G = range(7)
MASKS = (0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F)
BLANK = 0
# Outline of each bar inside its digit.
BARS = (
    ((10, 1), (42, 1), (48, 6), (42, 10), (10, 10), (4, 6)),
    ((46, 10), (51, 16), (51, 41), (46, 47), (42, 41), (42, 16)),
    ((46, 53), (51, 59), (51, 84), (46, 90), (42, 84), (42, 59)),
    ((10, 90), (42, 90), (48, 94), (42, 99), (10, 99), (4, 94)),
    ((6, 53), (10, 59), (10, 84), (6, 90), (1, 84), (1, 59)),
    ((6, 10), (10, 16), (10, 41), (6, 47), (1, 41), (1, 16)),
    ((10, 45), (42, 45), (48, 50), (42, 54), (10, 54), (4, 50)),
)
CARRIED = ((-16, -5), (16, -5), (21, 0), (16, 4), (-16, 4), (-21, 0))
CENTERS = ((26, 71), (46, 94), (46, 136), (26, 159), (6, 136), (6, 94), (26, 115))
DIGIT_TOP, DIGIT_BOTTOM = 65, 165

BOUNDARY = 10000
LEAD = 3000
EXCHANGE = 7000
SURPLUS_PICKUP = 9300             # BOUNDARY in the original, where these bars still stand on second zero
FIRST_EXIT = 12000
EXIT_GAP = 600
MS_PER_PIXEL = 8
OUTSIDE = 35                      # where a worker waits, past the side of the stage
VERTICAL, DIAGONAL = 1.57079633, -0.54


@dataclass(frozen=True)
class Stage:
    """Where the digits stand and the crew walks, in scene units."""
    origins: tuple = (22, 82, 186, 246)
    width: int = 320
    floor: int = 224
    lane_step: int = 6


FULL = Stage()


def face(hour, minute, twelve=False):
    """Masks of the four digits; the 12-hour clock leaves the empty tens digit blank."""
    if twelve:
        hour = hour % 12 or 12
    tens = BLANK if twelve and hour < 10 else MASKS[hour // 10]
    return tens, MASKS[hour % 10], MASKS[minute // 10], MASKS[minute % 10]


def _quotient(a, b):
    """Integer division that truncates toward zero, as in C."""
    return a // b if a >= 0 else -(-a // b)


def _ramp(t, start, end):
    if t <= start:
        return 0.0
    if t >= end:
        return 1.0
    f = (t - start) / (end - start)
    return f * f * (3 - 2 * f)


def _mix(a, b, f):
    return a + int((b - a) * f + (0.5 if b >= a else -0.5))


class Job:
    """One worker and the bar it removes or installs."""

    __slots__ = ("stage", "slot", "mate", "edge", "delay", "lane", "install", "base", "arrival", "pass_y",
                 "leave", "exit_x", "digit", "bar", "x", "y")

    def __init__(self, stage, slot, edge, lane, install):
        self.stage, self.slot, self.edge, self.lane, self.install = stage, slot, edge, lane, install
        self.digit, self.bar = divmod(slot, 7)
        dx, self.y = CENTERS[self.bar]
        self.x = stage.origins[self.digit] + dx
        self.mate = -1
        self.delay = self.base = self.arrival = self.pass_y = self.leave = self.exit_x = 0

    @property
    def upright(self):
        return self.bar not in (A, D, G)

    @property
    def clear_at(self):
        return self.leave + abs(self.exit_x - self.base) * MS_PER_PIXEL

    @property
    def pickup(self):
        if self.mate < 0:
            return SURPLUS_PICKUP
        return 5400 if self.pass_y else 4000

    @property
    def latest_arrival(self):
        if self.pass_y:
            return 4300 if self.install else 3300
        if self.mate >= 0:
            return 3800 if self.install else 1800
        return 7500 if self.install else 6900

    def walk_x(self, t):
        """Position on the way in; earlier than its entrance, still outside the stage."""
        if t <= self.delay:
            return self.edge + (-1 if self.edge < 0 else 1) * ((self.delay - t) // MS_PER_PIXEL)
        if t >= self.arrival:
            return self.base
        return self.edge + _quotient((self.base - self.edge) * (t - self.delay), self.arrival - self.delay)

    def departure_x(self, t):
        if t <= self.leave:
            return self.base
        return self.base + (-1 if self.exit_x < 0 else 1) * ((t - self.leave) // MS_PER_PIXEL)


class _Random:
    """The original's generator: the same seed gives the same shift."""

    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFF

    def next(self):
        self.state = (1664525 * self.state + 1013904223) & 0xFFFFFFFF
        return self.state


class Plan:
    """The shift that turns ``before`` into ``after``: one job per bar that changes."""

    def __init__(self, before, after, seed, stage=FULL):
        self.before, self.after, self.stage = tuple(before), tuple(after), stage
        self.jobs = []
        self.pairs = self.additions = self.passes = 0
        random = _Random(seed)
        for digit, (old, new) in enumerate(zip(before, after, strict=True)):
            for bar in range(7):
                if not (old ^ new) & (1 << bar):
                    continue
                install = bool(new & (1 << bar))
                self.additions += install
                edge = stage.width + OUTSIDE if random.next() >> 31 else -OUTSIDE
                self.jobs.append(Job(stage, 7 * digit + bar, edge, len(self.jobs) % 3, install))
        self._pair()
        self._place_ladders()
        self._entrances(random)
        self._departures()

    def _pair(self):
        """Reuse each removed bar in the nearest socket that needs one."""
        candidates = sorted(((a.x - b.x) ** 2 + (a.y - b.y) ** 2, i, k)
                            for i, a in enumerate(self.jobs) if not a.install
                            for k, b in enumerate(self.jobs) if b.install)
        for _cost, i, k in candidates:
            a, b = self.jobs[i], self.jobs[k]
            if a.mate < 0 and b.mate < 0:
                a.mate, b.mate, b.lane = k, i, a.lane
                self.pairs += 1

    def _place_ladders(self):
        jobs, width = self.jobs, self.stage.width
        for a in jobs:
            if a.install or a.mate < 0:
                continue
            b = jobs[a.mate]
            if abs(a.x - b.x) > 48 or abs(a.y - b.y) > 48:
                continue
            # The two ladders stand 24 units apart, within reach of both sockets.
            middle = (a.x + b.x) // 2
            side = 1 if a.x <= b.x else -1
            left, right = middle - 12 * side, middle + 12 * side
            if middle < 22 or middle > width - 23:
                continue
            if any(j.pass_y and (abs(j.base - left) < 18 or abs(j.base - right) < 18) for j in jobs):
                continue
            a.base, b.base = left, right
            a.pass_y = b.pass_y = (a.y + b.y) // 2
            self.passes += 1
        for i, job in enumerate(jobs):
            if job.pass_y:
                continue
            best = -1
            for shift in range(-16, 17, 2):
                x = job.x + shift
                if x < 10 or x > width - 11:
                    continue
                gap = min([22] + [abs(o.base - x) for k, o in enumerate(jobs) if k < i or o.pass_y])
                score = gap * 20 - abs(abs(shift) - 12)
                if score > best:
                    best, job.base = score, x

    def _entrances(self, random):
        """Choose a side and a moment for each worker, the earliest pickup first, with few
        crossings on the way. The walks are compared every 100 ms."""
        jobs = self.jobs
        self.first = first = -LEAD if len(jobs) > 5 else 0
        order = sorted(range(len(jobs)), key=lambda i: jobs[i].latest_arrival)
        slots = (8000 - first) // 100 + 64
        clock = first + 100 * np.arange(slots)
        paths = np.zeros((len(jobs), slots), dtype=np.int32)          # of the workers already placed
        present = np.zeros((len(jobs), slots), dtype=bool)
        for n, index in enumerate(order):
            job, placed = jobs[index], [jobs[k] for k in order[:n]]
            latest, best = job.latest_arrival, None
            for edge in (-OUTSIDE, self.stage.width + OUTSIDE):
                walk = min(400 + 8 * abs(edge - job.base), latest - first)
                starts = np.arange(first, latest - walk + 1, 200)
                noise = np.array([random.next() >> 24 for _ in starts])
                ideal = min(first + n * 650, latest - walk)
                cost = noise + (0 if edge == job.edge else 90) + np.abs(starts - ideal) // 4
                for other in placed:
                    gap = np.abs(other.delay - starts)
                    close = np.where(gap < 400, 500, 0)
                    cost += np.where(gap < 600, 10000, close) if other.edge == edge else close
                if placed:
                    steps = np.arange(0, walk + 400, 100)
                    span = (job.base - edge) * np.minimum(steps, walk)
                    walked = edge + np.sign(span) * (np.abs(span) // walk)
                    windows = np.lib.stride_tricks.sliding_window_view(paths[:n], len(steps), axis=1)
                    inside = np.lib.stride_tricks.sliding_window_view(present[:n], len(steps), axis=1)
                    columns = (starts - first) // 100
                    distance = np.abs(windows[:, columns] - walked)
                    crowding = np.where(inside[:, columns] & (distance < 20), (20 - distance) * 15, 0)
                    cost += crowding.sum(axis=(0, 2))
                pick = int(np.argmin(cost))
                if best is None or cost[pick] < best[0]:
                    best = (cost[pick], edge, int(starts[pick]), walk)
            _cost, job.edge, job.delay, walk = best
            job.arrival = job.delay + walk
            span = (job.base - job.edge) * np.clip(clock - job.delay, 0, walk)
            paths[n] = job.edge + np.sign(span) * (np.abs(span) // walk)
            present[n] = (clock >= job.delay) & (clock <= job.arrival + 500)

    def _departures(self):
        """Two queues outward, the worker closest to each side first."""
        jobs, half = self.jobs, self.stage.width // 2
        self.finish = FIRST_EXIT
        for job in jobs:
            job.exit_x = -OUTSIDE if job.base < half else self.stage.width + OUTSIDE
        both = len({job.exit_x for job in jobs}) == 2
        for i, job in enumerate(jobs):
            mine = (abs(job.base - job.exit_x), i)
            ahead = sum((abs(o.base - o.exit_x), k) < mine for k, o in enumerate(jobs) if o.exit_x == job.exit_x)
            job.leave = FIRST_EXIT + (EXIT_GAP // 2 if both and job.exit_x > 0 else 0) + ahead * EXIT_GAP
            self.finish = max(self.finish, job.clear_at)

    def stationary(self, t):
        """Bars standing on the clock at ``t``; the others are in somebody's hands or outside."""
        masks = list(self.before)
        for job in self.jobs:
            if job.install and t >= BOUNDARY:
                masks[job.digit] |= 1 << job.bar
            elif not job.install and t >= job.pickup:
                masks[job.digit] &= ~(1 << job.bar)
        return tuple(masks)

    def incomplete(self, t):
        """The outgoing digits no longer read as the current time."""
        return t < BOUNDARY and self.stationary(t) != self.before


@dataclass(frozen=True)
class Pose:
    x: int
    feet: int
    ladder: int
    ground: int
    direction: int
    step: int
    carrying: bool
    load: tuple
    angle: float
    reach: int


def pose(plan, index, t):
    """Where worker ``index``, its ladder and its bar are at ``t``."""
    job, stage = plan.jobs[index], plan.stage
    base, ground = job.base, stage.floor - job.lane * stage.lane_step
    paired, high = job.mate >= 0, job.pass_y != 0
    side = 1 if job.edge < 0 else -1
    climb = 8000 if paired and not high and job.install else job.arrival + 400
    descent = (7700 if high else 4600) if paired and not job.install else 10500
    height = _ramp(t, climb, climb + 1500) - _ramp(t, descent, descent + 1400)
    x = job.walk_x(t)
    work_y = job.y
    if high:
        work_y = _mix(job.y, job.pass_y, 1 - _ramp(t, 7450, 9000) if job.install else _ramp(t, 5900, 6600))
    feet = _mix(ground, work_y + 18, height)
    direction = side if t < climb else (1 if job.x > base else -1)
    grip, reach, hand = side * 6, 0, 0.0
    if paired:
        other = plan.jobs[job.mate].base
        toward = (other > base) - (other < base) or (-1 if job.install else 1)
        if high:
            hand = _ramp(t, 6150, 6800) - _ramp(t, 7200, 7900)
            if hand > 0:
                direction = toward
            reach = _mix(0, 5 * toward, hand)
            grip = _mix(6 * toward, 12 * toward, hand)
        else:
            travel = (_ramp(t, 3900, 7000) if job.install else _ramp(t, 6000, 7000)) - _ramp(t, 7000, 8000)
            if travel > 0:
                x = _mix(base, (base + other) // 2 - 10 * toward, travel)
                direction = toward if t < 7000 else -toward
            grip = _mix(6 * toward, 10 * toward, travel)
    if t >= job.leave:
        direction = -1 if job.exit_x < 0 else 1
        x = job.departure_x(t)
    pickup = job.pickup
    if job.install:
        carrying = (not paired or t >= EXCHANGE) and t < BOUNDARY
        lock = _ramp(t, 9300, BOUNDARY)
    else:
        carrying = t >= pickup and (not paired or t < EXCHANGE)
        lock = 1 - _ramp(t, pickup, pickup + 600)
    load = _mix(x + grip, job.x, lock), _mix(feet - 18, job.y, lock)
    angle = DIAGONAL * (1 - hand) * (1 - lock) + lock * (-VERTICAL if job.upright else 0)
    tip = (min(job.pass_y, job.y) if high else job.y) - 13
    ladder = _mix(ground, tip, _ramp(t, climb - 400, climb) - _ramp(t, descent + 1400, descent + 1900))
    moving = (t < job.arrival or 0 < height < 1 or t > job.leave
              or (paired and not high and (3900 if job.install else 6000) < t < 8000)
              or (high and (7450 < t < 9000 if job.install else 5900 < t < 6600)))
    step = (1 if _quotient(t - job.delay, 165) % 2 else -1) if moving else 0
    return Pose(x, feet, ladder, ground, direction, step, carrying, load, angle, reach)


@lru_cache(maxsize=256)
def rotated(angle):
    """Outline of a carried bar at ``angle`` (radians), around its center."""
    c, s = math.cos(angle), math.sin(angle)
    return tuple((c * x - s * y, s * x + c * y) for x, y in CARRIED)
