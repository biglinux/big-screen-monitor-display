"""SegmentCrew: a digital clock whose digits are taken apart and rebuilt by a small crew.

Every minute the workers walk in, climb their ladders, hand the bars over and fit the new
digits on second zero. Nothing is stored between frames but the plan of the current shift:
a frame is a function of the time, so a late one shows the right moment and a clock that
jumps leaves nothing behind. The choreography comes from SegmentCrew (see ``plan``).
"""

import time

from PIL import Image

from .. import themes
from ..bigmedia.layout import is_micro
from ..bigmedia.strip import TelemetryStrip
from . import plan as crew, scene

CREW_FPS = 18.0                   # one drawing every 55 ms, as in the original
PREPARE = 42                      # second of the minute in which the next shift is planned
JUMP = 10.0                       # a longer gap or a clock change does not resume a shift
LAYERS = 5                        # digits standing during a shift: before, three pickups, after
SHIFT_EVERY = 300                 # seconds between the small moves against burn-in
SHIFT_PATH = ((0, 0), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
REPLAY = 38.0                     # seconds of the 20:59 to 21:00 demonstration


class Shift:
    """The plans of every row for the turn to minute ``due`` (epoch)."""

    def __init__(self, due, before, after, rows, width):
        self.due, self.faces = due, (before, after)
        self.plans = [crew.Plan(row.digits(before), row.digits(after), due // 60 + row.first, row.stage)
                      for row in rows]
        # Past the sides of the stage the crew keeps walking up to the edge of the panel.
        extra = [int(max(0, row.beyond(width) - 20) * crew.MS_PER_PIXEL) for row in rows]
        busy = [(p, e) for p, e in zip(self.plans, extra, strict=True) if p.jobs]
        self.start = min((min(j.delay for j in p.jobs) - e for p, e in busy), default=crew.BOUNDARY)
        self.end = max((p.finish + e for p, e in busy), default=crew.BOUNDARY)


class SegmentCrewTheme:
    still_at = 57.5               # second of 20:59 that tells the story in one picture
    draws_round = True            # places its own clock on a round panel instead of using the inner square

    def __init__(self, info, ctx=None, clock=time.time, monotonic=time.monotonic):
        self.info, self.ctx = info, ctx
        self._clock, self._monotonic = clock, monotonic
        self.strip = TelemetryStrip()
        self._replay = None           # (monotonic start, epoch shown at that moment)
        self._forget()

    def _forget(self):
        self._layout_key = self._rows = None
        self._layers = {}
        self._shift = None
        self._next_due = None
        self._skip = None             # minute whose shift was already under way when the clock appeared
        self._seen = None             # (wall, monotonic) of the previous frame
        self._active = False

    def close(self):
        self._forget()
        self.strip = TelemetryStrip()

    # ------------------------------------------------------------ time
    def replay(self, seconds=46.0):
        """Show the turn from 20:59 to 21:00 once, from ``seconds`` into 20:59."""
        self.debug_seek(seconds)

    def debug_seek(self, seconds, *_ignored):
        now = time.localtime(self._clock())
        self._forget()
        epoch = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 20, 59, 0, 0, 0, -1))
        self._replay = self._monotonic(), epoch + seconds
        self._seen = epoch + seconds, self._monotonic()

    @property
    def replaying(self):
        return self._replay is not None

    def now(self):
        if self._replay is not None:
            started, epoch = self._replay
            elapsed = self._monotonic() - started
            if elapsed < REPLAY:
                return epoch + elapsed
            self._forget()
            self._replay = None
        return self._clock()

    def _phase(self, wall):
        """``(shift time, minute being left or reached)`` nearest to ``wall``."""
        minute = int(wall // 60) * 60
        ms = int((wall - minute) * 1000)
        shift = self._shift
        if shift is not None and shift.due == minute and ms + crew.BOUNDARY < shift.end:
            return ms + crew.BOUNDARY, minute
        return ms - 60000 + crew.BOUNDARY, minute + 60

    def _jumped(self, wall):
        """The clock has just appeared, was suspended or corrected: no plan of before is valid."""
        mono, seen = self._monotonic(), self._seen
        self._seen = wall, mono
        if seen is not None and mono - seen[1] < JUMP and abs((wall - seen[0]) - (mono - seen[1])) < 2.0:
            return False
        self._shift = None
        return True

    # ------------------------------------------------------------ frame
    def render(self, width, height, settings, ctx):
        time.tzset()                  # the machine may change its time zone while this runs
        wall = self.now()
        jumped = self._jumped(wall)
        twelve = settings.get("sc_hours", "24") == "12"
        round_panel = getattr(ctx, "shape", "rect") == "round"
        small = is_micro(width, height)
        reading = _reading(wall, twelve)
        shows_time = settings.get("sc_footer_clock", True) and not small       # there the sensors need the room
        band = self._band(width, height, settings, wall, round_panel, reading if shows_time else "")
        rows = self._place(width, height, 0 if band is None else band.height, settings, ctx, round_panel)
        minute = int(wall // 60) * 60
        t, due = self._phase(wall)
        shift = None
        if not settings.get("sc_reduced_motion", False) and due != self._skip and \
                t >= PREPARE * 1000 - 60000 + crew.BOUNDARY:
            shift = self._plan(due, twelve, rows, width)
            if jumped and t > shift.start:
                self._skip, shift = due, None         # the time first: not the middle of a shift
        self._next_due = due if shift is None else shift.due + shift.start / 1000 - crew.BOUNDARY / 1000
        self._active = shift is not None and shift.start <= t < shift.end
        offset = self._offset(width, height, wall, settings, ctx)
        if self._active:
            standing = tuple(m for p in shift.plans for m in p.stationary(t))
            unsure = any(p.incomplete(t) for p in shift.plans)
        else:
            standing, unsure = _face(minute, twelve), False
        image = self._layer(width, height, rows, standing, offset, _half(wall) if twelve else "").copy()
        lit = settings.get("sc_colon", "blink") == "fixed" or int(wall) % 2 == 0
        painters = [scene.Painter(image, row, offset) for row in rows]
        colors = (scene.GREEN, scene.BAR) if lit else (scene.DARK, None)
        if len(rows) == 1:
            painters[0].colon(*colors)
        elif lit:
            painters[0].side_dots(*colors)
        if unsure and band is not None and small:
            band = self._band(width, height, settings, wall, round_panel, reading)
        elif unsure and (band is None or not shows_time):
            self._write_reading(painters, reading)
        if self._active:
            for painter, shift_plan in zip(painters, shift.plans, strict=True):
                painter.crew(shift_plan, t)
        if band is not None:
            image.paste(band, ((width - band.width) // 2, self._bottom(height, round_panel, width) - band.height))
        return image

    def frame_interval(self, settings, ctx):
        wall = self.now()
        into = wall % 60
        until_turn = 60 - into + 0.002
        if self._active:
            fps = min(CREW_FPS, getattr(ctx, "target_fps", 0) or CREW_FPS)
            return min(1.0 / fps, until_turn)
        wait = until_turn
        if settings.get("sc_footer", True) or settings.get("sc_colon", "blink") != "fixed":
            wait = min(wait, themes.static_interval(settings, ctx))
        if into < PREPARE:
            wait = min(wait, PREPARE - into + 0.01)
        elif self._next_due is not None and self._next_due > wall:
            wait = min(wait, self._next_due - wall)
        return max(0.01, wait)

    # ------------------------------------------------------------ parts
    @staticmethod
    def _bottom(height, round_panel, width):
        if not round_panel:
            return height
        return (height + int(min(width, height) * themes.ROUND_SAFE)) // 2

    def _band(self, width, height, settings, wall, round_panel, clock):
        if not settings.get("sc_footer", True):
            return None
        if round_panel:
            width = height = int(min(width, height) * themes.ROUND_SAFE)
        return self.strip.render(width, height, settings, wall, clock)

    def _place(self, width, height, footer, settings, ctx, round_panel):
        margin = self._margin(width, height, settings, ctx)
        key = width, height, footer, margin, round_panel
        if key != self._layout_key:
            self._layout_key, self._shift = key, None
            self._layers.clear()
            top = (height - int(min(width, height) * themes.ROUND_SAFE)) // 2 if round_panel else 0
            area = margin, top + margin, width - margin, self._bottom(height, round_panel, width) - footer - margin
            self._rows = scene.arrange(width, height, area, round_panel)
        return self._rows

    def _plan(self, due, twelve, rows, width):
        before, after = _face(due - 60, twelve), _face(due, twelve)
        shift = self._shift
        if shift is None or shift.due != due or shift.faces != (before, after):
            shift = self._shift = Shift(due, before, after, rows, width)
        return shift

    def _layer(self, width, height, rows, standing, offset, half):
        """Background, floor and the bars standing on the clock."""
        key = standing, offset, half
        image = self._layers.get(key)
        if image is None:
            image = Image.new("RGB", (width, height), scene.DARK)
            for row in rows:
                painter = scene.Painter(image, row, offset)
                painter.floor(width)
                painter.digits(row.digits(standing))
            if half:
                painter = scene.Painter(image, rows[0], offset)
                size = max(7, 15 * rows[0].scale)
                if len(rows) == 1:
                    painter.text(160, 76, half, size)
                else:
                    painter.text(145, 73, half[0], size)
                    painter.text(145, 73 + 1.3 * size / rows[0].scale, half[1], size)
            while len(self._layers) >= LAYERS:
                self._layers.pop(next(iter(self._layers)))
            self._layers[key] = image
        return image

    @staticmethod
    def _write_reading(painters, text):
        """The time in small text while the digits are being taken apart."""
        painter = painters[-1]
        size = max(8, 15 * painter.scale)
        if len(painters) == 1:
            painter.text(160, 152, text, size)
        else:
            painter.text(painter.row.stage.width / 2, painter.row.stage.floor + 1, text, size, scene.WHITE)

    @staticmethod
    def _margin(width, height, settings, ctx):
        """Pixels the clock may move against burn-in; the Android client already moves its whole picture."""
        if not settings.get("sc_burn_in", True):
            return 0
        display = getattr(ctx, "display_id", None) or ""
        if display.startswith("android-") and settings.get("android_burn_in", True):
            return 0
        return max(1, min(4, min(width, height) // 120))

    def _offset(self, width, height, wall, settings, ctx):
        margin = self._margin(width, height, settings, ctx)
        x, y = SHIFT_PATH[int((wall + 30) // SHIFT_EVERY) % len(SHIFT_PATH)]      # never while the crew is at work
        return x * margin, y * margin


def _face(epoch, twelve):
    local = time.localtime(epoch)
    return crew.face(local.tm_hour, local.tm_min, twelve)


def _half(wall):
    return "AM" if time.localtime(wall).tm_hour < 12 else "PM"


def _reading(epoch, twelve):
    local = time.localtime(epoch)
    hour = (local.tm_hour % 12 or 12) if twelve else local.tm_hour
    return f"{hour}:{local.tm_min:02d}" if twelve else f"{hour:02d}:{local.tm_min:02d}"
