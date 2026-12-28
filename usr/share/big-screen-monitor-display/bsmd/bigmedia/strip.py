"""The Big Media Player's telemetry strip on its own, for the foot of another scene.

Same skin, layout, chrome and painting as the player with its strip at the bottom; only
that part of the picture is kept. The player's own choices of position and of when the
strip shows do not apply here: it stays at the bottom, always visible.
"""

import time

from PIL import Image

from .. import telemetry
from . import paint as P, skins
from .surface import Frame, SkinSurface, tele_items


class TelemetryStrip(SkinSurface):
    def __init__(self):
        super().__init__()
        self._key = None
        self._band = self._image = None

    def render(self, width, height, settings, wall, clock=""):
        """Bottom band of a ``width`` x ``height`` panel, with the time ``clock`` first when given.

        The same object is returned while nothing in it changed."""
        items = tele_items(dict(settings, bmp_tele_clock=bool(clock)), telemetry.snapshot(), clock)
        shown = tuple(item[1:] for item in items)
        look = (width, height, self._skin_id(settings, None, wall), self._night(settings, wall),
                tuple((key, value) for key, value in settings.items() if key.startswith("bmp_")))
        if self._key != (look, shown):
            if self._key is None or self._key[0] != look:
                self._band = self._empty(width, height, settings, wall)
            image, box, d, skin = self._band
            image = image.copy()
            skin.tele(image, box, d, items, opacity=settings.get("bmp_tele_opacity", 85) / 100)
            self._image = P.darken(image, 0.55) if self._night(settings, wall) else image
            self._key = (look, shown)
        return self._image

    def _empty(self, width, height, settings, wall):
        """The skin's chrome around the strip, without items: image, strip box, frame, skin."""
        skin = skins.get(self._skin_id(settings, None, wall))
        modern = getattr(skin, "modern", False)
        d = Frame(self, settings, time.monotonic())
        self._fill_logo(d, settings)
        variant = self._variant(settings, width, height)
        if variant in ("party", "cinema"):
            variant = "full"                  # they hide the strip, or float it over the cover
        L = self._layout(d, skin, settings, width, height, variant, "bottom", False)
        if modern:
            self._style_modern(d, skin, settings, L)
        if L.mode == "micro":
            return self._plain(width, L, d, skin)
        x0, y0, x1, y1 = L.tele
        L.tele = (min(x0, width - x1), y0, x1, y1)        # full width also where the player keeps a cover beside it
        rim = max(2, round(L.font * 0.3))
        chrome = self._chrome(skin, L, d, settings)
        band = chrome.crop((0, y0 - rim, width, height))
        self.chromes.clear()                              # the rest of the player's picture is not needed
        return band, (L.tele[0], rim, x1, rim + y1 - y0), d, skin

    @staticmethod
    def _plain(width, L, d, skin):
        """Tiny panels have no strip in the player: the skin's colors on a bare band."""
        h = max(13, round(L.font * 1.3))
        band = Image.new("RGB", (width, h), (d.pal or skin.pal)["tele_bg"])
        return band, (0, 0, width, h), d, skin

