"""Kojiro layer engine.

Composition per frame:

    base (cached)   wallpaper + effects + frosted regions + contrast panels
    widget layers   one cached layer per widget, re-rendered only when what it
                    shows changes (rounded values, animation phase); a turning
                    fan has a second one for its blades
    final image     the previous frame with the rectangles of the changed layers
                    drawn again in z-order; the same object when nothing changed

The drivers diff consecutive frames, so a static wallpaper costs nothing
after the first frame: only the rectangles whose numbers changed travel over
USB. Telemetry is shared; ``needs`` tells the collector which optional
sensors (fans, disks, processes...) the visible widgets use.
"""

import collections
import dataclasses
import json
import math
import time

from PIL import Image, ImageDraw, ImageFilter

from .. import compact, telemetry
from ..themes import static_interval
from . import data, layout, model, wallpaper, widgets
from .draw import FAN_BLADES, luminance_stats

LAYER_CACHE = 192               # layers, and pixels in all of them
LAYER_CACHE_PIXELS = 6_000_000
FAN_STEP = 6                    # degrees between two drawings of the blades
LONGEST_REST = 10.0             # seconds without a render when no widget is due
GEOMETRY_KEYS = ("x", "y", "w", "h", "anchor", "locked", "group")
MICRO_PRIORITY = ("clock", "cpu", "gpu", "ram", "net_down", "disk", "swap", "net_up", "fan")


class AlertState:
    """Discrete alert level with hysteresis and cooldown (no flapping).
    ``now`` is monotonic: a corrected clock must not hold a level."""

    def __init__(self):
        self.level = 0
        self.changed = -1e9
        self.entered_crit = -1e9

    def update(self, value, warn, crit, hysteresis, cooldown, now):
        if value is None or warn is None or crit is None:
            self.level = 0
            return 0
        target = 2 if value >= crit else (1 if value >= warn else 0)
        if target < self.level:
            # Only step down once clearly below the threshold and after the cooldown.
            threshold = crit if self.level == 2 else warn
            if value > threshold - hysteresis or now - self.changed < cooldown:
                target = self.level
        if target != self.level:
            if target == 2:
                self.entered_crit = now
            self.level = target
            self.changed = now
        return self.level


def continuous_level(value, warn, crit):
    """0..2 for the gradual colour (starts shifting 10 units before ``warn``)."""
    if value is None or warn is None or crit is None:
        return 0.0
    if value < warn:
        return max(0.0, (value - (warn - 10)) / 10) * 0.6
    if value < crit:
        return 1.0 + (value - warn) / max(1e-6, crit - warn)
    return 2.0


def _signature(widget):
    return json.dumps({k: v for k, v in widget.items() if k not in GEOMETRY_KEYS}, sort_keys=True)


def micro_layout(widgets_, size):
    """Up to three/four readable rows for tiny panels (80x160 and similar)."""
    width, height = size
    visible = {w["type"]: w for w in widgets_ if w.get("visible", True)}
    chosen = [visible[t] for t in MICRO_PRIORITY if t in visible][:4 if height > width else 3]
    if not chosen:
        return []
    rows = len(chosen)
    result = []
    for index, widget in enumerate(chosen):
        clone = dict(widget, opts=dict(widget.get("opts", {})))
        clone.update({"x": 0.04, "y": 0.03 + index * 0.94 / rows, "w": 0.92, "h": 0.94 / rows * 0.92,
                      "anchor": "tl", "rotation": 0, "glow": min(widget.get("glow", 0), 30)})
        if widget["type"] == "clock":
            clone["style"] = "plain"
            clone["opts"]["date"] = False
            clone["opts"]["weekday"] = False
        elif widget["type"] in ("cpu", "gpu", "ram", "swap", "disk"):
            clone["style"] = "bar"
            clone["show_icon"] = False
        else:
            clone["style"] = "text"
        result.append(clone)
    return result


class KojiroTheme:
    def __init__(self, info, ctx=None):
        self.info = info
        self.layers = collections.OrderedDict()      # key -> (RGB, mask, offset x, offset y)
        self.layer_pixels = 0
        self.metrics = {}
        self.alerts = {}
        self.smoothed = {}
        self.fan_angles = {}
        self.needs = data.needs([])
        self.animating = False
        self._due = 0.0                 # monotonic time of the next change of a value
        self._clock_period = None       # seconds between changes of the clock widgets, None without one
        self._frame = None              # last composed frame, its background and its layers
        self._frame_base = None
        self._items = []
        self._base_key = None
        self._base = None
        self._panels = {}
        self._last = time.monotonic()
        self.boxes = {}                 # id -> pixel box of the last frame (editor hit-testing)
        self.render_ms = 0.0

    # ------------------------------------------------------------ helpers
    def _config(self, settings):
        config = settings.get("kojiro")
        if not isinstance(config, dict) or "layouts" not in config:
            config, _problems = model.validate(config)
        return config

    def _base_image(self, config, size, visible, boxes, store_dir):
        theme = config["theme"]
        frosted = tuple((w["id"], boxes[w["id"]], w["frost"], w.get("radius", 12)) for w in visible
                        if w.get("frost", 0) > 0)
        assist = theme.get("contrast_assist", "auto")
        assisted = tuple((w["id"], boxes[w["id"]]) for w in visible
                         if w.get("bg_opacity", 0) == 0 and assist != "off"
                         and w["type"] not in ("separator", "frame", "distro"))
        key = (json.dumps(config["wallpaper"], sort_keys=True), theme.get("bg_effect"),
               theme.get("bg_effect_strength"), theme.get("bg_effect_color"), size, frosted, assisted, assist,
               store_dir)
        if key == self._base_key:
            return self._base
        image = wallpaper.render(config["wallpaper"], theme, size, store_dir).convert("RGBA")
        scale = min(size) / 480
        for _id, (x, y, w, h), frost, radius in frosted:
            region = image.crop((x, y, x + w, y + h)).filter(ImageFilter.GaussianBlur(frost * scale * 1.5))
            mask = Image.new("L", region.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=min(w, h) * radius / 100, fill=255)
            image.paste(region, (x, y), mask)
        panels = {}
        for widget_id, (x, y, w, h) in assisted:
            left, top, right, bottom = max(0, x), max(0, y), min(size[0], x + w), min(size[1], y + h)
            if right - left < 2 or bottom - top < 2:
                continue
            region = image.crop((left, top, right, bottom))
            mean, spread = luminance_stats(region)
            if assist == "always" or mean > 0.5 or spread > 0.42:
                strength = 0.55 if assist == "always" else min(0.7, 0.35 + max(mean - 0.5, spread - 0.42))
                panels[widget_id] = ((6, 8, 16), strength)
        self._base_key, self._base, self._panels = key, image.convert("RGB"), panels
        return self._base

    def _metric(self, widget, stats, wall, now, demo):
        if widget["type"] == "clock":
            opts = widget.get("opts", {})
            period = 1.0 if opts.get("seconds") or opts.get("blink", True) else 60.0
            self._clock_period = min(period, self._clock_period or period)
            return data.metric(widget, stats, wall)
        refresh = widget.get("refresh") or model.default_refresh(widget["type"])
        cached = self.metrics.get(widget["id"])
        signature = (widget["type"], json.dumps(widget.get("opts", {}), sort_keys=True), widget.get("label"),
                     widget.get("unit"), widget.get("decimals"), widget.get("warn"), widget.get("crit"), demo)
        if cached is None or cached[2] != signature or now - cached[0] >= refresh - 0.05:      # a wake-up is not exact
            cached = self.metrics[widget["id"]] = (now, data.metric(widget, stats, wall), signature)
        self._due = min(self._due, cached[0] + refresh)
        return cached[1]

    def _state(self, widget, metric, theme, now, dt):
        state = {}
        animations = theme.get("animations", True) and not theme.get("reduce_motion", False)
        speed = theme.get("speed", 100) / 100
        wid = widget["id"]
        if theme.get("alerts", True) and widget.get("alerts", True) and metric.alert_value is not None:
            alert = self.alerts.setdefault(wid, AlertState())
            level = alert.update(metric.alert_value, metric.warn, metric.crit, theme.get("hysteresis", 3.0),
                                 theme.get("cooldown", 5.0), now)
            state["alert"] = round(continuous_level(metric.alert_value, metric.warn, metric.crit), 2)
            if level >= 1 and widget["type"] == "disk":
                state["attention"] = True
            if level == 2 and animations and now - alert.entered_crit < 8.0:
                phase = 0.5 + 0.5 * math.sin((now - alert.entered_crit) * 2 * math.pi / 1.2 * speed)
                if theme.get("pulse", True):
                    state["glow_boost"] = round(1 + 0.8 * phase, 1)
                if widget.get("blink_critical", True):
                    state["alpha"] = round(0.6 + 0.4 * phase, 1)
                self.animating = True
        if widget["type"] in ("net_down", "net_up"):
            state["glow_boost"] = round(1 + 0.8 * metric.extra.get("intensity", 0), 1)
        if (animations and widget["type"] == "fan" and widget.get("style") == "icon" and widget.get("show_icon", True)
                and widget.get("opts", {}).get("spin", True) and metric.available and metric.rpm):
            angle = self.fan_angles.get(wid, 0.0) + min(540.0, metric.rpm * 0.25) * speed * dt
            self.fan_angles[wid] = angle % (360 / FAN_BLADES)       # where the next blade was: the same picture
            state["fan_angle"] = int(self.fan_angles[wid] / FAN_STEP) * FAN_STEP
            self.animating = True
        if animations and widget.get("smooth", True) and metric.available:
            current = self.smoothed.get(wid, metric.fraction)
            target = metric.fraction
            if abs(target - current) > 0.004:
                current += (target - current) * min(1.0, dt * 6 * speed)
                self.animating = True
            else:
                current = target
            self.smoothed[wid] = current
            if current != metric.fraction:
                metric = dataclasses.replace(metric, fraction=round(current, 3))
        return state, metric

    def _layer(self, widget, content, size, theme, state, render):
        """(RGB, mask, offset x, offset y) of the visible part of what ``render`` draws."""
        key = (widget["id"], _signature(widget), content, size, tuple(sorted(state.items())),
               self._panels.get(widget["id"]), theme.get("font"))
        layer = self.layers.get(key)
        if layer is not None:
            self.layers.move_to_end(key)
            return layer
        image, (pad_x, pad_y) = render(state)
        box = image.getbbox() or (0, 0, 1, 1)
        image = image.crop(box)
        layer = self.layers[key] = (image.convert("RGB"), image.getchannel("A"), box[0] - pad_x, box[1] - pad_y)
        self.layer_pixels += image.width * image.height
        while len(self.layers) > LAYER_CACHE or (self.layer_pixels > LAYER_CACHE_PIXELS and len(self.layers) > 1):
            _key, (old, *_rest) = self.layers.popitem(last=False)
            self.layer_pixels -= old.width * old.height
        return layer

    def _widget_layers(self, widget, metric, size, theme, state):
        def render(state):
            return widgets.render(widget, metric, size, theme, state, self._panels.get(widget["id"]))
        if "fan_angle" not in state:
            return [self._layer(widget, metric.key(), size, theme, state, render)]
        still = {key: value for key, value in state.items() if key != "fan_angle"}
        return [self._layer(widget, metric.key(), size, theme, dict(still, part="text"), render),
                self._layer(widget, None, size, theme, dict(state, part="blades"), render)]

    def _compose(self, base, items):
        """The frame for these layers, from the previous one where only some of them changed."""
        old = self._items
        rects = None
        if base is self._frame_base and len(old) == len(items):
            rects = [_box(item) for before, after in zip(old, items, strict=True)
                     if before[0] is not after[0] or before[1:] != after[1:] for item in (before, after)]
            if not rects:
                return self._frame
            if sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in rects) > base.width * base.height:
                rects = None
        self._frame_base, self._items = base, items
        frame = self._frame.copy() if rects else base
        for rect in rects or [(0, 0, *base.size)]:
            x0, y0 = max(0, rect[0]), max(0, rect[1])
            x1, y1 = min(base.width, rect[2]), min(base.height, rect[3])
            if x1 <= x0 or y1 <= y0:
                continue
            region = base.crop((x0, y0, x1, y1))
            for (image, mask, _dx, _dy), x, y in items:
                if x < x1 and y < y1 and x + image.width > x0 and y + image.height > y0:
                    region.paste(image, (x - x0, y - y0), mask)
            if rects:
                frame.paste(region, (x0, y0))
            else:
                frame = region
        self._frame = frame
        return frame

    # ------------------------------------------------------------ theme API
    def render(self, width, height, settings, ctx=None, store_dir=None, only=None):
        """RGB frame; the same object as the last one when nothing changed: callers do not draw on it."""
        started = time.perf_counter()
        wall, now = time.time(), time.monotonic()
        dt = min(1.0, max(0.0, now - self._last))
        self._last = now
        config = self._config(settings)
        theme = config["theme"]
        size = (width, height)
        widget_list, ref = model.layout_for(config, height > width)
        if compact.needed(width, height):
            widget_list, ref = micro_layout(widget_list, size), size
        demo = theme.get("demo") or bool(getattr(ctx, "demo", False))
        stats = data.demo_stats(wall) if demo else (ctx.telemetry() if ctx is not None and hasattr(ctx, "telemetry")
                                                   else telemetry.snapshot())
        visible = [w for w in widget_list if w.get("visible", True) and (only is None or w["id"] in only)]
        boxes = {w["id"]: layout.int_box(layout.to_pixels(w, size, ref)) for w in widget_list}
        self.boxes = boxes
        base = self._base_image(config, size, visible, boxes, store_dir)
        self.animating = False
        self._due, self._clock_period = now + LONGEST_REST, None
        items = []
        for widget in visible:
            metric = self._metric(widget, stats, wall, now, demo)
            hide = widget.get("hide_unavailable") or (widget["type"] == "swap"
                                                      and widget.get("opts", {}).get("hide_when_none"))
            if not metric.available and hide:
                continue
            state, metric = self._state(widget, metric, theme, now, dt)
            x, y, w, h = boxes[widget["id"]]
            items += [(layer, x + layer[2], y + layer[3])
                      for layer in self._widget_layers(widget, metric, (w, h), theme, state)]
        frame = self._compose(base, items)
        self.needs = data.needs(widget_list)
        self.render_ms = (time.perf_counter() - started) * 1000
        return frame

    def frame_interval(self, settings, ctx):
        if self.animating:
            return 1.0 / max(1.0, getattr(ctx, "target_fps", 8.0) if ctx is not None else 8.0)
        # Static content: wake on the next wall-clock second (clock digits stay
        # exact), twice per second with the fluid profile, or when something is due.
        tick = static_interval(settings, ctx)
        if self._clock_period == 1.0:
            return tick
        rest = self._due - time.monotonic()
        if self._clock_period:
            rest = min(rest, 60 - time.time() % 60 + 0.01)
        return max(tick, rest)

    def close(self):
        self.layers.clear()
        self.layer_pixels = 0
        self.metrics.clear()


def _box(item):
    (image, *_rest), x, y = item
    return x, y, x + image.width, y + image.height
