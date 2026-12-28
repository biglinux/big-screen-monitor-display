"""Screen rest: what one display does while nobody uses the computer.

A :class:`Rest` belongs to one display session. Each step is told since when the session
of the person has been without input and answers whether the clock takes the place of the
theme; the backlight is a function of the time since then, so nothing is queued and a
return needs no command to be undone. Everything here is about one moment of a monotonic
clock given by the caller: no thread, no timer, no device.
"""

import threading

THEME = "segmentcrew"             # what a resting display shows
NORMAL, ENTERING, RESTING, RETURNING = "normal", "entering", "resting", "returning"
TRIAL_SECONDS = 75.0              # "Test on the display": long enough to see one minute turn
PLAYING_GRACE = 10.0              # the silence between two tracks is not the end of the music
CHECK_EVERY = 15.0                # a resting display looks again whether the computer is still idle
RAMP_PITCH = 0.1                  # seconds between two backlight levels, at least
NEVER = float("-inf")


def target(settings):
    """Backlight a resting display ends at; never above the one it had."""
    base = settings["brightness"]
    return base if settings["rest_dim"] == "keep" else min(base, settings["rest_brightness"])


class Rest:
    """Whether one display rests, and how bright it is. Safe to use from any thread.

    ``on_return`` runs at the end of a rest, in the thread that ended it and with the lock
    held: it must not call back here."""

    def __init__(self, clock, on_return=lambda: None):
        self.clock, self.on_return = clock, on_return
        self.lock = threading.Lock()
        self.entered = None           # when the rest began: the start of the dimming
        self.returning = None         # when it ended, until a frame of the theme is on the display
        self.last_return_ms = None    # from the end of the rest to that frame
        self.touched = NEVER          # last use of the display itself: its delay starts again
        self.checked = clock()
        self.trial_until = None
        self.heard = NEVER            # when something was last playing
        self._chosen = None           # theme and brightness at the beginning; a new choice ends the rest
        self._finger = False          # the gesture that ended the rest is still going on

    @property
    def active(self):
        return self.entered is not None

    @property
    def trial(self):
        return self.trial_until is not None

    # ------------------------------------------------------------ events
    def touch(self):
        """The person used the display, or a command for it."""
        with self.lock:
            self._used(self.clock())

    def finger(self, first, last):
        """A touch event of the display, the ``first`` or ``last`` of its gesture: True when
        the gesture only served to end the rest. It is taken whole, so lifting the finger
        presses nothing on the picture that returns."""
        with self.lock:
            taken = self.entered is not None or (self._finger and not first)
            self._used(self.clock())
            self._finger = taken and not last
            return taken

    def start_trial(self):
        with self.lock:
            now = self.clock()
            self.trial_until, self.entered, self._chosen = now + TRIAL_SECONDS, now, None

    def failed(self):
        """The clock could not be drawn: the theme returns, and the delay counts again."""
        self.touch()

    def delivered(self):
        """A frame drawn after the end of the rest reached the display."""
        with self.lock:
            if self.returning is not None and self.entered is None:
                self.last_return_ms = round((self.clock() - self.returning) * 1000.0, 1)
                self.returning = None

    def _used(self, now):
        self.touched, self.trial_until = now, None
        self._leave(now)

    def _leave(self, now):
        if self.entered is not None:
            self.entered, self.returning = None, now
            self.on_return()

    # ------------------------------------------------------------ state
    def step(self, settings, since, playing=False, busy=False):
        """Settle the state for this moment; True while the display rests.

        ``since``: moment of the last use of the computer when it is idle, None while it is
        used or when nothing tells. ``busy``: a test pattern or a touch page is shown."""
        with self.lock:
            now = self.clock()
            checked, self.checked = self.checked, now
            if playing:
                self.heard = now
            chosen = settings["theme"], settings["brightness"]
            changed = self.entered is not None and self._chosen not in (None, chosen)
            if busy or changed or (self.trial and now >= self.trial_until):
                self._used(now)
            elif self.trial:
                self._chosen = chosen
            else:
                due = self._due(settings, since)
                if due is None or now < due:
                    self._leave(now)
                elif self.entered is None:
                    # A thread wakes a moment late: the dimming still began on time.
                    self.entered, self.returning, self._chosen = max(due, checked), None, chosen
            return self.entered is not None

    def _due(self, settings, since):
        if not settings["rest_enabled"] or since is None:
            return None
        due = max(since, self.touched) + settings["rest_after"] * 60.0
        return max(due, self.heard + PLAYING_GRACE) if settings["rest_keep_playing"] else due

    def phase(self, settings):
        with self.lock:
            if self.entered is None:
                return NORMAL if self.returning is None else RETURNING
            return RESTING if self._progress(settings) >= 1.0 else ENTERING

    def _progress(self, settings):
        if settings["rest_dim"] != "gradual" or target(settings) == settings["brightness"]:
            return 1.0
        return min(1.0, max(0.0, (self.clock() - self.entered) / settings["rest_ramp"]))

    def level(self, settings):
        """Backlight of this moment, in percent."""
        with self.lock:
            base = settings["brightness"]
            if self.entered is None:
                return base
            return round(base + (target(settings) - base) * self._progress(settings))

    def wait(self, settings, since):
        """Seconds until the state or the backlight may change by itself; None: never."""
        with self.lock:
            now = self.clock()
            if self.entered is None:
                due = self._due(settings, since)
                return None if due is None else max(0.0, due - now)
            waits = [CHECK_EVERY]
            if self.trial:
                waits.append(self.trial_until - now)
            if self._progress(settings) < 1.0:
                levels = settings["brightness"] - target(settings)
                waits.append(max(RAMP_PITCH, settings["rest_ramp"] / levels))
            return max(0.0, min(waits))
