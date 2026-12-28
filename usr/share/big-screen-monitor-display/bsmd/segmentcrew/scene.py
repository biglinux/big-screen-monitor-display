"""Placing and drawing the clock and its crew at any size.

The look (bars, ladders, workers, floor and colors) follows ``crew.cpp`` from
SegmentCrew, Copyright (c) 2026 SegmentCrew contributors, MIT license (see
``LICENSE`` in this directory). The original paints a 320x240 panel; here every
shape is drawn at the size of the panel, not stretched from that picture.
"""

from dataclasses import dataclass, replace

from PIL import Image, ImageDraw

from ..bigmedia import paint as P
from . import plan as crew

DARK = (16, 28, 33)
GREEN = (58, 255, 115)
BAR = (255, 255, 255)
INK = (8, 8, 16)
STEEL = (115, 130, 132)
BLUE = (41, 109, 140)
YELLOW = (255, 227, 41)
ORANGE = (255, 117, 0)
WHITE = (230, 231, 230)
SKIN = (255, 194, 123)
LAMP = (255, 255, 165)
HATCH = (99, 93, 41)
QUIET = (132, 158, 164)

HEAD = 58                         # top of a worker on the highest ladder
FLOOR_LOW, FLOOR_HIGH = 200, 224  # a lower floor would hide the digits behind the walkers
UNDER_FLOOR = 8
STACK_GAIN = 1.5                  # two rows only where they make the clock this much larger
ROUND_EDGE = 0.96                 # of the radius: digits stay inside it


@dataclass(frozen=True)
class Row:
    """A group of digits with its own floor, and where it lands on the panel."""
    stage: crew.Stage
    first: int                    # index of its first digit in the face
    x: float                      # panel position of the scene's origin
    y: float
    scale: float

    def digits(self, face):
        return face[self.first:self.first + len(self.stage.origins)]

    def beyond(self, width):
        """Scene units between the stage's sides and the farther edge of the panel."""
        return max(self.x, width - self.x - self.stage.width * self.scale) / self.scale


def _floor(units):
    """Floor for the height available: as low as it can be, so walkers pass below the digits."""
    floor = int(max(FLOOR_LOW, min(FLOOR_HIGH, HEAD + units - UNDER_FLOOR)))
    return replace(crew.FULL, floor=floor, lane_step=2 + (floor - FLOOR_LOW) // 6)


def _crisp(scale):
    """Whole scale when it costs little size: every pixel of the drawing equal."""
    whole = int(scale)
    return float(whole) if whole and whole / scale >= 0.9 else scale


def arrange(width, height, area, round_panel=False):
    """Rows of digits, the largest that fit in ``area`` with room for the crew to work."""
    x0, y0, x1, y1 = area
    w, h = x1 - x0, y1 - y0
    lowest = FLOOR_LOW + UNDER_FLOOR - HEAD
    one = min(w / 320, h / lowest)
    if round_panel:
        one = _in_circle(width, height, y0, h, h / lowest)
    pair = crew.Stage(origins=(22, 82), width=156)
    two = min(w / pair.width, h / (2 * lowest))
    if two >= one * STACK_GAIN:
        rows, scale, columns = 2, two, pair
    else:
        rows, scale, columns = 1, _crisp(one), crew.FULL
    stage = replace(_floor(h / rows / scale), origins=columns.origins, width=columns.width)
    tall = (stage.floor + UNDER_FLOOR - HEAD) * scale
    x = x0 + (w - stage.width * scale) / 2
    top = y0 + (h - tall * rows) / 2
    return [Row(stage, 2 * i, x, top + tall * i - HEAD * scale, scale) for i in range(rows)]


def _in_circle(width, height, top, h, limit):
    """Largest scale whose digits stay inside the disc."""
    radius = min(width, height) / 2 * ROUND_EDGE
    scale = limit
    while scale > 0.2:
        used = min(h, (FLOOR_HIGH + UNDER_FLOOR - HEAD) * scale)
        start = top + (h - used) / 2 - HEAD * scale
        reach = max(abs(start + y * scale - height / 2) for y in (crew.DIGIT_TOP, crew.DIGIT_BOTTOM))
        if (138 * scale) ** 2 + reach ** 2 <= radius ** 2:
            break
        scale -= 0.02
    return scale


class Painter:
    """Draws scene coordinates of one row on an image."""

    def __init__(self, image, row, shift=(0, 0)):
        self.image, self.row, self.scale = image, row, row.scale
        self.draw = ImageDraw.Draw(image)
        self.ox, self.oy = row.x + shift[0], row.y + shift[1]

    def box(self, x, y, w, h, color):
        s, ox, oy = self.scale, self.ox, self.oy
        left, top = round(ox + x * s), round(oy + y * s)
        self.draw.rectangle((left, top, max(left, round(ox + (x + w) * s) - 1),
                             max(top, round(oy + (y + h) * s) - 1)), fill=color)

    def bar(self, outline, x, y):
        """A light bar with its green edge, antialiased."""
        s = self.scale
        fine = 4 if s < 1.5 else 3 if s < 3 else 2
        edge = max(1.0, s)
        points = [(self.ox + (x + px) * s, self.oy + (y + py) * s) for px, py in outline]
        left = int(min(p[0] for p in points) - edge - 1)
        top = int(min(p[1] for p in points) - edge - 1)
        size = (int(max(p[0] for p in points) + edge + 2) - left, int(max(p[1] for p in points) + edge + 2) - top)
        points = [((px - left) * fine, (py - top) * fine) for px, py in points]
        shape = Image.new("L", (size[0] * fine, size[1] * fine), 0)
        draw = ImageDraw.Draw(shape)
        line = max(1, round(edge * fine))
        draw.polygon(points, fill=255)
        core = shape.copy()
        draw.line([*points, points[0], points[1]], fill=255, width=line, joint="curve")
        ImageDraw.Draw(core).line([*points, points[0], points[1]], fill=0, width=line, joint="curve")
        self.image.paste(GREEN, (left, top), shape.reduce(fine))
        self.image.paste(BAR, (left, top), core.reduce(fine))

    def digits(self, masks):
        for origin, mask in zip(self.row.stage.origins, masks, strict=True):
            for bar in range(7):
                if mask & (1 << bar):
                    self.bar(crew.BARS[bar], origin, crew.DIGIT_TOP)

    def floor(self, width):
        """The ground and its hazard stripes, across the whole panel."""
        s, ground = self.scale, self.row.stage.floor
        beyond = int(max(self.ox, 0) / s) // 16 * 16 + 32
        right = int((width - self.ox) / s) + 16
        for x in range(-beyond, right, 16):
            for k in range(4):
                self.box(x + 3 - k, ground + 4 + k, 8, 1, HATCH)
        self.box(-beyond, ground + 1, beyond + right, 2, STEEL)

    def colon(self, color, core):
        for y in (100, 130):
            self._dot(160, y, color, core)

    def side_dots(self, color, core):
        """The separator under a row of hours, where there is no second pair beside it."""
        for x in (66, 90):
            self._dot(x, self.row.stage.floor - 8, color, core)

    def _dot(self, x, y, color, core):
        s, fine = self.scale, 4
        radius = max(1.5, 4 * s)
        cx, cy = self.ox + x * s, self.oy + y * s
        left, top = int(cx - radius - 1), int(cy - radius - 1)
        side = int(2 * radius + 4)
        for r, fill in ((radius, color), (radius - max(1.0, s), core)):
            if r <= 0 or fill is None:
                continue
            mask = Image.new("L", (side * fine, side * fine), 0)
            mx, my = (cx - left) * fine, (cy - top) * fine
            ImageDraw.Draw(mask).ellipse((mx - r * fine, my - r * fine, mx + r * fine, my + r * fine), fill=255)
            self.image.paste(fill, (left, top), mask.reduce(fine))

    def text(self, x, y, text, size, color=QUIET):
        P.put_text(self.image, (self.ox + x * self.scale, self.oy + y * self.scale), text, size, color, bold=True,
                   anchor="mm")

    # ------------------------------------------------------------ the crew
    def crew(self, plan, t):
        """Everybody at ``t``: ladders behind, then each lane from the back to the front."""
        poses = [crew.pose(plan, i, t) for i in range(len(plan.jobs))]
        for job, pose in zip(plan.jobs, poses, strict=True):
            self._ladder(job.base, pose)
        for lane in (2, 1, 0):
            for job, pose in zip(plan.jobs, poses, strict=True):
                if job.lane == lane and self._visible(pose.x):
                    if pose.carrying:
                        self.bar(crew.rotated(pose.angle), *pose.load)
                    self._worker(pose)

    def _visible(self, x):
        center = self.ox + x * self.scale
        return -24 * self.scale < center < self.image.width + 24 * self.scale

    def _ladder(self, x, pose):
        if pose.ladder >= pose.ground:
            return
        for side in (-7, 7):
            self.box(x + side, pose.ladder, 2, pose.ground - pose.ladder, STEEL)
        for y in range(pose.ground - 5, pose.ladder - 1, -9):
            self.box(x - 5, y, 12, 2, STEEL)

    def _worker(self, pose):
        box, x, y, facing = self.box, pose.x, pose.feet, pose.direction
        detailed = self.scale >= 0.8
        for side in (-1, 1):
            foot = y - (3 if pose.step * side > 0 else 0)
            leg = x + side * 3 + (side * pose.step if y == pose.ground else 0)
            box(leg - 2, y - 9, 4, foot - y + 9, BLUE)
            if detailed:
                box(leg - 2 + (-1 if facing < 0 else 0), foot - 2, 5, 3, INK)
                box(leg - 2, foot - 2, 4, 1, WHITE)
        y -= pose.step == 1
        box(x - 6, y - 17, 12, 11, INK if detailed else ORANGE)
        box(x - 5, y - 17, 10, 9, ORANGE)
        if detailed:
            for strap in (-3, 2):
                box(x + strap, y - 16, 2, 8, YELLOW)
            box(x - 5, y - 12, 10, 2, WHITE)
            box(x - 5, y - 24, 10, 7, INK)
        box(x - 4 + facing, y - 23, 8, 5, SKIN)
        if detailed:
            box(x + 2 * facing - 1, y - 23, 2, 3, INK)
        box(x - 5, y - 27, 10, 4, YELLOW)
        box(x - 3, y - 29, 6, 3, YELLOW)
        if detailed:
            box(x - 1, y - 28, 2, 3, LAMP)
        box(x - 6 + facing, y - 25, 12, 2, ORANGE)
        climbing = y < pose.ground
        for side in (-1, 1):
            if pose.carrying:
                hand = y - 17
            else:
                hand = y - 16 + side * pose.step * 4 if climbing else y - 12 + side * pose.step
            end = x + 7 * side
            if side * pose.reach > 0:
                end, hand = end + pose.reach, y - 19
            self._arm(x + 4 * side, y - 16, end, hand)
            box(end - 1, hand, 3, 3, WHITE)

    def _arm(self, x0, y0, x1, y1):
        s = self.scale
        self.draw.line((self.ox + (x0 + .5) * s, self.oy + (y0 + 1.5) * s, self.ox + (x1 + .5) * s,
                        self.oy + (y1 + 1.5) * s), fill=BLUE, width=max(1, round(3 * s)))
