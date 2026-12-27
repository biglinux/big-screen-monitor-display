"""What the player and every other scene drawn with its skins share: the frame a skin
paints from, its cached chrome, palette and logo, and the items of the telemetry strip."""

import collections
import datetime
import time

from PIL import Image, ImageDraw, ImageFilter

from .. import telemetry
from ..dashboard import shown_gpu
from ..media import model
from . import layout as layout_mod, paint as P, skins

CHROME_CACHE = 6


class Frame:
    """Everything a skin needs to paint one frame (plain attributes)."""

    def __init__(self, theme, settings, now):
        self._theme = theme
        self.now = now
        self.accent = None
        self.logo = None
        self.logo_style = settings.get("bmp_logo_style", "logo_name")
        self.distro = ""
        self.art_shape = settings.get("bmp_art_shape", "skin")
        self.art_frame = settings.get("bmp_art_frame", "skin")
        self.art_glow = bool(settings.get("bmp_art_glow"))
        self.lcd_effect = bool(settings.get("bmp_lcd_effect", True))
        self.marquee = bool(settings.get("bmp_marquee", True))
        self.show = {key: bool(settings.get(f"bmp_show_{key}", True))
                     for key in ("title", "artist", "album", "description", "source")}
        self.show_vol_percent = bool(settings.get("bmp_volume_percent", True))
        self.tele_icons = bool(settings.get("bmp_tele_icons", True))
        self.tele_sep = settings.get("bmp_tele_separator", "bar")
        self.vis_style = settings.get("bmp_vis_style", "bars")
        # A panel that draws a flashed picture with a few gauges (SmartMonitor): one block
        # per band in one colour, bars that fill instead of a moving knob, a still disc.
        self.panel = bool(settings.get("bmp_panel", False))
        self.compact_buttons = False
        self.status = "Stopped"
        self.title = self.artist = self.album = self.description = self.source = ""
        self.live = False
        self.fraction = None
        self.elapsed_text = self.total_text = "--:--"
        self.readout_text = "--:--"
        self.percent_text = ""
        self.widest_times = ("", "")
        self.caps = {key: False for key in model.CAPS}
        self.shuffle = None
        self.loop = None
        self.vol_percent = None
        self.vol_muted = None
        self.vol_label = "VOL"
        self.vol_text = "--"
        self.vol_scale = 100
        self.bands = None
        self.vis_label = ""
        # Modern Collection (unused by the classic skins).
        self.pal = None
        self.pal_key = None
        self.style_key = None
        self.face = False
        self.base = 14.0
        self.app = ""
        self.output = ""
        self.art_image = None
        self.art_key = None
        self.play_t = 1.0
        self.disc_angle = 0
        self.radius_scale = 1.0
        self.shadow = 0.6
        self.texture = 0.5
        self.glow = True
        self.motion = "balanced"
        self.osd = None
        self.banner = None
        self.shape = None
        self.ambient = False

    def shape_at(self, t):
        """Envelope of the decorative waveform for this track (1.0 when unknown)."""
        if not self.shape:
            return 1.0
        pos = max(0.0, min(1.0, t)) * (len(self.shape) - 1)
        i = int(pos)
        j = min(len(self.shape) - 1, i + 1)
        return self.shape[i] + (self.shape[j] - self.shape[i]) * (pos - i)

    def logo_at(self, size):
        return self._theme.logo_image(size, self)

    def halo(self, img, box, radius, shape, color, blur, filled=True):
        self._theme.paste_halo(img, box, radius, shape, color, blur, filled)

    def scroll(self, text, size, width, bold, mono, pixel, loop):
        return self._theme.scroll_offset(text, size, width, bold, mono, pixel, loop, self.now)


class SkinSurface:
    """Chrome, palettes, halos and logos of the skins, cached for one scene."""

    def __init__(self):
        self.chromes = collections.OrderedDict()
        self.halos = collections.OrderedDict()
        self.palettes = collections.OrderedDict()
        self._logo_cache = {}

    def _skin_id(self, settings, player, wall):
        skin_id = settings.get("bmp_skin", "bigamp")
        if player is not None:
            for pair in (settings.get("bmp_app_skins") or "").replace(";", ",").split(","):
                pattern, _sep, mapped = pair.partition("=")
                if mapped.strip() in skins.SKINS and model.matches(player, pattern):
                    skin_id = mapped.strip()
                    break
        if self._night(settings, wall) and settings.get("bmp_night_skin", "same") in skins.SKINS:
            skin_id = settings["bmp_night_skin"]
        return skin_id

    @staticmethod
    def _night(settings, wall):
        if not settings.get("bmp_night"):
            return False
        hour = datetime.datetime.fromtimestamp(wall).hour
        start, end = settings.get("bmp_night_start", 22), settings.get("bmp_night_end", 7)
        if start == end:
            return False
        return start <= hour < end if start < end else (hour >= start or hour < end)

    def _variant(self, settings, width, height):
        value = settings.get("bmp_layout", "auto")
        if value in ("full", "compact", "party", "info", "cinema"):
            return value
        if value == "low_power":
            return "full"
        return "compact" if min(width, height) < 200 else "full"

    def _layout(self, d, skin, settings, width, height, variant, tele, vis):
        """Areas of ``skin`` at this size; ``tele`` is the strip's position, or None."""
        opts = {"title_bar": True, "tele": tele, "vis": vis,
                "controls": settings.get("bmp_show_controls", True), "volume": settings.get("bmp_show_volume", True),
                "variant": variant, "text_size": settings.get("bmp_text_size"),
                "art_size": settings.get("bmp_art_size"), "disc": settings.get("bmp_modern_disc", "skin"),
                "times": d.widest_times}
        if not getattr(skin, "modern", False):
            return layout_mod.compute(width, height, skin, opts)
        from .modern import base as modern_base
        face = settings.get("bmp_modern_font", "skin")
        d.face = opts["face"] = skin.faces[0] if face == "skin" else modern_base.FACES.get(face, False)
        opts["badge"] = (d.logo_style if d.logo is not None else "none", d.distro)
        return skin.compute_layout(width, height, opts)

    @staticmethod
    def _palette_mode(settings):
        mode = settings.get("bmp_palette", "skin")
        return "cover" if mode == "skin" and settings.get("bmp_adaptive_colors") else mode

    def _style_modern(self, d, skin, settings, L, cover=None, cover_key=None):
        """Palette and finish of a modern skin, as its chrome and areas read them."""
        from .modern import base as modern_base
        mode = self._palette_mode(settings)
        custom = modern_base.parse_hex(settings.get("bmp_accent_color")) if mode == "custom" else None
        tone = settings.get("bmp_pure_tone", "white")
        key = (skin.id, mode, custom, cover_key, tone)
        pal = self.palettes.get(key)
        if pal is None:
            pal = self.palettes[key] = skin.palette(mode, custom, cover, tone)
            while len(self.palettes) > 16:
                self.palettes.popitem(last=False)
        d.pal, d.pal_key = pal, key
        d.radius_scale = modern_base.RADIUS_SCALE.get(settings.get("bmp_modern_radius", "skin"), 1.0)
        d.shadow = settings.get("bmp_modern_shadow", 60) / 100
        d.texture = settings.get("bmp_modern_texture", 50) / 100
        d.glow = bool(settings.get("bmp_glow", True))
        d.style_key = (d.radius_scale, d.shadow, d.texture, d.glow)
        d.base = L.font

    def _fill_logo(self, d, settings):
        mode = settings.get("bmp_logo", "auto")
        if mode == "none":
            d.logo_style = "none"
            return
        from ..kojiro import assets
        info = assets.distro_info()
        # "BigCommunity, based in BigLinux" -> "BigCommunity": the title bar is narrow. In a
        # desktop with its own identity (Big WindowMaker), its name instead.
        d.distro = info["name"].split(",")[0].split(" based ")[0].strip()[:24]
        d.logo = True       # resolved lazily by logo_image(size)
        self._logo_mode = (mode, settings.get("bmp_logo_custom", ""), distro_logo_path())

    def logo_image(self, size, d=None):
        mode, custom, path = getattr(self, "_logo_mode", ("auto", "", None))
        key = (mode, custom, path, size)
        if key in self._logo_cache:
            return self._logo_cache[key]
        from ..kojiro import assets
        image = None
        if mode == "custom" and custom:
            from ..kojiro import store
            custom_path = store.wallpaper_path(custom)
            if custom_path:
                try:
                    with Image.open(custom_path) as source:
                        image = source.convert("RGBA")
                    image.thumbnail((size, size), Image.Resampling.LANCZOS)
                except (OSError, ValueError):
                    image = None
        if image is None:
            image = assets.load_logo(path, size) if path else None
        if image is None:
            image = assets.fallback_logo(size, (200, 210, 230))
        if len(self._logo_cache) > 24:
            self._logo_cache.clear()
        self._logo_cache[key] = image
        return image

    # ------------------------------------------------------------ chrome cache
    def _chrome(self, skin, L, d, settings):
        key = (skin.id, L.key(), d.logo_style, d.distro, d.lcd_effect, getattr(self, "_logo_mode", None),
               skin.chrome_key(d) if getattr(skin, "modern", False) else None)
        image = self.chromes.get(key)
        if image is None:
            image = Image.new("RGB", (L.W, L.H), skin.pal["body"])
            skin.chrome(image, L, d)
            self.chromes[key] = image
            while len(self.chromes) > CHROME_CACHE:
                self.chromes.popitem(last=False)
        else:
            self.chromes.move_to_end(key)
        return image

    def paste_halo(self, img, box, radius, shape, color, blur, filled=True):
        box = P.ibox(box)
        margin = blur * 3
        key = (box[2] - box[0], box[3] - box[1], radius, shape, tuple(color), blur, filled)
        tile = self.halos.get(key)
        if tile is None:
            w, h = box[2] - box[0] + margin * 2, box[3] - box[1] + margin * 2
            mask = Image.new("L", (w, h), 0)
            draw = ImageDraw.Draw(mask)
            inner = (margin, margin, w - margin - 1, h - margin - 1)
            if shape == "circle":
                draw.ellipse(inner, fill=210 if filled else None, outline=255, width=3)
            else:
                draw.rounded_rectangle(inner, radius=max(0, radius), fill=210 if filled else None, outline=255,
                                       width=3)
            mask = mask.filter(ImageFilter.GaussianBlur(blur))
            tile = (Image.new("RGB", (w, h), color[:3]), mask)
            self.halos[key] = tile
            while len(self.halos) > 8:
                self.halos.popitem(last=False)
        img.paste(tile[0], (box[0] - margin, box[1] - margin), tile[1])


def tele_items(settings, stats, wall):
    """``(icon, label, value, alert)`` of each sensor the strip shows, from the collector's snapshot."""
    items = []
    limit_t = settings.get("bmp_tele_alert_temp", 85)
    if settings.get("bmp_tele_clock", True):
        items.append((None, "", time.strftime("%H:%M", time.localtime(wall)), False))
    if not stats.get("valid"):
        return items
    if settings.get("bmp_tele_cpu", True) and stats.get("cpu_percent") is not None:
        cpu = stats["cpu_percent"]
        value = f"{cpu:.0f}%"
        temp = stats.get("cpu_temp_value")
        if settings.get("bmp_tele_cpu_temp", True) and temp is not None:
            value += f" {temp:.0f}°C"
        items.append((_icon("cpu"), "CPU", value, cpu >= settings.get("bmp_tele_alert_cpu", 90)
                      or (temp is not None and temp >= limit_t)))
    gpu = shown_gpu(stats)
    if settings.get("bmp_tele_gpu", True) and gpu:
        value = telemetry.gpu_percent_text(gpu)
        temp = gpu.get("temp_value")
        if settings.get("bmp_tele_gpu_temp", True) and temp is not None:
            value += f" {temp:.0f}°C"
        items.append((_icon("gpu"), "GPU", value, temp is not None and temp >= limit_t))
    if settings.get("bmp_tele_ram", True) and stats.get("ram_used_mb") is not None:
        items.append((_icon("ram"), "RAM", f"{stats['ram_used_mb'] / 1024:.1f} GB", False))
    if settings.get("bmp_tele_swap", True) and stats.get("swap_total_mb"):
        items.append((_icon("swap"), "SWAP", f"{stats.get('swap_percent', 0):.0f}%", False))
    if settings.get("bmp_tele_disk", True) and stats.get("disk_percent") is not None:
        items.append((_icon("disk"), "DISK", f"{stats['disk_percent']:.0f}%", False))
    return items


# ---------------------------------------------------------------- logos and icons

_LOGO_PATH = []


def logo_candidates(info):
    """Icon names to try, most specific first: LOGO, ID, distributor-logo-ID, names
    mentioned in NAME ("BigCommunity, based in BigLinux" -> biglinux), ID_LIKE."""
    import re
    names = [info.get("LOGO", ""), info.get("ID", ""), f"distributor-logo-{info.get('ID', '')}"]
    for word in re.findall(r"[A-Za-z][A-Za-z0-9]+", info.get("NAME", "")):
        if word.lower() not in ("based", "in", "on", "linux", "gnu", "edition"):
            names += [word.lower(), f"distributor-logo-{word.lower()}"]
    for like in info.get("ID_LIKE", "").split():
        names += [f"distributor-logo-{like}", f"{like}linux-logo", like]
    names.append("distributor-logo")
    seen = []
    for name in names:
        if name and name not in seen and "/" not in name:
            seen.append(name)
    return seen


def find_icon(name, roots=("/usr/share/icons",)):
    import glob
    from ..kojiro import assets
    path = assets.logo_path(name)
    if path:
        return path
    for root in roots:
        found = sorted(glob.glob(f"{root}/*/scalable/*/{name}.svg") + glob.glob(f"{root}/*/*/apps/{name}.svg")
                       + glob.glob(f"{root}/*/*/apps/{name}.png"))
        if found:
            return found[0]
    return None


def distro_logo_path():
    """Logo of the system (the desktop's own identity, else the distribution), or None.

    Searched once per identity: a login into another desktop changes it."""
    import os
    from ..kojiro import assets
    info = assets.identity()
    key = (info.get("LOGO", ""), info.get("LOGO_FILE", ""), info.get("ID", ""), info.get("NAME", ""))
    if not _LOGO_PATH or _LOGO_PATH[0][0] != key:
        logo_file = info.get("LOGO_FILE", "")
        path = None
        if logo_file:
            # A desktop identity: its icon from the theme, else its own file.
            path = find_icon(info.get("LOGO", "")) or (logo_file if os.path.isfile(logo_file) else None)
        if path is None:
            path = next((p for p in (find_icon(n) for n in logo_candidates(info)) if p), None)
        _LOGO_PATH[:] = [(key, path)]
    return _LOGO_PATH[0][1]


def _icon(name):
    def make(size, color):
        from ..kojiro import draw as kdraw
        try:
            return kdraw.icon(name, size, color)
        except Exception:  # noqa: BLE001 - icons are decoration
            return None
    return make
