"""Common types for display drivers.

Driver contract (every family):

* ``open()`` connects, runs the family handshake and leaves the panel ready
  for frames of ``native_size`` (always landscape, width >= height). The
  runtime rotates frames for portrait or upside-down mounting, so drivers
  never need a software orientation of their own.
* ``present(image)`` sends one frame and returns a :class:`Transfer`.
* ``set_brightness(percent)``, ``probe()``, ``invalidate()``, ``close()``.
* ``capabilities`` describes what the hardware offers; the GUI only shows
  what a device really supports.

Two kinds of output (``capabilities.output``):

* ``raster`` - the panel has a framebuffer; ``present(image)`` receives a
  rendered PIL image (every theme works).
* ``telemetry`` - the device draws its own numbers (DeepCool digital
  coolers); ``present(frame)`` receives a :class:`bsmd.displays.deepcool.metrics.Frame`
  of validated CPU values, never an image.

Failures always raise :class:`DisplayError` with a kind the recovery state
machine understands. Panels never confirm what they show: a successful
transfer means the device accepted the data.
"""

import time
from dataclasses import dataclass, field

from .. import frames

NOT_FOUND = "not_found"
PERMISSION = "permission"
DISCONNECTED = "disconnected"
TIMEOUT = "timeout"
IO = "io"
PROTOCOL = "protocol"
BUSY = "busy"            # another program holds the device
# The device answers on USB but its firmware stopped taking data, and only
# removing its power brings it back (unplug and plug the cable again).
NEEDS_REPLUG = "needs_replug"

FATAL_KINDS = {NOT_FOUND, PERMISSION, DISCONNECTED, BUSY, NEEDS_REPLUG}
# Conditions a process restart cannot fix: retry slowly, never escalate to FAILED.
EXTERNAL_KINDS = {PERMISSION, BUSY, NEEDS_REPLUG}


class DisplayError(Exception):
    def __init__(self, kind, message, cause=None):
        super().__init__(message)
        self.kind = kind
        self.cause = cause

    def __str__(self):
        text = super().__str__()
        return f"{self.kind}: {text}" + (f" ({self.cause})" if self.cause else "")


@dataclass
class Transfer:
    bytes: int = 0
    rects: int = 0
    full: bool = False
    duration: float = 0.0


@dataclass
class Capabilities:
    native_size: tuple = (0, 0)          # landscape frame size accepted by present()
    encoding: str = "rgb565le"           # rgb565le, rgb565be, bgr, bgra, png/jpeg
    brightness: bool = True
    brightness_steps: int = 101          # 2 = on/off only
    partial_update: bool = True
    leds: bool = False                   # backplate RGB LEDs
    sensors: tuple = ()                  # e.g. ("room_temperature", "humidity")
    shape: str = "rect"                  # rect or round
    transport: str = "serial"            # serial or usb
    max_payload: int = 0                 # bytes per transfer, 0 = unlimited
    notes: tuple = ()
    output: str = "raster"               # raster (framebuffer) or telemetry (structured CPU values)
    metrics: tuple = ()                  # telemetry: metrics the firmware shows, physical order
    display: str = "lcd"                 # lcd or segment (numeric)
    touch: str = ""                      # "" none, "single" single-point touchscreen (events via on_input)
    # "panel": the runtime rotates frames for the mounting; "device": the device
    # rotates itself (Android) and frames are drawn at its current aspect.
    orientation: str = "panel"

    def as_dict(self):
        return {key: (list(value) if isinstance(value, tuple) else value)
                for key, value in self.__dict__.items()}


@dataclass
class DeviceInfo:
    driver: str
    model: str
    width: int
    height: int
    location: str = ""
    details: dict = field(default_factory=dict)


def percent(value):
    return max(0, min(100, int(value)))


def dims_backlight(driver):
    """Whether the hardware has levels between off and full (some only switch it)."""
    return bool(driver.capabilities.brightness) and driver.capabilities.brightness_steps > 2


def backlight_step(driver, value):
    """What ``value`` percent is on the hardware: the same step needs no new command."""
    step = getattr(driver, "brightness_step", None)
    return step(value) if step else percent(value)


RASTER, TELEMETRY = "raster", "telemetry"


class TelemetryDriver:
    """Base of drivers whose device shows structured values instead of images.

    Subclasses implement ``open()``, ``present(frame)`` (returns a Transfer)
    and ``close()``. Brightness, test patterns and invalidation do not apply.
    """

    DRIVER = "telemetry"

    def __init__(self):
        self.native_size = (0, 0)
        self.capabilities = Capabilities(output=TELEMETRY, brightness=False, brightness_steps=0,
                                         partial_update=False, encoding="metrics")
        self.info = None
        self.min_interval = 1.0

    def set_brightness(self, _percent):
        return None

    def invalidate(self):
        return None

    def probe(self):
        return True


class RasterDriver:
    """Partial-update logic shared by drivers that accept rectangles.

    Subclasses implement ``_blit(image, rect)`` (send the region of a full
    frame) and may tune the tile grid. Changes are detected on packed RGB888
    values, so colours finer than RGB565 are not lost for true-colour panels.
    """

    TILE = (32, 16)
    MAX_RECTS = 16
    TIGHT_RECTS = False           # trim rectangles to changed pixels (panel accepts any x/y/size)
    FULL_REFRESH_RATIO = 0.6
    DRIVER = "raster"

    def __init__(self):
        self.native_size = (0, 0)
        self.capabilities = Capabilities()
        self.info = None
        self._prev = None

    def invalidate(self):
        self._prev = None

    def _blit(self, image, rect):
        raise NotImplementedError

    def _blit_full(self, image):
        return self._blit(image, (0, 0, *self.native_size))

    def present(self, image):
        if image.size != self.native_size:
            raise ValueError(f"frame {image.size} != panel {self.native_size}")
        start = time.monotonic()
        key = frames.image_key(image)
        width, height = self.native_size
        rects = None
        if self.capabilities.partial_update:
            rects = frames.plan_rects(key, self._prev, *self.TILE, self.MAX_RECTS, self.TIGHT_RECTS)
        elif self._prev is not None and self._prev.shape == key.shape and not (key != self._prev).any():
            rects = []
        if rects == []:
            return Transfer(duration=time.monotonic() - start)
        if rects is not None and sum(map(frames.rect_area, rects)) > width * height * self.FULL_REFRESH_RATIO:
            rects = None
        try:
            if rects is None:
                sent, count = self._blit_full(image), 1
            else:
                sent, count = sum(self._blit(image, rect) for rect in rects), len(rects)
        except BaseException:
            self._prev = None
            raise
        self._prev = key
        return Transfer(sent, count, rects is None, time.monotonic() - start)
