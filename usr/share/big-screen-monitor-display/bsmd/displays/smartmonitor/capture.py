"""Turn any theme into a SmartMonitor dashboard by watching it draw.

The panel cannot show frames, only a flashed picture plus numbers and bars.
Instead of re-drawing every theme by hand, the theme's own renderer is run
with its ``ImageDraw`` calls intercepted:

1. render with fixed telemetry and a frozen clock -> the list of calls;
2. render again with one field changed (CPU usage, RAM used...) or with the
   clock moved; calls whose text or geometry changed depend on it;
3. render a last time with those calls rewritten: a value inside a text is
   cut out (the static words around it are still drawn by the theme, at the
   same place, font and colour), a moving bar is left out. That picture is the
   background;
4. every value becomes a number widget built from the *same font, size,
   colour and alignment* the theme used, and every bar a panel bar; a
   *binding* (:mod:`.fields`) says how to compute it from the live telemetry
   (the scale is measured: "11.3" for 11571 MB is x 1/1024).

Everything here changes process-wide state (telemetry, the clock, PIL), so it
runs in a separate process (:mod:`.worker`), never inside the service.
"""

import datetime
import difflib
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time

from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import fields, imgdat

SIZE = (480, 320)
DRAW_METHODS = ("text", "rectangle", "rounded_rectangle", "line", "ellipse", "pieslice", "arc", "polygon",
                "point", "chord", "regular_polygon")
RECTS = ("rectangle", "rounded_rectangle")
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
WORD = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)*")      # "Quarta-feira" is one word
UNIT = re.compile(r"\s?([kKM][^\s\d]*)")        # of a rate: "Mb/s", "KB/s", "M"
NICE_SCALES = (1.0, 1e3, 1e-3, 1024.0, 1 / 1024, 1 / 1048576, 8.0, 0.125, 125.0, 1 / 125, 1e6 / 8 / 1024,
               1e6 / 8 / 1048576, 100.0, 0.01, 1 / 60, 1 / 3600, 1 / 86400, 1e-6, 1e6)
MAX_NUMBERS = imgdat.MAX_NUMBERS        # the largest values measured working on the panel
MAX_WIDGETS = imgdat.MAX_WIDGETS
MAX_CHANNELS = imgdat.MAX_CHANNELS

# How a theme is best adapted: settings it is captured with, animation frames.
THEME_OPTIONS = {
    # Side panel: graphs (their numbers live, their lines left out); the process list
    # cannot be live: left out, or (sm_std_processes) a snapshot renewed every N minutes.
    "standard": {"settings": {}, "adjust": "_standard_settings"},
    # What plays is text: it cannot be live. A download and an upload share a line.
    "gkrellm": {"settings": {"gk_show_media": False}, "rate_top": 999.9},
    # Every rate in "K": the fastest one that takes four digits.
    "planet": {"settings": {}, "rate_top": 79.9},
    "old_computer": {"settings": {}},
    # The scene keeps its art; what moves (the castaway, the shark, a bubble) becomes
    # looping sprites of 24 frames, 4 per second. With a story scene (see layout) the
    # theme is put at that moment of the story, speech bubble included.
    # Reactions to the load are speech that changes with the values: they cannot be
    # live, and without their words only an empty bubble would be left.
    "brother_away": {"settings": {"ba_telemetry_reactions": False},
                     "bars": False,         # the castaway reacts to the load: that is art, not a gauge
                     "calm": "_castaway_home",
                     "sprites": {"frames": 24, "dt": 0.25, "max_area": 36000, "budget": 1_300_000}},
    "kojiro": {"settings": {}, "rate_top": 838.0},     # its rates shrink to fit their widget
    # Without media (the panel cannot show titles or covers live) the player's own
    # full-screen telemetry mode, in the chosen skin.
    # The player itself, with or without a song (see _player_settings).
    "big_media_player": {"settings": {"bmp_idle_after": 600, "bmp_preview_demo": False},
                         "adjust": "_player_settings"},
}


FRAC_PARTS = ("frac", "frac_digit")
SEED = 1234

# Themes whose history graphs are left out of the picture (their values stay live):
# the panel cannot draw a moving line. Elsewhere the graphs are part of the art
# (Old Computer's monitors) and stay as drawn.
HISTORY_THEMES = {"standard", "gkrellm"}


class CaptureError(Exception):
    pass


# ---------------------------------------------------------------- recording

class Call:
    __slots__ = ("args", "font", "index", "kwargs", "method", "paint", "size", "target", "tf")

    def __init__(self, index, method, size, args, kwargs, font, target=None):
        self.index, self.method, self.size = index, method, size
        self.args, self.kwargs, self.font = args, kwargs, font
        self.target = target          # id() of the image drawn on
        self.tf = None                # (sx, sy, ox, oy): that image's pixels on the final frame
        self.paint = None             # colour of a text drawn into a mask, then pasted in colour

    def key(self):
        """What a call *is* regardless of the values it draws (used to match renders)."""
        font = getattr(self.font, "path", None)     # not the size: themes shrink text to fit
        if self.method == "text":
            # The shape of the string (letters -> a, digits -> #) and its row keep a
            # label, its value and its unit apart even when they share a font.
            text = self.text if isinstance(self.text, str) else ""
            skeleton = re.sub(r"\d+(?:[.,]\d+)?", "#", WORD.sub("a", text))
            try:
                row = round(float(self.xy[1]) / 3)
            except (TypeError, ValueError, IndexError):
                row = None
            # Only the image height: text drawn on a tile of its own size changes width.
            return ("text", self.size[1], font, self.kwargs.get("anchor"), skeleton, row)
        # Colours are content, not identity: alert colours change with the value.
        return (self.method, self.size)

    def content(self):
        def plain(value):
            if isinstance(value, ImageFont.FreeTypeFont):
                return ("font", value.path, value.size)
            if isinstance(value, Image.Image):
                return ("image", value.size, value.mode)
            return repr(value)
        return (tuple(plain(v) for v in self.args), tuple(sorted((k, plain(v)) for k, v in self.kwargs.items())))

    @property
    def text(self):
        return self.args[1] if self.method == "text" and len(self.args) > 1 else self.kwargs.get("text", "")

    @property
    def xy(self):
        return self.args[0] if self.args else self.kwargs.get("xy")


class SegmentFont:
    """Stands for a theme's seven-segment "font" (Kojiro's ``seven_segment``, the Big
    Media Player's ``seven_seg``), so a segment readout is captured like a text and
    its digits come from the theme's own drawing."""

    path = None

    def __init__(self, size, draw, width=0.52, thick=0.11, thick_min=2.0, gap=0.16, narrow=":.;"):
        self.size = size
        self._draw = draw           # draw(image, xy, text, size, colour, anchor)
        self.width, self.thick, self.thick_min, self.gap, self.narrow = width, thick, thick_min, gap, narrow

    def _advance(self, ch, size=None):
        size = size or self.size
        if ch in self.narrow:
            return max(self.thick_min, size * self.thick) * 2.2
        return size * self.width + size * self.gap

    def getlength(self, text):
        return sum(self._advance(ch) for ch in text)

    def anchor_origin(self, xy, text, anchor):
        """Top-left of the drawing (the segment functions anchor on their own box)."""
        total = self.getlength(text) - (self.size * self.gap if text and text[-1] not in self.narrow else 0)
        x, y = xy
        anchor = anchor or "la"
        if anchor[0] == "m":
            x -= total / 2
        elif anchor[0] == "r":
            x -= total
        if anchor[1] == "m":
            y -= self.size / 2
        elif anchor[1] in ("b", "d"):
            y -= self.size
        return x, y

    def atlas(self, size):
        return self._cells(size, imgdat.GLYPHS,
                           [max(1, math.ceil(self._advance(glyph, size))) for glyph in imgdat.GLYPHS])

    def word_atlas(self, size, words):
        width = math.ceil(max(sum(self._advance(ch, size) for ch in word) for word in words))
        blanks = [""] * (len(imgdat.GLYPHS) - len(words))
        return self._cells(size, words + blanks, [width] * len(imgdat.GLYPHS))

    def _cells(self, size, glyphs, widths):
        import numpy as np
        cells = bytearray()
        for glyph, width in zip(glyphs, widths, strict=True):
            tile = Image.new("RGBA", (width, size + 1), (0, 0, 0, 0))
            if glyph:
                self._draw(tile, (0, 0), glyph, size, (255, 255, 255, 255), "la")
            rgba = np.asarray(tile, dtype=np.float32)
            # Coverage = alpha x brightness: lit segments 255, unlit "ghost" ones faint.
            coverage = rgba[..., 3] * rgba[..., :3].max(axis=2) / 255
            cells += np.clip(coverage, 0, 255).astype(np.uint8).tobytes()
        return imgdat.Atlas(tuple(widths), size + 1, bytes(cells))


class Recorder:
    """Intercepts ImageDraw calls (``plan`` maps a call index to an action) and
    follows where every image ends up (pasted, composited, cropped, resized), so a
    call drawn on a layer can be placed on the final frame."""

    def __init__(self):
        self.calls = []
        self.plan = {}
        self.original = {}
        self.links = {}           # id(child) -> [(id(parent), sx, sy, ox, oy)]
        self.keep = []            # images alive for the whole render (stable ids)
        self.mask_colors = {}     # id(mask) -> colour it was pasted with
        self.seen = {}            # call identity -> occurrences so far in this render
        self.muted = False        # drawing pieces of a planned call: not recorded

    def __enter__(self):
        for name in DRAW_METHODS:
            method = getattr(ImageDraw.ImageDraw, name, None)
            if method is None:
                continue
            self.original[name] = method
            setattr(ImageDraw.ImageDraw, name, self._wrap(name, method))
        self._patch_images()
        self._patch_segments()
        return self

    def __exit__(self, *exc):
        for name, method in self.original.items():
            if name.startswith("segment."):
                module, attr, real = method
                setattr(module, attr, real)
            elif name.startswith("Image."):
                setattr(Image.Image, name[6:], method)
            elif name.startswith("module."):
                setattr(Image, name[7:], method)
            else:
                setattr(ImageDraw.ImageDraw, name, method)

    def _patch_segments(self):
        hooks = []
        try:
            from ...kojiro import draw as kojiro_draw
            hooks.append((kojiro_draw, "seven_segment",
                          lambda real: (lambda img, xy, text, size, colour, anchor="la": real(img, xy, text, size,
                                                                                           colour, anchor)),
                          lambda args, kwargs: (args[0], args[1], args[2], args[3], args[4],
                                                args[5] if len(args) > 5 else kwargs.get("anchor", "la")),
                          {"width": 0.52, "thick": 0.11, "thick_min": 2.0, "gap": 0.16, "narrow": ":.;"}))
        except ImportError:
            pass
        try:
            from ...bigmedia import paint as bmp_paint
            hooks.append((bmp_paint, "seven_seg",
                          lambda real: (lambda img, xy, text, size, colour, anchor="la": real(
                              img, xy, text, size, colour, anchor=anchor, bg=(0, 0, 0))),
                          lambda args, kwargs: (args[0], args[1], args[2], args[3], args[4],
                                                args[6] if len(args) > 6 else kwargs.get("anchor", "la")),
                          {"width": 0.52, "thick": 0.12, "thick_min": 1.5, "gap": 0.18, "narrow": ":."}))
        except ImportError:
            pass
        for module, name, glyphs, unpack, metrics in hooks:
            self._hook_segment(module, name, glyphs, unpack, metrics)

    def _hook_segment(self, module, name, glyphs, unpack, metrics):
        real = getattr(module, name)
        self.original["segment." + module.__name__ + "." + name] = (module, name, real)
        recorder = self
        draw_glyphs = glyphs(real)

        def segment(*args, **kwargs):
            if recorder.muted:
                return real(*args, **kwargs)
            layer, xy, text, size, colour, anchor = unpack(args, kwargs)
            font = SegmentFont(size, draw_glyphs, **metrics)
            call = Call(len(recorder.calls), "text", layer.size, (xy, text), {"fill": colour, "anchor": anchor},
                        font, id(layer))
            recorder.keep.append(layer)
            recorder.calls.append(call)
            key = call.key()
            occurrence = recorder.seen.get(key, 0)
            recorder.seen[key] = occurrence + 1
            action = recorder.plan.get((key, occurrence))
            if action is None:
                return real(*args, **kwargs)
            # Same bookkeeping as for real text: the inner polygons are recorded on a scratch layer.
            scratch = Image.new("RGBA", layer.size, (0, 0, 0, 0))
            total = real(scratch, *args[1:], **kwargs)
            if action != "skip":
                recorder.muted = True
                try:
                    for piece, x, y in action[1]:
                        real(layer, (x, y), piece, size, action[2], **dict(kwargs, anchor="la"))
                finally:
                    recorder.muted = False
            return total
        setattr(module, name, segment)

    def reset(self, plan=None):
        self.calls, self.links, self.keep, self.mask_colors, self.seen = [], {}, [], {}, {}
        self.plan = plan or {}

    # ------------------------------------------------------------ provenance
    def _link(self, child, parent, sx=1.0, sy=1.0, ox=0.0, oy=0.0):
        if not isinstance(child, Image.Image) or not isinstance(parent, Image.Image) or child is parent:
            return
        self.keep.extend((child, parent))
        self.links.setdefault(id(child), []).append((id(parent), sx, sy, ox, oy))

    def _patch_images(self):
        recorder = self
        original = self.original

        def method(name, linker):
            real = getattr(Image.Image, name)
            original["Image." + name] = real

            def wrapper(image, *args, **kwargs):
                result = real(image, *args, **kwargs)
                try:
                    linker(image, result, args, kwargs)
                except Exception:  # noqa: BLE001, S110 - bookkeeping must never break a theme
                    pass
                return result
            setattr(Image.Image, name, wrapper)

        def paste(image, result, args, kwargs):
            source = args[0] if args else kwargs.get("im")
            box = args[1] if len(args) > 1 else kwargs.get("box")
            mask = args[2] if len(args) > 2 else kwargs.get("mask")
            if isinstance(box, Image.Image):
                box, mask = None, box
            x, y = (box[0], box[1]) if box else (0, 0)
            recorder._link(source, image, 1.0, 1.0, x, y)
            recorder._link(mask, image, 1.0, 1.0, x, y)      # paste(colour, box, text_mask)
            if isinstance(mask, Image.Image) and source is not None:
                colour = source
                if isinstance(source, Image.Image):
                    # A solid image pasted through a mask is the same as a colour.
                    extrema = source.convert("RGB").getextrema()
                    colour = tuple(low for low, high in extrema) if all(low == high for low, high in extrema) \
                        else None
                if colour is not None:
                    recorder.mask_colors[id(mask)] = colour   # the colour a text mask is painted with

        def composite(image, result, args, kwargs):
            source = args[0] if args else kwargs.get("im")
            dest = args[1] if len(args) > 1 else kwargs.get("dest", (0, 0))
            src = args[2] if len(args) > 2 else kwargs.get("source", (0, 0))
            recorder._link(source, image, 1.0, 1.0, dest[0] - src[0], dest[1] - src[1])

        def same(image, result, args, kwargs):
            recorder._link(image, result)

        def crop(image, result, args, kwargs):
            box = args[0] if args else kwargs.get("box") or (0, 0, 0, 0)
            recorder._link(image, result, 1.0, 1.0, -box[0], -box[1])

        def resize(image, result, args, kwargs):
            if isinstance(result, Image.Image) and image.size[0] and image.size[1]:
                recorder._link(image, result, result.size[0] / image.size[0], result.size[1] / image.size[1])

        method("paste", paste)
        method("alpha_composite", composite)
        for name in ("copy", "convert", "filter", "point"):
            method(name, same)
        method("crop", crop)
        method("resize", resize)
        method("reduce", resize)

        def function(name):
            real = getattr(Image, name)
            original["module." + name] = real

            def wrapper(*args, **kwargs):
                result = real(*args, **kwargs)
                for source in args[:2]:
                    recorder._link(source, result)
                return result
            setattr(Image, name, wrapper)
        for name in ("alpha_composite", "composite", "blend"):
            function(name)

    def resolve(self, root):
        """Fill ``call.tf`` for every call whose image reaches ``root``."""
        cache = {id(root): (1.0, 1.0, 0.0, 0.0)}

        def find(node, depth=0, seen=()):
            if node in cache:
                return cache[node]
            if depth > 12 or node in seen:
                return None
            for parent, sx, sy, ox, oy in self.links.get(node, ()):
                upper = find(parent, depth + 1, seen + (node,))
                if upper is not None:
                    psx, psy, pox, poy = upper
                    cache[node] = (sx * psx, sy * psy, ox * psx + pox, oy * psy + poy)
                    return cache[node]
            return None
        for call in self.calls:
            call.tf = find(call.target)
            if call.target in self.mask_colors:
                call.paint = self.mask_colors[call.target]

    # ------------------------------------------------------------ drawing
    def _wrap(self, name, method):
        recorder = self

        def wrapper(draw, *args, **kwargs):
            if recorder.muted:
                return method(draw, *args, **kwargs)
            font = kwargs.get("font")
            if name == "text" and font is None and len(args) > 3:
                font = args[3]
            target = getattr(draw, "_image", None)
            if target is not None:
                recorder.keep.append(target)
            call = Call(len(recorder.calls), name, draw.im.size, args, kwargs, font, id(target))
            recorder.calls.append(call)
            # Plans are addressed by (identity, occurrence): the n-th call that looks
            # like this one. Stable even when a theme adds a call somewhere else.
            key = call.key()
            occurrence = recorder.seen.get(key, 0)
            recorder.seen[key] = occurrence + 1
            action = recorder.plan.get((key, occurrence))
            if action is not None and action != "skip" and name != "text":
                action = None
            if action is None:
                return method(draw, *args, **kwargs)
            # Still run the call on a scratch image: calls made inside it (multiline
            # text) are recorded too, so the indices of later calls do not shift.
            scratch = ImageDraw.Draw(Image.new(draw.im.mode if draw.im.mode in ("1", "L", "RGB", "RGBA") else "RGBA",
                                               draw.im.size))
            try:
                method(scratch, *args, **kwargs)
            except Exception:  # noqa: BLE001, S110 - the scratch copy is only for bookkeeping
                pass
            if action == "skip":
                return None
            # ("pieces", [(text, x, y)], fill): draw only the static parts of a text.
            piece_args, piece_kwargs = args[2:], dict(kwargs, anchor="la")
            if piece_args:
                piece_args = (action[2], *piece_args[1:])
            else:
                piece_kwargs["fill"] = action[2]
            for text, x, y in action[1]:
                method(draw, (x, y), text, *piece_args, **piece_kwargs)
            return None
        return wrapper


# ---------------------------------------------------------------- frozen world

class _Frozen:
    def __init__(self):
        self.now = fields.T0
        self.saved = {}

    def install(self):
        frozen = self
        real_datetime, real_date = datetime.datetime, datetime.date

        class FrozenDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                value = frozen.now
                return value if tz is None else value.replace(tzinfo=tz)

            @classmethod
            def today(cls):
                return frozen.now

            @classmethod
            def utcnow(cls):
                return frozen.now - datetime.timedelta(seconds=time.localtime().tm_gmtoff)

        class FrozenDate(real_date):
            @classmethod
            def today(cls):
                return frozen.now.date()

        self.saved = {"datetime": real_datetime, "date": real_date, "time": time.time,
                      "monotonic": time.monotonic, "localtime": time.localtime, "strftime": time.strftime,
                      "gmtime": time.gmtime}
        datetime.datetime, datetime.date = FrozenDateTime, FrozenDate
        time.time = lambda: frozen.now.timestamp()
        time.monotonic = lambda: 1000.0 + (frozen.now - fields.T0).total_seconds()
        localtime, gmtime, strftime = time.localtime, time.gmtime, time.strftime
        time.localtime = lambda secs=None: localtime(frozen.now.timestamp() if secs is None else secs)
        time.gmtime = lambda secs=None: gmtime(frozen.now.timestamp() if secs is None else secs)
        time.strftime = lambda fmt, t=None: strftime(fmt, time.localtime() if t is None else t)
        for name, module in list(sys.modules.items()):
            if not name.startswith("bsmd") or module is None:
                continue
            for attr, value in list(vars(module).items()):
                if value is real_datetime:
                    setattr(module, attr, FrozenDateTime)
                elif value is real_date:
                    setattr(module, attr, FrozenDate)


# ---------------------------------------------------------------- rendering

def _calm(theme_id, settings):
    """Settings with alert colours off: values are captured at their largest and bars
    full, and both must keep their normal colour."""
    calm = dict(settings, std_alert_colors=False, bmp_tele_alert_cpu=999, bmp_tele_alert_temp=999)
    kojiro = settings.get("kojiro")
    if isinstance(kojiro, dict):
        kojiro = json.loads(json.dumps(kojiro))
        for layout_ in (kojiro.get("layouts") or {}).values():
            for widget in layout_ or []:
                if isinstance(widget, dict):
                    widget["alerts"] = False
        calm["kojiro"] = kojiro
    return calm


class Scene:
    def __init__(self, theme_id, settings, stats, absent=None):
        from ... import runtime, telemetry, themes
        self.theme_id = theme_id
        options = THEME_OPTIONS.get(theme_id, {})
        self.settings = dict(settings, theme=theme_id, **options.get("settings", {}))
        if options.get("adjust"):
            self.settings = globals()[options["adjust"]](self.settings)
        self.settings = _calm(theme_id, self.settings)
        self.absent = fields.missing(stats) if absent is None else absent
        fields.set_rate_top(options.get("rate_top"))
        self.base = fields.base_stats(stats, self.absent, fields.chosen_fans(self.settings))
        # The histories the telemetry keeps with its values, like the global ones (see render).
        self.level = 0 if theme_id in HISTORY_THEMES else 20
        self.base["load_history"] = [self.level] * len(self.base.get("load_history") or ())
        for key, names in fields.NESTED_HISTORIES:
            items = self.base.get(key)
            if isinstance(items, list):
                self.base[key] = [self._flat(item, names) for item in items]
            elif isinstance(items, dict):
                self.base[key] = {name: self._flat(item, names) for name, item in items.items()}
        self.telemetry, self.themes, self.runtime = telemetry, themes, runtime
        if theme_id == "gkrellm":
            _live_partitions()
        self.clock = _Frozen()
        self.clock.install()
        self.seed = SEED
        self.last_theme = None
        self.art = None               # the current cover (PIL) when the panel follows songs
        self.story = None             # (story id, seconds) of a Brother Away scene
        self.state_copy = None        # directory of _state_copy, made for one run

    def _flat(self, item, names):
        return dict(item, **{name: [self.level] * len(item[name]) for name in names if item.get(name)})

    def _state_copy(self):
        """A private copy of the themes' saved progress (Brother Away's story), fresh for
        every render: the capture shows the user's story but never changes it."""
        source = self.runtime.state_dir()
        for name in ("brother_away.json",):
            target = os.path.join(self.state_copy, name)
            try:
                shutil.copyfile(os.path.join(source, name), target)
            except OSError:
                try:
                    os.unlink(target)
                except OSError:
                    pass
        return self.state_copy

    def render(self, recorder, changes=None, when=None, plan=None, settings=None):
        stats = dict(self.base)
        stats.update(changes or {})
        # History graphs cannot be live on the panel (it draws numbers, not lines): they
        # are empty in the picture (themes draw nothing for an empty history) and the
        # noise variant moves them, so whatever depends on them is left out, not frozen.
        level = stats.pop(fields.HISTORY_LEVEL, self.level)
        self.clock.now = when or fields.T0
        tele = self.telemetry
        tele.SYSTEM_STATS.clear()
        tele.SYSTEM_STATS.update(stats)
        for name in ("CPU_TEMP_HISTORY", "CPU_USAGE_HISTORY", "CPU_USER_HISTORY", "CPU_SYSTEM_HISTORY",
                     "RAM_USAGE_HISTORY", "GPU_USAGE_HISTORY", "GPU_MEM_HISTORY", "DISK_IO_HISTORY",
                     "NET_RX_HISTORY", "NET_TX_HISTORY"):
            history = getattr(tele, name, None)
            if history is not None:
                history[:] = [level] * len(history)
        random.seed(self.seed)
        _clear_theme_caches()
        recorder.reset(plan)
        ctx = self.runtime.RenderContext(preview=False)
        ctx.state_dir = self._state_copy()    # the user's saved progress, read only
        ctx.media = lambda stats=stats: _media_state(stats, self.art)
        theme = self.themes.create(self.theme_id, ctx)
        if self.theme_id == "brother_away":
            # The moment of the story this scene shows, moving on with the frames.
            story, at = self.story or (None, 0.0)
            offset = (self.clock.now - fields.T0).total_seconds()
            # Only the animation frames move the story on (the clock variant is hours away).
            _seek(theme, self.settings, story, at + (offset if 0 <= offset <= 60 and story else 0.0), self.seed)
        try:
            image = self.themes.render_for_panel(theme, SIZE[0], SIZE[1], dict(settings or self.settings), ctx)
        finally:
            closer = getattr(theme, "close", None)
            if closer:
                closer()
        recorder.resolve(image)
        calls = list(recorder.calls)
        recorder.keep = []
        self.last_theme = theme
        return image.convert("RGB"), calls

    def choose_seed(self, recorder):
        """A random seed giving a representative moment (Brother Away: the castaway at
        home on the island, not away on the raft)."""
        check = THEME_OPTIONS.get(self.theme_id, {}).get("calm")
        if not check or self.story is not None:
            return
        for seed in range(SEED, SEED + 40):
            self.seed = seed
            self.render(recorder)
            if globals()[check](self.last_theme):
                return
        self.seed = SEED


def _match(base, other):
    """Pairs (base index, other index) of calls that are the same drawing operation.

    A block that differs (a bar drawn with more segments, a longer list) is matched
    again on its own, and a call whose identity is unique on both sides of what is
    left is paired too, so a value next to a growing bar is still recognised."""
    base_keys, other_keys = [c.key() for c in base], [c.key() for c in other]
    pairs, unmatched = [], set()

    def walk(i1, i2, j1, j2, depth):
        matcher = difflib.SequenceMatcher(None, base_keys[i1:i2], other_keys[j1:j2], autojunk=False)
        for tag, a1, a2, b1, b2 in matcher.get_opcodes():
            a1, a2, b1, b2 = a1 + i1, a2 + i1, b1 + j1, b2 + j1
            if tag == "equal":
                pairs.extend(zip(range(a1, a2), range(b1, b2), strict=False))
            elif tag == "replace" and depth < 3 and (a2 - a1, b2 - b1) != (i2 - i1, j2 - j1):
                walk(a1, a2, b1, b2, depth + 1)
            else:
                left = {}
                for b in range(b1, b2):
                    left.setdefault(other_keys[b], []).append(b)
                counts = {}
                for a in range(a1, a2):
                    counts[base_keys[a]] = counts.get(base_keys[a], 0) + 1
                for a in range(a1, a2):
                    candidates = left.get(base_keys[a], [])
                    if counts[base_keys[a]] == 1 and len(candidates) == 1:
                        pairs.append((a, candidates[0]))
                    else:
                        unmatched.add(a)
    walk(0, len(base), 0, len(other), 0)
    return pairs, unmatched


def _color(fill):
    if fill is None:
        return (255, 255, 255)
    if isinstance(fill, str):
        return ImageColor.getrgb(fill)[:3]
    if isinstance(fill, int):
        return (fill & 0xFF, (fill >> 8) & 0xFF, (fill >> 16) & 0xFF)
    return tuple(int(v) for v in fill[:3])


def _raw_fill(call):
    fill = call.kwargs.get("fill")
    if fill is None and call.method == "text" and len(call.args) > 2:
        fill = call.args[2]
    return fill


def _fill_of(call):
    return _color(call.paint if call.paint is not None else _raw_fill(call))


def _as_float(token):
    return float(token.replace(",", "."))


def _scale(value, token):
    """The scale that turns ``value`` into the number a theme printed, or None."""
    tolerance = 0.51 * 10 ** -_decimals(token) + 1e-9
    return next((scale for scale in NICE_SCALES if value and abs(value * scale - _as_float(token)) <= tolerance), None)


def _decimals(token):
    match = re.search(r"[.,](\d+)$", token)
    return len(match.group(1)) if match else 0


# ---------------------------------------------------------------- analysis

class Capture:
    def __init__(self, theme_id, settings, stats, absent=None):
        self.scene = Scene(theme_id, settings, stats, absent)
        self.recorder = Recorder()
        self.deps = {}            # base call index -> {source: other call}
        self._without_decimals = {}   # call index -> plan when its decimals are left out
        self.base_calls = []
        self.everyday = {}        # base call index -> the same call with every field at its sample B

    def _everyday_stats(self, sources):
        stats = dict(self.scene.base)
        for name in sources:
            if name in fields.FIELDS:
                stats.update(fields.FIELDS[name][1][1](stats))
        return stats

    def run(self):
        with tempfile.TemporaryDirectory(prefix="bsmd-capture-") as self.scene.state_copy, self.recorder:
            self.scene.render(self.recorder)          # warm up: themes fill caches on their first frame
            self.scene.choose_seed(self.recorder)
            _image, self.base_calls = self.scene.render(self.recorder)
            media = self.scene.base.get("media") or {}
            no_length = media.get("present") and not media.get("length_us")
            sources = {name: (spec[1][1](self.scene.base), None) for name, spec in fields.FIELDS.items()
                       if name not in self.scene.absent and (media.get("present") or not name.startswith("media_"))
                       and not (no_length and name == "media_length")}
            sources["clock"] = ({"boot_time": fields.T1.timestamp() - fields.BOOT0}, fields.T1)
            noise = fields.noise(self.scene.base)
            if self.scene.theme_id not in HISTORY_THEMES:
                # Graphs are part of these themes' art: their histories are not noise.
                noise.pop(fields.HISTORY_LEVEL, None)
                for key, names in fields.NESTED_HISTORIES:
                    moved, kept = noise.get(key), self.scene.base.get(key)
                    if not moved or not kept:
                        continue
                    pairs = zip(moved, kept, strict=False) if isinstance(moved, list) else \
                        ((moved[k], kept[k]) for k in moved if k in kept)
                    for new_item, old_item in pairs:
                        for name in names:
                            if name in old_item:
                                new_item[name] = old_item[name]
            if self.scene.settings.get("std_side_panel") == "processes" and self.scene.theme_id == "standard":
                # The process list is wanted as a snapshot: frozen in the picture, not left out.
                noise.pop("procs", None)
                noise.pop("procs_mem", None)
            sources["noise"] = (noise, None)
            if media.get("present"):
                for name, (setter, *_rest) in fields.STATES.items():
                    sources["state_" + name] = (setter(self.scene.base, 1), None)
            if media.get("present") and self.scene.settings.get("bmp_visualizer") == "spectrum" and fields.SPECTRUM:
                # The visualizer's bars: out of the background, each drawn by a gauge widget.
                sources["noise_spectrum"] = (fields._with_media(self.scene.base, bands=[0.75] * fields.SPECTRUM), None)
            if media.get("present") and not self.scene.settings.get("sm_bmp_track_refresh"):
                # Title, artist and cover cannot follow the songs live: left out.
                sources["noise_track"] = (fields.track_noise(self.scene.base), None)
            self.variants, self.texts = {}, {}
            for name, (changes, when) in sources.items():
                stats_b = dict(self.scene.base)
                stats_b.update(changes)
                _image, calls = self.scene.render(self.recorder, changes, when)
                self.texts[name] = {call.text for call in calls if call.method == "text"}
                pairs, unmatched = _match(self.base_calls, calls)
                for i, j in pairs:
                    if self.base_calls[i].content() != calls[j].content():
                        self.deps.setdefault(i, {})[name] = calls[j]
                for i in unmatched:
                    self.deps.setdefault(i, {})[name] = None
                self.variants[name] = (stats_b, when or fields.T0)
            self.usual = self._everyday_stats(sources)
            _image, calls = self.scene.render(self.recorder, self.usual)
            self.everyday = {i: calls[j] for i, j in _match(self.base_calls, calls)[0]}
            candidates, plan = self._widgets()
            volume = [c[1].box for c in candidates if c[2]["cand"] == "media_volume"]
            candidates.extend(self._photo_bars(plan))
            if media.get("present"):
                candidates.extend(self._state_icons(volume, [c[1].box for c in candidates if c[3] == -1]))
            kept, dropped = self._select(candidates)
            bindings = self._channels(kept)
            # A text whose every value was left out goes away whole (no "ENC  %").
            with_values = {c[3] for c in candidates if c[1] is not None}
            for index in with_values - {c[3] for c in kept}:
                plan[index] = "skip"
            with_decimals = {c[3] for c in kept if c[2].get("part") in FRAC_PARTS}
            for index, action in self._without_decimals.items():
                if index not in with_decimals and plan.get(index) != "skip":
                    plan[index] = action
            background = self._render_planned(plan)
            self._photo_bars(plan, (background, [c[1] for c in kept if isinstance(c[1], imgdat.Bar)], plan))
            frames = self._frames(plan)
            sprites = self._sprites(plan, [c[1].box for c in kept if isinstance(c[1], imgdat.Number)])
        theme = self._theme(background, frames, candidates, kept, bindings, dropped)
        theme[0].sprites = sprites
        problems = theme[0].check()
        if problems:
            raise CaptureError("; ".join(problems))
        return theme

    # ------------------------------------------------------------ widgets
    @staticmethod
    def _frame_point(tf, x, y):
        sx, sy, ox, oy = tf
        return x * sx + ox, y * sy + oy

    def _widgets(self):
        """Candidate widgets (with priority) and the background plan."""
        plan, candidates = {}, []
        for index, sources in sorted(self.deps.items()):
            call = self.base_calls[index]
            dynamic = {name: other for name, other in sources.items()}
            options = THEME_OPTIONS.get(self.scene.theme_id, {})
            animated = options.get("frames", 1) > 1 or bool(options.get("sprites"))
            if call.method != "text" and animated:
                continue                  # an animated scene's art (moves with time, reacts to load): keep it
            if call.method == "text" and "media_volume" in dynamic:
                dynamic.pop("state_media_mute", None)      # muted: the icon says so, the level stays
            if any(name.startswith(("noise", "state_")) for name in dynamic):
                plan[index] = "skip"      # shows data no field covers: never frozen, left out
                continue
            if call.method == "text":
                if animated and all(call.text in self.texts[name] for name in dynamic):
                    continue              # only moved by a value beside it: part of the scene
                action, found = self._text(call, dynamic)
                plan[index] = action
                candidates.extend((*item, index) for item in found)
            elif call.method in RECTS:
                plan[index] = "skip"      # bars are found by photographing them (see _photo_bars)
            else:
                plan[index] = "skip"      # graphs, rings: no panel equivalent
        return candidates, plan

    def _text(self, call, dynamic):
        """Rewrite one dynamic text: keep its static words, extract its numbers."""
        text = call.text if isinstance(call.text, str) else ""
        font = call.font
        if not text or not isinstance(font, (ImageFont.FreeTypeFont, SegmentFont)) or "\n" in text or \
                call.tf is None:
            return "skip", []
        tokens = list(NUMBER.finditer(text))
        words = list(WORD.finditer(text))
        found, cut, full_cut = [], [], []
        for source, other in dynamic.items():
            other_text = other.text if other is not None else None
            if not isinstance(other_text, str):
                return "skip", []
            other_tokens = list(NUMBER.finditer(other_text))
            if len(other_tokens) != len(tokens):
                return "skip", []
            for token, token_b in zip(tokens, other_tokens, strict=False):
                if token.group() == token_b.group():
                    continue
                unit = self._bind_rate(source, text, token, other_text, token_b) \
                    if source in fields.RATE_SOURCES and not isinstance(font, SegmentFont) else None
                binding = unit[0] if unit else self._bind_number(source, token.group(), token_b.group())
                if binding is None:
                    return "skip", []
                found.append((source, token, binding, other, token_b))
                if unit:
                    found.append((source, unit[1], unit[2], other, None))
                    cut.append((token.start(), unit[1].end()))
                    full_cut.append(cut[-1])
                    continue
                full_cut.append(token.span())
                separator = re.search(r"[.,]", token.group())
                if separator:
                    # The decimal separator stays part of the theme's own text (static).
                    split = token.start() + separator.start()
                    cut.extend(((token.start(), split), (split + 1, token.end())))
                else:
                    cut.append(token.span())
            if source == "clock":
                other_words = list(WORD.finditer(other_text))
                if len(other_words) != len(words):
                    return "skip", []
                for position, (word, word_b) in enumerate(zip(words, other_words, strict=False)):
                    if word.group() != word_b.group():
                        binding = self._bind_word(word.group(), call.index, position)
                        if binding is None:
                            return "skip", []
                        found.append((source, word, binding, other, word_b))
                        cut.append(word.span())
                        full_cut.append(word.span())
        if not found:
            return "skip", []
        layout = self._layout(call)
        if layout is None:
            return "skip", []
        la_x, la_y, _tf = layout
        everyday = self.everyday.get(call.index, call)
        fill = _raw_fill(everyday)

        def pieces_for(spans):
            pieces, start = [], 0
            for begin, end in sorted(set(spans)):
                if begin > start and text[start:begin].strip():
                    pieces.append((text[start:begin], la_x + font.getlength(text[:start]), la_y))
                start = max(start, end)
            if text[start:].strip():
                pieces.append((text[start:], la_x + font.getlength(text[:start]), la_y))
            return pieces
        pieces = pieces_for(cut)
        if sorted(set(cut)) != sorted(set(full_cut)):
            # Without room for its decimals the number takes the whole token: no lone separator.
            self._without_decimals[call.index] = ("pieces", pieces_for(full_cut), fill)
        widgets = []
        for source, token, binding, other, token_b in found:
            widgets.extend(self._number_widgets(call, layout, token, binding, other, token_b, source,
                                                _fill_of(everyday)))
        return ("pieces", pieces, fill), widgets

    def _layout(self, call):
        """Left/ascender origin of a text call, in its canvas coordinates."""
        probe = ImageDraw.Draw(Image.new("L", (1, 1)))
        font, text = call.font, call.text
        anchor = call.kwargs.get("anchor") or "la"
        if isinstance(font, SegmentFont):
            x, y = font.anchor_origin(call.xy, text, anchor)
            return x, y, call.tf
        try:
            box = ImageDraw.ImageDraw.textbbox(probe, call.xy, text, font=font, anchor=anchor)
            zero = ImageDraw.ImageDraw.textbbox(probe, (0, 0), text, font=font, anchor="la")
        except (ValueError, TypeError):
            return None
        return box[0] - zero[0], box[1] - zero[1], call.tf

    def _alignment(self, call, other, token, token_b):
        """How the theme places this number when its width changes: 0 left, 1 centre, 2 right
        (measured on the final frame: a text drawn on its own tile moves with the tile)."""
        if other is None or call.tf is None or other.tf is None:
            return 2
        mine, theirs = self._layout(call), self._layout(other)
        if mine is None or theirs is None:
            return 2
        sx_a, _sy, ox_a, _oy = call.tf
        sx_b, _sy_b, ox_b, _oy_b = other.tf
        start_a = (mine[0] + call.font.getlength(call.text[:token.start()])) * sx_a + ox_a
        start_b = (theirs[0] + other.font.getlength(other.text[:token_b.start()])) * sx_b + ox_b
        end_a = start_a + call.font.getlength(token.group()) * sx_a
        end_b = start_b + other.font.getlength(token_b.group()) * sx_b
        if abs(start_a - start_b) < 1.5:
            return 0
        if abs(end_a - end_b) < 1.5:
            return 2
        return 1

    def _bind_number(self, source, token_a, token_b):
        value_a, value_b = _as_float(token_a), _as_float(token_b)
        stats_a, when_a = self.scene.base, fields.T0
        stats_b, when_b = self.variants_for(source)
        names = fields.CLOCK_CANDIDATES if source == "clock" else fields.FIELDS[source][2]
        if source == "clock":
            names = tuple(names) + ("uptime_hours", "uptime_minutes")
        decimals = _decimals(token_a)
        tolerance = 0.51 * 10 ** -decimals + 1e-9
        for name in names:
            cand_a = fields.candidate_value(name, stats_a, when_a.timestamp())
            cand_b = fields.candidate_value(name, stats_b, when_b.timestamp())
            if cand_a == 0:
                if value_a == 0 and abs(cand_b - value_b) <= tolerance:
                    return {"cand": name, "scale": 1.0, "decimals": decimals}
                continue
            # The scale from the larger value: "3" for 2.66 % would look like x1.13.
            ratio = value_b / cand_b if cand_b and abs(cand_b) > abs(cand_a) else value_a / cand_a
            for scale in NICE_SCALES:
                if ratio and abs(ratio / scale - 1) > 0.06:
                    continue
                if abs(cand_a * scale - value_a) <= tolerance and abs(cand_b * scale - value_b) <= tolerance:
                    integer_a = token_a.split(".")[0].split(",")[0]
                    padded = len(integer_a) > len(str(int(cand_a * scale))) or \
                        len(token_b.split(".")[0].split(",")[0]) > len(str(int(cand_b * scale)))
                    padded = padded or (name in TWO_DIGITS and len(integer_a) == 2)
                    return {"cand": name, "scale": scale, "decimals": decimals, "padded": padded}
        return None

    def _bind_rate(self, source, text_a, token_a, text_b, token_b):
        """``(number binding, unit in text_a, unit binding)`` of a rate whose unit follows
        its value ("940 Mb/s", "870 kb/s"); None when the theme keeps one large unit."""
        unit_a, unit_b = UNIT.match(text_a, token_a.end()), UNIT.match(text_b, token_b.end())
        if unit_a is None or unit_b is None or unit_b.group(1)[0] not in "kK":
            return None
        small, large = unit_b.group(1), unit_a.group(1)
        stats_b, _when = self.variants_for(source)
        for name in fields.FIELDS[source][2]:
            low = _scale(fields.candidate_value(name, stats_b), token_b.group())
            if low is None:
                continue
            if small == large:
                # A theme that writes every rate in the small unit: the large one in its letters.
                large = "M" + small[1:]
                high = low / (1000 if low in (1000.0, 125.0) else 1024)
            else:
                high = _scale(fields.candidate_value(name, self.scene.base), token_a.group())
            if high is None:
                return None
            binding = {"cand": name, "scales": [low, high]}
            return dict(binding, part="rate"), unit_a, dict(binding, part="unit", words=[small, large])
        return None

    def variants_for(self, source):
        return self.variants.get(source, (self.scene.base, fields.T0))

    def _bind_word(self, word, call_index, position):
        """A weekday, a month name, AM or PM: read the word at the same place for every day of
        the week / every month / both halves of the day (the theme's own spelling and language)."""
        cache = self.__dict__.setdefault("_word_cache", {})
        for cand, dates in (
                ("weekday", [fields.T0 + datetime.timedelta(days=d) for d in range(7)]),
                ("month0", [fields.T0.replace(month=m, day=8) for m in range(1, 13)]),
                ("ampm", [fields.T0.replace(hour=h) for h in (9, 21)])):
            key = (call_index, position, cand)
            if key not in cache:
                cache[key] = self._words_at(call_index, position, dates)
            order = fields.CANDIDATES[cand]
            words = [None] * len(dates)
            for when, name in zip(dates, cache[key], strict=False):
                words[order(None, None, when)] = name
            if words[order(None, None, fields.T0)] == word and len(set(words)) == len(words):
                return {"cand": cand, "scale": 1.0, "part": "word", "words": words}
        return None

    def _words_at(self, call_index, position, dates):
        names = []
        for when in dates:
            _image, calls = self.scene.render(self.recorder, when=when)
            pairs, _unmatched = _match(self.base_calls, calls)
            other = next((calls[j] for i, j in pairs if i == call_index), None)
            words = WORD.findall(other.text) if other is not None and isinstance(other.text, str) else []
            if len(words) <= position:
                return []
            names.append(words[position])
        return names

    def _number_widgets(self, call, layout, token, binding, other, token_b, source, color):
        la_x, la_y, tf = layout
        font = call.font
        sx, sy = tf[0], tf[1]
        size = max(6, round(font.size * sy))
        priority = fields.CLOCK_PRIORITY if source == "clock" else fields.FIELDS[source][0]
        start = la_x + font.getlength(call.text[:token.start()])
        x0, y0 = self._frame_point(tf, start, la_y)
        if binding.get("part") == "unit":
            words = binding.pop("words")
            x0 += font.getlength(token.group()[:token.start(1) - token.start()]) * sx
            atlas = _word_atlas(font, size, words)
            box = (round(x0), round(y0), min(atlas.widths[0], SIZE[0] - round(x0)), atlas.height)
            return [(priority, imgdat.Number(0, box, color, atlas, 0), dict(binding))]
        if binding.get("part") == "word":
            words = binding["words"]
            if len(words) <= 10:
                atlas = _word_atlas(font, size, words)
                box = (round(x0), round(y0), atlas.widths[0], atlas.height)
                return [(priority, imgdat.Number(0, box, color, atlas, 0), dict(binding))]
            # A number widget reaches cells 0..9 only: split the list in chunks of
            # nine words plus a blank cell 9, drawn in overlapping widgets (the
            # panel composites them, a blank one does not erase the other).
            result = []
            width = max(math.ceil(font.getlength(w)) for w in words) + 1
            for first in range(0, len(words), 9):
                chunk = words[first:first + 9] + [""] * (10 - len(words[first:first + 9]))
                atlas = _word_atlas(font, size, chunk, width=round(width * sx) + 1)
                box = (round(x0), round(y0), atlas.widths[0], atlas.height)
                result.append((priority, imgdat.Number(0, box, color, atlas, 0),
                               dict(binding, part="word_chunk", first=first, words=None)))
            return result
        atlas = font.atlas(size) if isinstance(font, SegmentFont) else _digit_atlas(font.path, size)
        digit_w = atlas.widths[0]
        text = token.group()
        decimals = binding.get("decimals", 0)
        integer = re.split(r"[.,]", text)[0]
        end_int = x0 + font.getlength(integer) * sx
        result = []
        if binding.get("padded") and len(integer) == 2:
            for offset, part in ((0, "tens"), (1, "ones")):
                box = (round(x0 + offset * digit_w), round(y0), digit_w, atlas.height)
                number = imgdat.Number(0, box, color, atlas, 0)
                if binding.get("cand") in COMPACT_LEADING:
                    # When the panel runs short: the hours / minutes before a ":" as one
                    # right-aligned widget ("4:05" instead of "04:05"), one channel not two.
                    number.compact = (round(x0), round(y0), digit_w * 2, atlas.height) if part == "tens" else None
                result.append((priority, number, dict(binding, part=part)))
        else:
            rate = binding.get("part") == "rate"
            # The text is laid out for its largest value: a number followed by a sign or a
            # unit leans on it, one alone keeps the side the theme aligns.
            align = 2 if decimals or rate or call.text[token.end():].strip() else \
                self._alignment(call, other, token, token_b)
            if align == 1 and call.text[:token.start()].strip():
                align = 0
            digits = fields.RATE_DIGITS if source in fields.RATE_SOURCES else \
                2 if binding["cand"] in COMPACT_LEADING else len(integer)
            end = x0 + font.getlength(text) * sx if rate else end_int
            width = digit_w * digits
            left = {0: x0, 1: (x0 + end) / 2 - width / 2, 2: end - width}[align]
            left = max(0, left)
            box = (round(left), round(y0), min(round(width), SIZE[0] - round(left)), atlas.height)
            number = imgdat.Number(0, box, color, atlas, align)
            if decimals:
                # Where the integer ends if its decimals are left out (the whole token).
                number.shift = round((x0 + font.getlength(text) * sx) - end_int)
            part = binding.get("part") or ("int" if decimals else "whole")
            result.append((priority, number, dict(binding, part=part, max=10 ** digits - 1)))
        if decimals:
            separator = text[len(integer)]
            sep_x = end_int
            frac_x = sep_x + font.getlength(separator) * sx
            # Decimals are the first thing left out when the panel runs short.
            if decimals == 1:
                box = (round(frac_x), round(y0), digit_w, atlas.height)
                result.append((priority + 100, imgdat.Number(0, box, color, atlas, 0), dict(binding, part="frac")))
            else:
                # The panel does not pad: "64.09" drawn as one number would read "64.9".
                # One widget per decimal digit keeps the zero.
                for digit in range(decimals):
                    box = (round(frac_x + digit * digit_w), round(y0), digit_w, atlas.height)
                    result.append((priority + 100, imgdat.Number(0, box, color, atlas, 0),
                                   dict(binding, part="frac_digit", digit=digit)))
        return result

    # ------------------------------------------------------------ frames
    def _photo_bars(self, plan, refresh=None):
        """Bars, found and drawn by the theme itself: each percentage field is set to
        0, 50 and 100 % (values cut out, alert colours off); what changes is a bar if
        it fills from the left. The panel then shows the theme's own empty and full
        bar pictures (image bars, measured on hardware), so segmented, gradient and
        rounded bars look exactly as on a graphic display."""
        import numpy as np
        found = []
        if THEME_OPTIONS.get(self.scene.theme_id, {}).get("bars", True) is False:
            return found
        calm = _calm(self.scene.theme_id, self.scene.settings)
        # No text at all (a text on a tile sized by its value would move and look like a
        # bar); every shape left in place (fills are drawn with rectangles, lines, arcs;
        # a gauge's needle photographed at each level moves with it).
        plan = {call.index: "skip" for call in self.base_calls if call.method == "text"}
        if refresh is not None:
            # The final background's words (where the theme leaves them) are copied onto
            # both pictures of a bar they sit on, so "26% 12.3/46.4G" stays on its bar.
            background, plain, final_plan = refresh
            final = np.asarray(background, dtype=np.int16)
            # Only the words: the final background against the same plan without any text.
            no_text = dict(final_plan)
            no_text.update({call.index: "skip" for call in self.base_calls if call.method == "text"})
            words = np.abs(final - np.asarray(self._render_planned(no_text), dtype=np.int16)).sum(axis=2) > 30
            for bar in plain:
                x, y, w, h = bar.box
                for attr in ("bg_image", "fg_image"):
                    picture = np.asarray(getattr(bar, attr), dtype=np.int16).copy()
                    region = words[y:y + h, x:x + w]
                    picture[region] = final[y:y + h, x:x + w][region]
                    setattr(bar, attr, Image.fromarray(picture.astype("uint8"), "RGB"))
            return []
        media_present = (self.scene.base.get("media") or {}).get("present")
        spectrum = media_present and self.scene.settings.get("bmp_visualizer") == "spectrum"
        for name, (setter, cand) in fields.PERCENT.items():
            if (name.startswith("media_") and not media_present) or (name.startswith("band") and not spectrum) or \
                    name in self.scene.absent:
                continue
            if name == "media_position" and not (self.scene.base.get("media") or {}).get("length_us"):
                continue                # a stream without a length has no progress bar
            shots = {pct: np.asarray(self._render_planned(plan, changes=setter(self.scene.base, pct), settings=calm),
                                     dtype=np.int16) for pct in (0, 25, 50, 75, 98, 100)}
            changed = np.abs(shots[100] - shots[0]).sum(axis=2) > 24
            boxes = _boxes(changed)
            boxes = [b for b in boxes if not any(o != b and o[0] <= b[0] and o[1] <= b[1] and o[2] >= b[2] and
                                                 o[3] >= b[3] for o in boxes)]
            for x0, y0, x1, y1 in boxes:
                w, h = x1 - x0, y1 - y0
                if h < 3 and any(b[3] - b[1] > h and b[0] < x1 and x0 < b[2] and b[1] - 3 <= y1 and y0 <= b[3] + 3
                                 for b in boxes):
                    continue                # the rim of the bar beside it
                if min(w, h) < 3 and w < 24:
                    continue                # a line of one or two pixels is a bar when it is long
                # Bars, and semicircle gauges: revealed left to right, an arc fills almost
                # exactly like the theme draws it (the test below keeps only those).
                # How far the fill reaches (fraction of the width) at 25/50/75 %: a straight
                # bar gives 0.25/0.5/0.75, a gauge arc another curve the panel follows.
                reach = [0.0]
                for pct in (25, 50, 75):
                    cols = np.nonzero((np.abs(shots[pct] - shots[0]).sum(axis=2)[y0:y1, x0:x1] > 24).any(axis=0))[0]
                    reach.append(float((cols[-1] + 1) / w) if len(cols) else 0.0)
                reach.append(1.0)
                gauge = self._level_gauge(name, cand, plan, calm, (x0, y0, x1, y1), shots, reach)
                if gauge is not None:
                    found.append(gauge)
                    continue
                if w < 12 or reach[1] > 0.6 or not reach[3] or \
                        any(b < a - 0.02 for a, b in zip(reach, reach[1:], strict=False)):
                    continue                # too narrow, grows upwards, only jumps at the end, or goes back
                # At 50 % the theme must look like "full up to the reach, empty after it".
                cut = max(1, round(reach[2] * w))
                composite = shots[0][y0:y1, x0:x1].copy()
                composite[:, :cut] = shots[100][y0:y1, x0:x1][:, :cut]
                half = shots[50][y0:y1, x0:x1]
                changed_px = (np.abs(shots[100] - shots[0]).sum(axis=2)[y0:y1, x0:x1] > 24).sum()
                wrong = np.abs(half - composite).sum(axis=2) > 48
                # A slider knob sits at the end of the fill: ignore a band around it.
                knob = max(4, min(h * 2, w // 10))
                wrong[:, max(0, cut - knob):cut + knob] = False
                wrong_px = wrong.sum()
                if not changed_px or wrong_px > 0.25 * changed_px:
                    continue                # not something that fills from the left
                # Some themes still turn a bar red at 100 %: full is then the picture at 98 %.
                turned = np.abs(shots[100] - shots[98])[y0:y1, x0:x0 + round(0.9 * w)].sum(axis=2).max() > 24
                full = Image.fromarray(shots[98 if turned else 100][y0:y1, x0:x1].astype("uint8"), "RGB")
                empty = Image.fromarray(shots[0][y0:y1, x0:x1].astype("uint8"), "RGB")
                fg = tuple(int(v) for v in np.asarray(full).reshape(-1, 3).mean(axis=0))
                bg = tuple(int(v) for v in np.asarray(empty).reshape(-1, 3).mean(axis=0))
                bar = imgdat.Bar(0, (int(x0), int(y0), int(w), int(h)), fg, bg, bg, 1, fg_image=full, bg_image=empty)
                bar.field = name
                binding = {"cand": cand, "scale": 1.0, "part": "pct"}
                if any(abs(r - i / 4) > 0.05 for i, r in enumerate(reach)):
                    binding["curve"] = [round(r * 100, 1) for r in reach]      # value 0/25/50/75/100 -> reveal %
                found.append((_gauge_priority(name, h), bar, binding, -1))
        return found

    def _state_icons(self, numbers, gauges):
        """Icons with a few states (mute, play/pause): one widget per colour, glyph cell
        k = the part of the icon in state k drawn in it. The boxes of the volume's
        ``numbers`` and of the ``gauges`` belong to other widgets, although a muted
        volume changes them too."""
        import numpy as np
        found = []
        calm = _calm(self.scene.theme_id, self.scene.settings)
        plan = {call.index: "skip" for call in self.base_calls if call.method == "text"}
        # Nothing that moves at all (no text, no dynamic shape): what an icon is drawn on.
        empty_plan = plan | {i: "skip" for i in self.deps}
        base_shot = np.asarray(self._render_planned(empty_plan, settings=calm), dtype=np.int16)
        for name, (setter, count, cand, places) in fields.STATES.items():
            # A word only this state changes ("MUTE") is an icon too, in every state.
            words = {self.base_calls[i].key() for i, deps in self.deps.items() if deps.keys() == {"state_" + name}}
            shown = {i: action for i, action in plan.items() if self.base_calls[i].key() not in words}
            shots = [np.asarray(self._render_planned(shown, changes=setter(self.scene.base, k), settings=calm),
                                dtype=np.int16) for k in range(count)]
            for shot in shots:
                for x, y, w, h in gauges:
                    shot[y:y + h, x:x + w] = base_shot[y:y + h, x:x + w]
            moving = np.abs(shots[1] - shots[0]).sum(axis=2) > 24
            # Every place the state shows (a button icon, a speaker), largest first.
            boxes = sorted(_boxes(moving, join=4), key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
            boxes = [b for b in boxes if not any(b[0] < x + w and x < b[2] and b[1] < y + h and y < b[3]
                                                 for x, y, w, h in numbers)]
            for x0, y0, x1, y1 in boxes[:places]:
                x0, y0 = max(0, int(x0) - 1), max(0, int(y0) - 1)
                x1, y1 = min(SIZE[0], int(x1) + 1), min(SIZE[1], int(y1) + 1)
                w, h = x1 - x0, y1 - y0
                if min(w, h) < 6 or w * h > 20000:
                    continue
                layers = []                      # [colour, {state: coverage}, depth]
                for state, shot in enumerate(shots):
                    ink = _ink(shot[y0:y1, x0:x1], base_shot[y0:y1, x0:x1])
                    for depth, (colour, coverage) in enumerate(ink):
                        same = next((layer for layer in layers if state not in layer[1] and
                                     sum(abs(a - b) for a, b in zip(layer[0], colour, strict=True)) <= 90), None)
                        if same is None:
                            layers.append([colour, {state: coverage}, depth])
                        else:
                            same[1][state] = coverage
                            same[2] = max(same[2], depth)
                blank = bytes(w * h)
                for colour, coverages, _depth in sorted(layers, key=lambda layer: layer[2]):
                    cells = b"".join(coverages.get(k, blank) for k in range(10))
                    atlas = imgdat.Atlas((w,) * 10 + (1, 1), h, cells + bytes(2 * h))
                    number = imgdat.Number(0, (x0, y0, w, h), colour, atlas, 0)
                    found.append((6.5, number, {"cand": cand, "scale": 1.0, "part": "state"}, -1))
        return found

    LEVELS = tuple(round(k * 100 / 9) for k in range(10))      # 0, 11, 22 ... 100

    def _level_gauge(self, name, cand, plan, calm, box, shots, reach):
        """A gauge, ring or vertical bar (anything that does not fill left to right like a
        bar): drawn by one number widget whose ten glyph cells are the theme's own
        fill photographed at ten levels (cell k = level k), in the fill colour."""
        import numpy as np
        x0, y0, x1, y1 = box
        w, h = x1 - x0, y1 - y0
        linear = all(abs(r - i / 4) <= 0.06 for i, r in enumerate(reach))
        if linear or w * h * 10 > 420_000:
            return None
        setter = fields.PERCENT[name][0]
        # Without this field's shapes (no ghost of the 0 % needle), but with the other
        # gauges as they are in every shot: their glow is not part of this one.
        own = "noise_spectrum" if name.startswith("band") else name
        sources = {own, own.replace("_percent", "_used")}
        bare = dict(plan)
        bare.update({i: "skip" for i, deps in self.deps.items()
                     if sources & set(deps) and self.base_calls[i].method != "text"})
        base = np.asarray(self._render_planned(bare, settings=calm), dtype=np.int16)[y0:y1, x0:x1]
        cells, colours, lit_counts = bytearray(), [], []
        for level in self.LEVELS:
            shot = shots.get(level)
            if shot is None:                  # kept for the other gauges of this field
                shot = shots[level] = np.asarray(self._render_planned(plan, changes=setter(self.scene.base, level),
                                                                      settings=calm), dtype=np.int16)
            crop = shot[y0:y1, x0:x1]
            lit = np.abs(crop - base).sum(axis=2) > 24
            lit_counts.append(int(lit.sum()))
            cells += (lit.astype(np.uint8) * 255).tobytes()
            if lit.any():
                colours.append(crop[lit].reshape(-1, 3))
        # A gauge only ever grows with its value (a figure reacting to the load does not).
        # (from level 1: an empty visualizer may draw a resting shape at 0)
        grows = lit_counts[1:]
        # ...and gradually: something only pushed aside when a number gains a digit
        # (icons in a telemetry strip) changes in two or three steps, not ten.
        gradual = len({round(c / max(1, lit_counts[-1]), 2) for c in grows}) >= 6
        if not colours or not gradual or any(b < a * 0.97 for a, b in zip(grows, grows[1:], strict=False)) or \
                lit_counts[-1] < 20:
            return None
        colour = tuple(int(v) for v in np.median(np.concatenate(colours), axis=0))
        atlas = imgdat.Atlas((w,) * 10 + (1, 1), h, bytes(cells) + bytes(2 * h))
        number = imgdat.Number(0, (int(x0), int(y0), int(w), int(h)), colour, atlas, 0)
        binding = {"cand": cand, "scale": 1.0, "part": "level"}
        priority = _gauge_priority(name, h)
        if name.startswith("band"):
            binding["of"] = fields.SPECTRUM
            priority = 80 + int(name[4:]) * 0.01       # after every value and the telemetry strip
        return (priority, number, binding, -1)

    def _render_planned(self, plan, when=None, changes=None, settings=None):
        """Render with ``plan`` (base call index -> action) addressed by identity and
        occurrence, so a theme whose call list varies cannot misplace it."""
        occurrences, keyed = {}, {}
        for call in self.base_calls:
            key = call.key()
            occurrence = occurrences.get(key, 0)
            occurrences[key] = occurrence + 1
            if call.index in plan:
                keyed[(key, occurrence)] = plan[call.index]
        image, _calls = self.scene.render(self.recorder, changes=changes, when=when, plan=keyed, settings=settings)
        return image

    def _sprites(self, plan, avoid):
        """Looping sprites for the parts of an animated scene that move."""
        import numpy as np
        options = THEME_OPTIONS.get(self.scene.theme_id, {}).get("sprites")
        if not options:
            return []
        count, dt = options["frames"], options["dt"]
        shots = [self._render_planned(plan, when=fields.T0 + datetime.timedelta(seconds=k * dt)) for k in range(count)]
        arrays = [np.asarray(shot, dtype=np.int16) for shot in shots]
        mask = np.zeros(arrays[0].shape[:2], bool)
        for array in arrays[1:]:
            mask |= np.abs(array - arrays[0]).sum(axis=2) > 30
        # Thin shimmering lines (waves on the sea) are not worth a sprite and would join
        # everything into one strip: keep only motion at least 9 px tall.
        solid = mask.copy()
        for d in range(1, 5):
            solid[d:] &= mask[:-d]
            solid[:-d] &= mask[d:]
        grown = solid.copy()
        for d in range(1, 5):
            grown[d:] |= solid[:-d]
            grown[:-d] |= solid[d:]
        mask = grown & mask if grown.any() else mask
        boxes = []
        for x0, y0, x1, y1 in _boxes(mask, join=4):
            x0, y0 = max(0, int(x0) - 2), max(0, int(y0) - 2)
            x1, y1 = min(SIZE[0], int(x1) + 2), min(SIZE[1], int(y1) + 2)
            if (x1 - x0) * (y1 - y0) >= 30:
                boxes.append([x0, y0, x1, y1, int(mask[y0:y1, x0:x1].sum())])

        def overlaps(a, b):
            return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

        def hud(box):
            return any(box[0] < x + w and x < box[2] and box[1] < y + h and y < box[3] for x, y, w, h in avoid)
        # Most motion first (the castaway, a shark); overlapping regions join only when the
        # result still fits, otherwise the weaker one stays still (the sky, the HUD too).
        chosen = []
        for box in sorted(boxes, key=lambda b: b[4], reverse=True):
            if hud(box) or (box[2] - box[0]) * (box[3] - box[1]) > options["max_area"]:
                continue
            clash = [c for c in chosen if overlaps(c, box)]
            if clash:
                union = [min([box[0]] + [c[0] for c in clash]), min([box[1]] + [c[1] for c in clash]),
                         max([box[2]] + [c[2] for c in clash]), max([box[3]] + [c[3] for c in clash])]
                if (union[2] - union[0]) * (union[3] - union[1]) > options["max_area"] or hud(union):
                    continue
                chosen = [c for c in chosen if c not in clash] + [union + [box[4]]]
            else:
                chosen.append(box)
        sprites, spent = [], 0
        for x0, y0, x1, y1, _motion in chosen:
            cost = (x1 - x0) * (y1 - y0) * 2 * count
            if spent + cost > options["budget"]:
                continue
            sprites.append(imgdat.Sprite((x0, y0, x1 - x0, y1 - y0), [s.crop((x0, y0, x1, y1)) for s in shots],
                                         round(dt * 1000)))
            spent += cost
        return sprites

    def _frames(self, plan):
        options = THEME_OPTIONS.get(self.scene.theme_id, {})
        count = options.get("frames", 1)
        frames = []
        for step in range(1, count):
            when = fields.T0 + datetime.timedelta(seconds=step * options.get("frame_dt", 0.5))
            frames.append(self._render_planned(plan, when))
        return frames

    # ------------------------------------------------------------ assembly
    def _select(self, candidates):
        """The first choice with the most values in its texts, the most important ones among
        equals: as the theme draws them, then without the decimals of 10 and more, then with
        "4:05" for "04:05", then both."""
        best, most = None, (-1, 0)
        for items in (candidates, _compacted(candidates)):
            for large_from in (100, 10):
                chosen = self._select_once(items, large_from)
                live = {}
                for priority, _widget, binding, index in chosen[0]:
                    if index >= 0:
                        live[binding["cand"]] = min(priority, live.get(binding["cand"], priority))
                score = (len(live), -sum(live.values()))
                if score > most:
                    best, most = chosen, score
                if not chosen[1]:
                    return chosen
        return best

    def _select_once(self, candidates, large_from=100):
        """Widgets that fit the firmware budget, most important first, and how many do not.
        Changes nothing in them: the choices compared in :meth:`_select` share the widgets.

        The values of one text go in together or not at all (a text with a value
        missing would show "%  /46.4G"); its decimals are the first thing dropped."""
        channels, kept = set(), []
        counts = {"numbers": 0, "bars": 0}
        dropped = 0
        groups = {}
        for item in (c for c in candidates if c[1] is not None):
            group = item[3] if item[3] >= 0 else ("bar", id(item[1]))
            groups.setdefault(group, []).append(item)

        def fits(items):
            numbers = sum(isinstance(i[1], imgdat.Number) for i in items)
            bars = len(items) - numbers
            new = {_channel_key(i[2]) for i in items} - channels
            return (counts["numbers"] + numbers <= MAX_NUMBERS and
                    counts["numbers"] + counts["bars"] + numbers + bars <= MAX_WIDGETS and
                    len(channels) + len(new) <= MAX_CHANNELS)

        # A text repeating values already live elsewhere (a second clock) comes after
        # every text showing something not on screen yet: same priority order inside.
        ordered = sorted(groups.items(), key=lambda g: min(i[0] for i in g[1]))
        first, repeats, shown = [], [], set()
        for group in ordered:
            keys = {_channel_key(i[2]) for i in group[1]}
            (repeats if keys and keys <= shown else first).append(group)
            shown |= keys
        # Among repeats the cheapest first: three values in one widget each are worth
        # more than a second clock of five.
        repeats.sort(key=lambda g: (len(g[1]), min(i[0] for i in g[1])))
        def keep(chosen):
            for item in chosen:
                channels.add(_channel_key(item[2]))
                counts["numbers" if isinstance(item[1], imgdat.Number) else "bars"] += 1
                kept.append(item)

        # Decimals of large values come last: every value first, then those decimals while
        # room is left ("200M" and the GPU load beat "200.0M" without it). Small values
        # keep theirs: "0.3 Mb/s" must never become "0 Mb/s".
        usual = getattr(self, "usual", None) or self.scene.base

        def magnitude(item):
            try:
                name = item[2]["cand"]
                value = fields.TYPICAL.get(name)
                if value is None:
                    value = fields.candidate_value(name, usual)
                return abs(value * item[2].get("scale", 1.0))
            except (KeyError, TypeError, ValueError):
                return None

        def large(item):
            value = magnitude(item)
            return value is not None and value >= large_from

        def small(item):
            value = magnitude(item)
            return value is not None and value < 10

        decimals = []
        for _group, items in first + repeats:
            chosen = [i for i in items if i[2].get("part") not in FRAC_PARTS or not large(i)] or items
            if not fits(chosen):
                # Short of room: one decimal digit of each value ("1.1" for 1.18), then none.
                first_digit = [i for i in chosen if i[2].get("part") != "frac_digit" or i[2].get("digit", 0) == 0]
                if first_digit != chosen and fits(first_digit):
                    chosen = first_digit
            if not fits(chosen) and not any(i[2].get("part") in FRAC_PARTS and small(i) for i in items):
                # Without its decimals, rounded ("1047M"); never a small value ("3.6 GHz"
                # would read "4 GHz"): that one goes out whole instead.
                chosen = [i for i in items if i[2].get("part") not in FRAC_PARTS]
            if not chosen or not fits(chosen):
                dropped += len(items)
                continue
            keep(chosen)
            rest = [i for i in items if i not in chosen]
            if rest:
                decimals.append(rest)
        for rest in decimals:                           # all the decimals of a value, or none
            if fits(rest):
                keep(rest)
            else:
                dropped += len(rest)
        return kept, dropped

    @staticmethod
    def _channels(kept):
        """Gives each kept widget its channel, one for equal values. Returns ``{channel: binding}``."""
        with_decimals = {c[3] for c in kept if c[2].get("part") in FRAC_PARTS}
        # An integer beside its decimals somewhere is the same number everywhere, not rounded.
        cut = {_channel_key(c[2]) for c in kept if c[3] in with_decimals}
        channels, bindings = {}, {}
        for _priority, widget, binding, index in kept:
            key = _channel_key(binding)
            if binding.get("part") == "int" and index not in with_decimals:
                # Without its decimals it takes the whole token's place.
                x, y, w, h = widget.box
                widget.box = (min(x + getattr(widget, "shift", 0), SIZE[0] - w), y, w, h)
                if key not in cut:
                    binding["part"] = "whole"
            widget.channel = channels.setdefault(key, len(channels) + 1)
            shared = bindings.setdefault(widget.channel, binding)
            if "max" in binding:                  # one value in two texts: what the shorter one can show
                shared["max"] = min(binding["max"], shared.get("max", binding["max"]))
        return bindings

    def _theme(self, background, frames, candidates, kept, bindings, dropped):
        # Gauges (level widgets) first: the numbers printed on them are drawn on top.
        numbers = [c[1] for c in kept if isinstance(c[1], imgdat.Number) and c[2].get("part") in ("level", "state")] + \
                  [c[1] for c in kept if isinstance(c[1], imgdat.Number) and c[2].get("part") not in ("level", "state")]
        bars = [c[1] for c in kept if isinstance(c[1], imgdat.Bar)]
        theme = imgdat.Theme(SIZE, background, numbers, bars, frames=frames,
                             frame_delay_ms=THEME_OPTIONS.get(self.scene.theme_id, {}).get("frame_delay_ms", 0))
        problems = theme.check()
        if problems:
            raise CaptureError("; ".join(problems))
        return theme, {str(k): v for k, v in bindings.items()}, dropped


PERCENT_CANDIDATES = {"cpu_percent", "ram_percent", "swap_percent", "disk_percent", "gpu_percent", "gpu_mem_percent"}


def _channel_key(binding):
    """Bindings that always give the same integer share one channel: a percentage
    printed as text and the bar drawn for it (the panel has 26 channels)."""
    if binding.get("cand") in PERCENT_CANDIDATES and binding.get("part", "whole") in ("whole", "pct") and \
            abs(binding.get("scale", 1.0) - 1.0) < 0.02 and not binding.get("decimals") and "curve" not in binding:
        return ("percent", binding["cand"])
    return repr(sorted((k, repr(v)) for k, v in binding.items() if k != "max"))


def _gauge_priority(name, height):
    """Right after its number; a thin line under a graph matters less than any number."""
    return fields.FIELDS.get(name, (8,))[0] + (50.5 if height < 3 else 0.5)


def _ink(shot, base):
    """``shot`` as one or two flat colours laid over ``base``: ``(colour, 8-bit coverage)`` of each, so
    that an antialiased icon keeps its edges in a widget of one colour."""
    import numpy as np
    canvas, first, result = base.astype(np.float32), 0, []
    for layer in range(2):
        missing = shot - canvas
        distance = np.abs(missing).sum(axis=2)
        lit = distance > (120 if layer else 24)       # what is left of soft edges is not a colour
        if lit.sum() <= 0.02 * first or not lit.any():
            break
        first = first or lit.sum()
        solid = distance >= np.percentile(distance[lit], 75)
        colour = np.median(shot[solid], axis=0)
        span = colour - canvas
        coverage = np.clip((missing * span).sum(axis=2) / np.maximum((span ** 2).sum(axis=2), 1.0), 0.0, 1.0) * lit
        canvas = canvas + span * coverage[..., None]
        result.append((tuple(int(v) for v in colour), (coverage * 255).round().astype(np.uint8).tobytes()))
    return result


def _boxes(mask, join=6):
    """Bounding boxes of the regions of a boolean mask (gaps up to ``join`` px bridged,
    so a segmented bar is one region)."""
    import numpy as np
    height, width = mask.shape
    grown = mask.copy()
    for shift in range(1, join + 1):
        grown[:, shift:] |= mask[:, :-shift]
        grown[:, :-shift] |= mask[:, shift:]
    seen = np.zeros_like(grown)
    boxes = []
    for y, x in zip(*np.nonzero(grown), strict=False):
        if seen[y, x]:
            continue
        stack, x0, y0, x1, y1 = [(y, x)], x, y, x, y
        seen[y, x] = True
        while stack:
            cy, cx = stack.pop()
            x0, y0, x1, y1 = min(x0, cx), min(y0, cy), max(x1, cx), max(y1, cy)
            for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= ny < height and 0 <= nx < width and grown[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        # Shrink back to the real pixels (the bridging widened the region sideways).
        region = mask[y0:y1 + 1, x0:x1 + 1]
        cols = np.nonzero(region.any(axis=0))[0]
        rows = np.nonzero(region.any(axis=1))[0]
        if len(cols) and len(rows):
            boxes.append((x0 + cols[0], y0 + rows[0], x0 + cols[-1] + 1, y0 + rows[-1] + 1))
    return boxes


# Zero-padded wherever a theme writes them in two digits ("09:05").
TWO_DIGITS = ("minute", "second", "uptime_hours_mod", "uptime_minutes", "media_sec", "media_left_sec", "media_len_sec")
# Two digits before a ":".
COMPACT_LEADING = ("hour", "hour12", "media_min", "media_len_min", "media_left_min", "uptime_hours_mod")


def _compacted(candidates):
    """``candidates`` with each leading "tens + ones" pair as one right-aligned widget."""
    out = []
    for item in candidates:
        widget = item[1]
        mark = getattr(widget, "compact", False)
        if mark is False:
            out.append(item)
        elif mark is not None:
            number = imgdat.Number(0, mark, widget.color, widget.atlas, 2)
            out.append((item[0], number, dict(item[2], part="whole", padded=False), item[3]))
    return out


def _player_settings(settings):
    """The panel cannot alternate by itself: a telemetry strip that is not hidden is
    always shown; an idle screen that hands over to another theme stays the player."""
    adjusted = dict(settings)
    if adjusted.get("bmp_tele_mode", "auto") != "hidden":
        adjusted["bmp_tele_mode"] = "always"
    if adjusted.get("bmp_idle_mode") == "theme":
        adjusted["bmp_idle_mode"] = "screen"
    adjusted["bmp_panel"] = True
    return adjusted


def _media_state(stats, art=None):
    """What the Big Media Player sees during a capture: one player with the track in
    ``stats["media"]`` (no player at all when nothing plays)."""
    from ...media import hub, model
    media = stats.get("media") if isinstance(stats.get("media"), dict) else {}
    now = time.monotonic()
    if not media.get("present"):
        # The agent is there, nothing plays: the player says so (not "agent not running").
        empty = {"players": [], "active": None, "volume": model.clean_volume({"available": True, "percent": 50,
                                                                              "muted": False, "output": "",
                                                                              "backend": "pulse"}),
                 "agent": model.clean_agent({}), "sent_mono": now}
        return hub.MediaState(empty, connected=True)
    art_id = "capturecover" if art is not None and media.get("art") else None     # ids are alphanumeric
    player = model.clean_player({
        "bus": "org.mpris.MediaPlayer2.capture", "identity": media.get("identity") or "Player", "desktop": "",
        "status": media.get("status") or "Playing", "title": media.get("title") or "", "artist": media.get("artist")
        or "", "album": media.get("album") or "", "description": "", "url": "", "track_id": "/capture/1",
        "art": art_id, "art_state": "ok" if art_id else "none", "length_us": media.get("length_us"),
        "position_us": media.get("position_us"), "position_mono": now, "rate": 0.0,
        "can": {key: True for key in model.CAPS}, "volume": None, "loop": "None", "shuffle": False,
        "last_active_mono": now})
    snapshot = {"players": [player], "active": player["bus"],
                "volume": model.clean_volume({"available": True, "percent": media.get("volume") or 0,
                                              "muted": bool(media.get("muted")), "output": "", "backend": "pulse"}),
                "agent": model.clean_agent({}), "sent_mono": now}
    bands = media.get("bands")
    spectrum = {"bands": list(bands), "mono": now} if bands else None
    return hub.MediaState(snapshot, {art_id: art} if art_id else {}, spectrum, connected=True)


def _live_partitions():
    """GKrellM reads its disks by itself: the panel keeps those the telemetry follows (the
    mounts on the disk of "/"), with its numbers. Another one would stay as it was today."""
    from ... import gkrellm, telemetry
    found = gkrellm.partitions()
    root = next((sizes for mount, *sizes in found if mount == "/"), None)
    mounts = [mount for mount, *sizes in found if sizes == root]

    def partitions():
        stats = telemetry.SYSTEM_STATS
        sizes = (stats["disk_percent"], stats["disk_used_gb"], stats["disk_total_gb"])
        return [(mount, *sizes) for mount in mounts] if stats["disk_total_gb"] else []
    gkrellm.partitions = partitions


def _standard_settings(settings):
    """Standard's side panel on the panel: the process list only as a snapshot
    (sm_std_processes); graphs as chosen (numbers live, lines left out); else none."""
    from .layout import process_minutes
    if process_minutes(settings):
        return dict(settings, std_side_panel="processes")
    if settings.get("std_side_panel") == "graphs":
        return settings
    return dict(settings, std_side_panel="none")


def _seek(theme, settings, story, at, seed):
    """Brother Away at second ``at`` of ``story``, drawing the same random numbers every
    time and at the hour of the capture: the clock moves alone, day never turns to night."""
    theme.rng.seed(seed)
    theme.debug_seek(at, story=story, hour=fields.T0.hour + fields.T0.minute / 60
                     if settings.get("ba_day_night", True) else None)


def _castaway_home(theme):
    """Brother Away: the castaway standing on the island."""
    hero = getattr(theme, "hero", None)
    world = getattr(theme, "world", None)
    if hero is None or world is None:
        return True
    lay = world.layout
    x = getattr(hero, "x", None)
    return x is not None and lay.walk_min <= x <= lay.walk_max and not getattr(hero, "hidden", False)


# Caches of *resources* (font files and objects, rasterized icons and logos, fixed
# data): what they return is still drawn by the caller, so the recorder sees it
# either way. Clearing them only respawned fc-match and rsvg-convert for every
# render: ~2500 processes and 25 of the 43 s of a Big Media Player capture.
KEEP_CACHES = {
    "bsmd.themes": {"ui_font"},
    "bsmd.kojiro.draw": {"font_file", "font"},
    "bsmd.kojiro.assets": {"os_release", "_distro_info", "load_logo"},
    "bsmd.kojiro.wallpaper": {"_user_image"},
    "bsmd.legacy_themes": {"_cached_truetype", "ICON_CACHE", "_LOGO_CACHE"},
}


def _clear_theme_caches():
    """Themes cache rendered text and layers; a cache hit draws nothing, which the
    recorder cannot see. Every capture render starts from empty caches (resource
    caches, see KEEP_CACHES, are kept)."""
    import collections
    import functools
    for name, module in list(sys.modules.items()):
        if not name.startswith("bsmd.") or name.startswith("bsmd.displays.smartmonitor") or module is None:
            continue
        keep = KEEP_CACHES.get(name, ())
        for attr, value in list(vars(module).items()):
            if attr in keep:
                continue
            if isinstance(value, (dict, collections.OrderedDict)) and "CACHE" in attr.upper():
                value.clear()
            elif isinstance(value, functools._lru_cache_wrapper):
                value.cache_clear()


_ATLASES = {}


def _digit_atlas(path, size):
    key = ("digits", path, size)
    if key not in _ATLASES:
        font = ImageFont.truetype(path, size)
        ascent, descent = font.getmetrics()
        height = ascent + descent
        widths = [max(1, math.ceil(font.getlength(g))) for g in imgdat.GLYPHS]
        width = max(widths[:10])
        widths = [width] * 10 + widths[10:]
        data = bytearray()
        for glyph, cell_w in zip(imgdat.GLYPHS, widths, strict=False):
            cell = Image.new("L", (cell_w, height), 0)
            offset = (cell_w - font.getlength(glyph)) / 2 if glyph.isdigit() else 0
            ImageDraw.Draw(cell).text((offset, 0), glyph, font=font, fill=255, anchor="la")
            data += cell.tobytes()
        _ATLASES[key] = imgdat.Atlas(tuple(widths), height, bytes(data))
    return _ATLASES[key]


def _word_atlas(font, size, words, width=None):
    """Cells 0..n-1 hold ``words`` in the theme's font; the rest are blank."""
    if isinstance(font, SegmentFont):
        return font.word_atlas(size, words)
    key = ("words", font.path, size, tuple(words), width)
    if key not in _ATLASES:
        font = ImageFont.truetype(font.path, size)
        ascent, descent = font.getmetrics()
        height = ascent + descent
        width = width or max(math.ceil(font.getlength(w)) for w in words if w) + 1
        data = bytearray()
        for index in range(len(imgdat.GLYPHS)):
            cell = Image.new("L", (width, height), 0)
            if index < len(words):
                ImageDraw.Draw(cell).text((0, 0), words[index], font=font, fill=255, anchor="la")
            data += cell.tobytes()
        _ATLASES[key] = imgdat.Atlas((width,) * len(imgdat.GLYPHS), height, bytes(data))
    return _ATLASES[key]


def story_moments(story, settings, parts=3, limit=90.0):
    """Seconds into a Brother Away story where each line of speech starts (the
    scenes' bubbles), spread over ``parts``; plain moments when nobody speaks."""
    from ... import runtime, themes
    settings = dict(settings, theme="brother_away", **THEME_OPTIONS["brother_away"]["settings"])
    ctx = runtime.RenderContext(preview=True)
    ctx.state_dir = None
    theme = themes.create("brother_away", ctx)
    _seek(theme, settings, story, 0.0, SEED)
    theme.render(SIZE[0], SIZE[1], settings, ctx)
    moments, last, elapsed, step = [], None, 0.0, 0.1
    while elapsed < limit:
        theme._advance(step, settings, fields.T0)
        elapsed += step
        speech = theme.hero.speech[0] if theme.hero.speech else None
        if speech and speech != last:
            moments.append(round(elapsed + 2.5, 1))       # the bubble fully shown
        last = speech
        if getattr(theme.engine, "current", None) is None and elapsed > 20 and moments:
            break
    theme.close()
    if not moments:
        moments = [4.0, 12.0, 24.0]
    if len(moments) > parts:
        moments = [moments[round(i * (len(moments) - 1) / (parts - 1))] for i in range(parts)]
    return moments


def capture(theme_id, settings, stats, art=None, scene=None, spectrum=None, absent=None):
    """``(imgdat.Theme, bindings, dropped)`` for ``theme_id`` with ``settings``
    (``art``: the current cover, when the panel is flashed on every song;
    ``scene``: {"story", "part"} of a Brother Away story; ``absent``: fields left as
    not measured, see fields.missing)."""
    if theme_id not in THEME_OPTIONS:
        raise CaptureError(f"no adaptation for theme {theme_id}")
    story = None
    if scene and theme_id == "brother_away":
        moments = story_moments(scene["story"], settings)
        story = (scene["story"], moments[min(int(scene.get("part", 0)), len(moments) - 1)])
    def run(count):
        fields.set_spectrum(count)
        scene_stats = stats
        if spectrum_on and count:
            # The theme draws as many bars as it is given: exactly the bands that fit.
            scene_stats = dict(stats, media=dict(media, bands=fields.regroup(media.get("bands") or [0.3] * 12,
                                                                             count)))
        # No room for a spectrum at all: the player without its visualizer, not "NO SIGNAL".
        job = Capture(theme_id, dict(settings, bmp_visualizer="off") if count == 0 and spectrum_on else settings,
                      scene_stats, absent)
        job.scene.art = art
        job.scene.story = story
        return job.run()

    media = (stats.get("media") or {}) if isinstance(stats.get("media"), dict) else {}
    spectrum_on = theme_id == "big_media_player" and bool(media.get("present")) and \
        settings.get("bmp_visualizer") == "spectrum"
    if spectrum_on and spectrum is not None:
        result = run(max(0, min(fields.SPECTRUM_MAX, int(spectrum))))     # known from the last song
    else:
        result = run(fields.SPECTRUM_MAX)
        if spectrum_on:
            kept = sum(1 for b in result[1].values() if b["cand"].startswith("band"))
            if kept < fields.SPECTRUM_MAX:
                # Not room for every band: draw the visualizer again with as many as fit
                # (grouped frequencies), or without it, rather than half a spectrum.
                result = run(kept if kept >= 3 else 0)
    return result
