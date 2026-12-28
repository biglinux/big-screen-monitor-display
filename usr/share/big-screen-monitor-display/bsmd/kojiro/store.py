"""Managed storage: imported wallpapers, user presets and shareable packages.

Wallpapers
    The configuration window decodes the user's image *as the user*
    (``normalize_image``: format sniffing, pixel limits, first frame, EXIF
    orientation, metadata stripped, re-encoded as PNG). The privileged helper
    only checks the PNG structure (``check_png``, no decoding as root) and
    stores it as ``<sha256>.png`` next to the settings, where the sandboxed
    service can read it. The original file is never modified or referenced.

Presets and packages
    User presets are plain JSON files in ``$XDG_DATA_HOME``; packages
    (``.kojiro.zip``) carry a configuration, metadata, a thumbnail and - only
    if the user asks - the wallpaper. Imports are validated entry by entry.
"""

import hashlib
import io
import json
import logging
import os
import re
import struct
import zipfile
import zlib

from .. import settings as settings_mod
from ..i18n import _
from . import model

log = logging.getLogger("bsmd.kojiro")

MAX_SOURCE_BYTES = 64 * 1024 * 1024        # file chosen by the user
MAX_SOURCE_PIXELS = 100_000_000
MAX_LONG_SIDE = 2560
MAX_WALLPAPER_BYTES = 8 * 1024 * 1024       # normalised PNG
MAX_WALLPAPERS = 64
MAX_PRESET_BYTES = 512 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PACKAGE_ENTRIES = {"config.json": MAX_PRESET_BYTES, "metadata.json": 16 * 1024, "thumbnail.png": 1024 * 1024,
                   "wallpaper.png": MAX_WALLPAPER_BYTES}
PACKAGE_FORMAT = "kojiro-package"
MAX_PACKAGE_BYTES = 12 * 1024 * 1024


class StoreError(Exception):
    pass


# ---------------------------------------------------------------- wallpapers

def wallpapers_dir(config_path=None):
    return os.path.join(os.path.dirname(config_path or settings_mod.config_path()), "wallpapers")


def wallpaper_path(wallpaper_id, directory=None):
    if not model.WALLPAPER_ID.match(wallpaper_id or ""):
        return None
    path = os.path.join(directory or wallpapers_dir(), f"{wallpaper_id}.png")
    return path if os.path.isfile(path) and not os.path.islink(path) else None


def list_wallpapers(directory=None):
    """[(id, path, mtime)] newest first."""
    directory = directory or wallpapers_dir()
    found = []
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    for name in names:
        stem, ext = os.path.splitext(name)
        path = os.path.join(directory, name)
        if ext == ".png" and model.WALLPAPER_ID.match(stem) and os.path.isfile(path) and not os.path.islink(path):
            found.append((stem, path, os.path.getmtime(path)))
    return sorted(found, key=lambda item: -item[2])


def check_png(data):
    """Structural validation without decoding: signature, IHDR, chunk CRCs, IEND.

    Returns (width, height). Raises StoreError.
    """
    if len(data) > MAX_WALLPAPER_BYTES:
        raise StoreError("image too large")
    if not data.startswith(PNG_SIGNATURE):
        raise StoreError("not a PNG file")
    offset = len(PNG_SIGNATURE)
    width = height = None
    seen_end = False
    while offset + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        chunk = data[offset + 8:offset + 8 + length]
        crc = data[offset + 8 + length:offset + 12 + length]
        if (len(chunk) != length or len(crc) != 4
                or zlib.crc32(kind + chunk) & 0xFFFFFFFF != struct.unpack(">I", crc)[0]):
            raise StoreError("PNG checksum mismatch")
        if width is None:
            if kind != b"IHDR" or length != 13:
                raise StoreError("PNG without IHDR")
            width, height = struct.unpack(">II", chunk[:8])
        if kind == b"IEND":
            seen_end = True
            break
        offset += 12 + length
    if not seen_end or width is None:
        raise StoreError("truncated PNG")
    if not (16 <= width <= 4096 and 16 <= height <= 4096):
        raise StoreError(f"unsupported image size {width}x{height}")
    return width, height


def wallpaper_id(data):
    return hashlib.sha256(data).hexdigest()[:32]


def save_wallpaper(data, directory=None):
    """Store a checked PNG; returns its id. Same content -> same id (no duplicates)."""
    check_png(data)
    directory = directory or wallpapers_dir()
    os.makedirs(directory, mode=0o755, exist_ok=True)
    if os.path.islink(directory):
        raise StoreError("wallpaper directory is a symbolic link")
    image_id = wallpaper_id(data)
    target = os.path.join(directory, f"{image_id}.png")
    if os.path.exists(target):
        return image_id
    if len(list_wallpapers(directory)) >= MAX_WALLPAPERS:
        raise StoreError(f"too many wallpapers (limit {MAX_WALLPAPERS}); remove some first")
    settings_mod.atomic_write(target, data, durable=True)
    return image_id


def delete_wallpaper(image_id, directory=None):
    path = wallpaper_path(image_id, directory)
    if path is None:
        raise StoreError("unknown wallpaper")
    os.unlink(path)


def _too_large():
    return StoreError(_("The image is too large."))


def _unreadable(reason):
    log.warning("image refused: %s", reason)
    return StoreError(_("The file is not an image that can be read."))


def normalize_image(path):
    """Decode a user image (as the user) and return clean PNG bytes."""
    try:
        with open(path, "rb") as handle:
            if os.fstat(handle.fileno()).st_size > MAX_SOURCE_BYTES:
                raise _too_large()
            head = handle.read(512)
            if head.lstrip().startswith((b"<?xml", b"<svg")) or b"<svg" in head:
                return _rasterize_svg(path)
            return _encode(_decode(handle))
    except OSError as error:
        raise StoreError(str(error)) from error


def _decode(handle):
    from PIL import Image, ImageOps
    try:
        handle.seek(0)
        with Image.open(handle) as image:
            if image.format not in ("PNG", "JPEG", "WEBP", "BMP", "GIF", "TIFF"):
                raise _unreadable(f"format {image.format}")
            if image.width * image.height > MAX_SOURCE_PIXELS:
                raise _too_large()
            image.verify()
        handle.seek(0)
        with Image.open(handle) as image:
            image.seek(0)                       # animated GIF/WebP: first frame
            image = ImageOps.exif_transpose(image)
            image.load()
            return image
    except StoreError:
        raise
    except Image.DecompressionBombError as error:
        raise _too_large() from error
    except Exception as error:  # noqa: BLE001 - every decoder error is just "not an image"
        raise _unreadable(error) from error


def _rasterize_svg(path):
    import subprocess
    try:
        result = subprocess.run(["rsvg-convert", "-w", "1920", "--keep-aspect-ratio", path], capture_output=True,
                                timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise StoreError(f"cannot convert SVG: {error}") from error
    if result.returncode != 0 or not result.stdout:
        raise StoreError("cannot convert SVG")
    from PIL import Image
    image = Image.open(io.BytesIO(result.stdout))
    image.load()
    return _encode(image)


def _encode(image):
    from PIL import Image
    if image.mode in ("RGBA", "LA", "P"):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (0, 0, 0))
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")
    long_side = MAX_LONG_SIDE
    while True:
        copy = image.copy()
        copy.thumbnail((long_side, long_side), Image.Resampling.LANCZOS)
        if min(copy.size) < 16:
            raise StoreError("image too small")
        buffer = io.BytesIO()
        copy.save(buffer, format="PNG", optimize=False, compress_level=7)
        data = buffer.getvalue()
        if len(data) <= MAX_WALLPAPER_BYTES or long_side <= 640:
            check_png(data)
            return data
        long_side = int(long_side * 0.75)


# ---------------------------------------------------------------- presets

def presets_dir():
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "big-screen-monitor-display", "kojiro", "presets")


def _slug(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    return slug or "preset"


def find_user_preset(name, directory=None):
    """File of the user preset with this name, or None."""
    return next((path for stored, path in read_user_presets(directory)[0] if stored == name[:40]), None)


def _free_preset_path(name, directory):
    path, number = os.path.join(directory, f"{_slug(name)}.json"), 1
    while os.path.lexists(path):
        number += 1
        path = os.path.join(directory, f"{_slug(name)}-{number}.json")
    return path


def save_user_preset(name, config, directory=None):
    """Write the preset over the one with the same name, or in a file of its own."""
    directory = directory or presets_dir()
    os.makedirs(directory, exist_ok=True)
    clean, _problems = model.validate(config)
    clean["preset"] = name[:40]
    path = find_user_preset(name, directory) or _free_preset_path(name, directory)
    settings_mod.atomic_write_json(path, {"format": "kojiro-preset", "name": name[:40], "config": clean}, 0o600)
    return path


def read_user_presets(directory=None):
    """([(name, path)] of the presets, file names of those that cannot be read)."""
    directory = directory or presets_dir()
    presets, damaged = [], []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return presets, damaged
    for name in names:
        if name.endswith(".json"):
            path = os.path.join(directory, name)
            try:
                presets.append((load_preset_file(path)[0], path))
            except StoreError:
                damaged.append(name)
    return presets, damaged


def delete_user_preset(path, directory=None):
    directory = os.path.realpath(directory or presets_dir())
    if os.path.dirname(os.path.realpath(path)) != directory:
        raise StoreError("not a user preset")
    os.unlink(path)


def load_preset_file(path):
    """(name, clean config, problems) from a .json preset/export."""
    try:
        if os.path.getsize(path) > MAX_PRESET_BYTES:
            raise StoreError("file too large")
        with open(path, encoding="utf-8") as handle:
            data = settings_mod.parse_json(handle.read())
    except (OSError, ValueError) as error:
        raise StoreError(f"cannot read {os.path.basename(path)}: {error}") from error
    return parse_preset(data)


def parse_preset(data):
    if not isinstance(data, dict):
        raise StoreError("not a Kojiro file")
    config = data.get("config", data.get("kojiro") if "kojiro" in data else None)
    if config is None and "layouts" in data:
        config = data
    if not isinstance(config, dict):
        raise StoreError("no Kojiro configuration in the file")
    clean, problems = model.validate(config)
    name = data.get("name") if isinstance(data.get("name"), str) else clean.get("preset", "custom")
    return name[:40], clean, problems


def export_json(config, path, name="Kojiro"):
    clean, _problems = model.validate(config)
    if model.uses_user_wallpaper(clean):
        # A plain JSON export references an image the receiver does not have.
        clean["wallpaper"]["source"] = "builtin:cyberpunk"
    settings_mod.atomic_write_json(path, {"format": "kojiro-preset", "version": model.VERSION, "name": name[:40],
                                          "config": clean})


def export_package(config, path, name="Kojiro", thumbnail_png=None, include_wallpaper=False, store_dir=None):
    """Zip with config, metadata, thumbnail and (optionally) the imported wallpaper."""
    clean, _problems = model.validate(config)
    wallpaper = model.uses_user_wallpaper(clean)
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if wallpaper and include_wallpaper:
            source = wallpaper_path(wallpaper, store_dir)
            if source:
                with open(source, "rb") as handle:
                    archive.writestr("wallpaper.png", handle.read())
                clean["wallpaper"]["source"] = "package:wallpaper"
        elif wallpaper:
            clean["wallpaper"]["source"] = "builtin:cyberpunk"
        archive.writestr("config.json", json.dumps(clean, indent=2, ensure_ascii=False))
        archive.writestr("metadata.json", json.dumps({"format": PACKAGE_FORMAT, "version": model.VERSION,
                                                      "name": name[:40], "widgets": len(clean["layouts"]["landscape"])},
                                                     ensure_ascii=False))
        if thumbnail_png:
            archive.writestr("thumbnail.png", thumbnail_png)
    settings_mod.atomic_write(path, content.getvalue())


def read_package(path):
    """Validated contents: {"name", "config", "problems", "wallpaper": bytes|None, "thumbnail": bytes|None}."""
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile) as error:
        raise StoreError(f"not a Kojiro package: {error}") from error
    with archive:
        entries = {}
        total = 0
        for info in archive.infolist():
            if info.filename not in PACKAGE_ENTRIES or info.is_dir():
                raise StoreError(f"unexpected entry {info.filename!r}")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise StoreError(f"{info.filename}: unknown compression")
            if info.file_size > PACKAGE_ENTRIES[info.filename]:
                raise StoreError(f"{info.filename} too large")
            if info.compress_size and info.file_size / info.compress_size > 200:
                raise StoreError(f"{info.filename}: suspicious compression ratio")
            total += info.file_size
            if total > MAX_PACKAGE_BYTES:
                raise StoreError("package too large")
            try:
                with archive.open(info) as entry:
                    # Bounded: the declared size is the sender's word, ZipFile.read inflates everything first.
                    entries[info.filename] = entry.read(info.file_size)
            except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error) as error:
                raise StoreError(f"cannot read {info.filename}: {error}") from error
    try:
        metadata = settings_mod.parse_json(entries.get("metadata.json", b"{}").decode("utf-8"))
        config = settings_mod.parse_json(entries["config.json"].decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError) as error:
        raise StoreError(f"invalid package: {error}") from error
    if not isinstance(metadata, dict) or metadata.get("format", PACKAGE_FORMAT) != PACKAGE_FORMAT:
        raise StoreError("not a Kojiro package")
    wallpaper = entries.get("wallpaper.png")
    if wallpaper is not None:
        check_png(wallpaper)
        wallpaper = _encode(_decode(io.BytesIO(wallpaper)))
    if isinstance(config, dict) and isinstance(config.get("wallpaper"), dict) and \
            config["wallpaper"].get("source") == "package:wallpaper":
        config["wallpaper"]["source"] = "builtin:cyberpunk"      # replaced after the import
    clean, problems = model.validate(config)
    name = metadata.get("name") if isinstance(metadata.get("name"), str) else "Kojiro"
    return {"name": name[:40], "config": clean, "problems": problems, "wallpaper": wallpaper,
            "thumbnail": entries.get("thumbnail.png")}
