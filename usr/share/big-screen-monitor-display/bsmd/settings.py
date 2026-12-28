"""Settings: single source of truth, validation, atomic writes and migration.

Source of truth
---------------
``/etc/big-screen-monitor-display/settings.json`` (world readable, written
only by root through ``bsm-helper``). The system service never reads files in
``/home``; the helper imports a 3.x per-user file once, only from an account that
may administer the machine.

``BSM_CONFIG`` overrides the path (development, tests and manual runs).

Several programs write the file (the window and both trays), each from a copy it
read earlier. They send only what the person changed (``changes``) and ``update``
merges it into the file as it is at that moment, under a lock.
"""

import base64
import contextlib
import copy
import fcntl
import grp
import json
import math
import os
import pwd
import re
import reprlib
import stat
import tempfile
import threading

from .i18n import LANGUAGES

SYSTEM_CONFIG = "/etc/big-screen-monitor-display/settings.json"
LEGACY_RELATIVE = os.path.join(".config", "big-screen-monitor", "settings.json")
ADMINISTRATOR_GROUPS = ("wheel", "sudo")      # Arch and Fedora, Debian and Ubuntu
# Larger than anything validate() can produce (16 displays, each with its own full
# Kojiro layouts): what the helper accepts, the service must be able to read back.
MAX_FILE_SIZE = 8 * 1024 * 1024


def config_path():
    return os.environ.get("BSM_CONFIG") or SYSTEM_CONFIG


def _choice(*values):
    return ("choice", values)


def _int(low, high):
    return ("int", (low, high))


BOOL = ("bool", None)


def _text(limit):
    return ("text", limit)


# Big Media Player skins (bsmd.bigmedia.skins; a test checks both lists agree).
BMP_CLASSIC = ("bigamp", "bigmatch", "bigative", "bigalplayer", "bigmediaplayer", "bigxmms2", "bigx")
BMP_MODERN = ("big_vinyl", "big_pure", "big_ember", "big_groove", "big_lounge", "big_wave", "big_flow", "big_stage")
BMP_SKINS = BMP_CLASSIC + BMP_MODERN

GK_KEYS = (
    "gk_show_host", "gk_show_date", "gk_show_time", "gk_show_gpu", "gk_show_cpu",
    "gk_show_cores", "gk_show_temp", "gk_show_proc", "gk_show_disk", "gk_show_eth0",
    "gk_show_mem", "gk_show_swap",
    "gk_show_sys", "gk_show_hda", "gk_show_inet", "gk_show_devices", "gk_show_media",
    "gk_show_uptime", "gk_show_battery",
)
GK_DEFAULT_OFF = {"gk_show_cores", "gk_show_inet", "gk_show_battery"}

THEME_IDS = ("standard", "gkrellm", "planet", "old_computer", "brother_away", "kojiro", "big_media_player",
             "segmentcrew")
# 3.x themes that are now colour schemes of "standard" (migrated on load).
LEGACY_STANDARD = ("dark", "light", "neon", "cyberpunk")
STD_SCHEMES = ("dark", "light", "neon", "cyberpunk", "nord", "dracula", "solarized", "high_contrast")

ORIENTATIONS = ("horizontal", "vertical", "horizontal_flipped", "vertical_flipped")
# Display families (bsmd.displays.registry; kept here so the root helper
# does not import the drivers). A test checks both lists agree.
PROFILE_IDS = ("ax206", "turing_rev_a", "xuanfang_rev_b", "turing_rev_c", "kipye_rev_d", "weact_a",
               "weact_b", "turing_usb", "smartmonitor_hid", "foston_fs707dc", "foston_bigfoston",
               "deepcool_ak", "deepcool_ag", "deepcool_ls", "deepcool_ak_pro", "deepcool_ak400_pro", "deepcool_ld",
               "deepcool_mystique")
LED_COLORS = ("off", "white", "red", "green", "blue", "cyan", "magenta", "yellow", "orange", "purple")

# key -> (kind, constraint, default)
SCHEMA = {
    # Device
    "model": (*_choice("auto", "ax206", "turing"), "auto"),
    "size": (*_choice("3.5", "5", "8.8", "2.1"), "3.5"),
    "orientation": (*_choice(*ORIENTATIONS), "horizontal"),
    "brightness": (*_int(0, 100), 70),
    # Application
    "theme": (*_choice(*THEME_IDS, *LEGACY_STANDARD), "standard"),
    "language": (*_choice("auto", *(code for code, _name in LANGUAGES)), "auto"),
    "performance_profile": (*_choice("auto", "economy", "balanced", "fluid"), "auto"),
    # Android phones and tablets as displays (bsmd/displays/android). The service
    # only listens on the local network when this is switched on.
    "android_network": (*BOOL, False),
    "android_port": (*_int(1024, 65534), 7717),      # discovery listens on the next port
    # USB cable without debugging: Android Open Accessory, only for phones
    # already paired (or plugged while "Add Android" is open).
    "android_usb": (*BOOL, True),
    "gk_theme_color": (*_choice("urlicht", "classic", "cyber_red"), "urlicht"),
    # Standard dashboard ("Padrão")
    "std_scheme": (*_choice(*STD_SCHEMES), "dark"),
    "std_side_panel": (*_choice("processes", "graphs", "none"), "processes"),
    "std_header": (*BOOL, True),
    "std_logo": (*BOOL, True),
    "std_host_line": (*BOOL, True),
    "std_date": (*BOOL, True),
    "std_clock_24h": (*BOOL, True),
    "std_seconds": (*BOOL, False),
    "std_show_cpu": (*BOOL, True),
    "std_show_ram": (*BOOL, True),
    "std_show_swap": (*BOOL, True),
    "std_show_disk": (*BOOL, True),
    "std_show_gpu": (*BOOL, True),
    "std_gpu_details": (*BOOL, True),
    "std_network": (*BOOL, True),
    "std_history": (*BOOL, True),
    "std_bar_style": (*_choice("rounded", "flat", "segmented"), "rounded"),
    "std_values": (*_choice("absolute", "percent"), "absolute"),
    "std_alert_colors": (*BOOL, True),
    "std_colored_labels": (*BOOL, True),
    "std_temp_unit": (*_choice("c", "f"), "c"),
    "std_process_count": (*_choice("5", "8", "10", "12"), "8"),
    "std_process_sort": (*_choice("cpu", "memory"), "cpu"),
    "std_footer": (*BOOL, True),
    "std_text_size": (*_choice("small", "normal", "large"), "normal"),
    # GKrellM layout
    "gk_columns": (*_choice("auto", "1", "2", "3", "4"), "auto"),
    "gk_text_size": (*_choice("small", "normal", "large"), "normal"),
    "gk_chart_height": (*_choice("small", "normal", "large"), "normal"),
    "gk_disk_count": (*_choice("1", "2", "3", "4"), "2"),
    # Planet
    "planet_accent": (*_choice("blue", "green", "amber", "violet", "red"), "blue"),
    "planet_show_paths": (*BOOL, True),
    "planet_show_moon": (*BOOL, True),
    "planet_city_lights": (*BOOL, True),
    "planet_night": (*BOOL, True),
    "planet_seconds": (*BOOL, True),
    # Old Computer
    "oc_scheme": (*_choice("classic", "slate", "amber", "plum"), "classic"),
    "oc_show_gpu": (*BOOL, True),
    "oc_show_storage": (*BOOL, False),
    "oc_titlebar": (*BOOL, True),
    "oc_statusbar": (*BOOL, True),
    "oc_seconds": (*BOOL, False),
    # Brother Away
    "ba_animation": (*BOOL, True),
    "ba_event_frequency": (*_choice("low", "normal", "high"), "normal"),
    "ba_humor": (*_choice("family", "classic", "adult"), "classic"),
    "ba_catchphrases": (*BOOL, True),
    "ba_day_night": (*BOOL, True),
    "ba_story_continuity": (*BOOL, True),
    "ba_telemetry_reactions": (*BOOL, True),
    "ba_subtitles": (*BOOL, True),
    "ba_dialogue_frequency": (*_choice("low", "normal", "high"), "normal"),
    "ba_weather": (*BOOL, True),
    # Telemetry overlay (Brother Away)
    "overlay_enabled": (*BOOL, True),
    "overlay_size": (*_choice("compact", "expanded"), "expanded"),
    "overlay_opacity": (*_int(0, 100), 72),
    "overlay_position": (*_choice("top_left", "top_right", "bottom_left", "bottom_right"), "top_left"),
    "overlay_show_clock": (*BOOL, True),
    "overlay_show_cpu": (*BOOL, True),
    "overlay_show_ram": (*BOOL, True),
    "overlay_show_disk": (*BOOL, True),
    "overlay_show_gpu": (*BOOL, True),
    "overlay_auto_dim": (*BOOL, True),
    # Big Media Player (MPRIS media theme)
    "bmp_skin": (*_choice(*BMP_SKINS), "bigamp"),
    "bmp_layout": (*_choice("auto", "full", "compact", "party", "info", "cinema", "low_power"), "auto"),
    "bmp_text_size": (*_choice("small", "normal", "large"), "normal"),
    "bmp_art_size": (*_choice("small", "normal", "large"), "normal"),
    "bmp_art_shape": (*_choice("skin", "square", "rounded", "circle"), "skin"),
    "bmp_art_frame": (*_choice("skin", "metal", "neon", "none"), "skin"),
    "bmp_art_glow": (*BOOL, False),
    "bmp_art_background": (*BOOL, False),
    "bmp_vinyl": (*BOOL, False),
    "bmp_adaptive_colors": (*BOOL, False),
    "bmp_lcd_effect": (*BOOL, True),
    "bmp_glow": (*BOOL, True),
    "bmp_transitions": (*BOOL, True),
    "bmp_show_title": (*BOOL, True),
    "bmp_show_artist": (*BOOL, True),
    "bmp_show_album": (*BOOL, True),
    "bmp_show_description": (*BOOL, True),
    "bmp_show_source": (*BOOL, True),
    "bmp_marquee": (*BOOL, True),
    "bmp_marquee_speed": (*_choice("slow", "normal", "fast"), "normal"),
    "bmp_logo": (*_choice("auto", "custom", "none"), "auto"),
    "bmp_logo_style": (*_choice("logo", "logo_name", "name"), "logo_name"),
    "bmp_logo_custom": (*_text(64), ""),
    "bmp_player_mode": (*_choice("auto", "last", "fixed"), "auto"),
    "bmp_player_fixed": (*_text(80), ""),
    "bmp_player_ignore": (*_text(200), ""),
    "bmp_auto_switch": (*BOOL, True),
    "bmp_show_controls": (*BOOL, True),
    "bmp_time_mode": (*_choice("total", "remaining"), "total"),
    "bmp_show_percent": (*BOOL, False),
    "bmp_show_volume": (*BOOL, True),
    "bmp_volume_source": (*_choice("system", "player"), "system"),
    "bmp_volume_percent": (*BOOL, True),
    "bmp_show_output": (*BOOL, False),
    "bmp_volume_step": (*_int(1, 20), 5),
    "bmp_volume_max": (*_int(100, 150), 100),
    "bmp_volume_sink": (*_text(200), ""),
    "bmp_visualizer": (*_choice("off", "decorative", "spectrum"), "decorative"),
    "bmp_vis_style": (*_choice("bars", "led", "vu", "scope"), "bars"),
    "bmp_vis_sensitivity": (*_int(50, 200), 100),
    "bmp_tele_mode": (*_choice("auto", "always", "hidden", "intermittent", "alternate", "paused", "idle",
                               "alerts"), "auto"),
    "bmp_tele_position": (*_choice("bottom", "top", "overlay"), "bottom"),
    "bmp_tele_every": (*_int(10, 600), 30),
    "bmp_tele_duration": (*_int(3, 60), 8),
    "bmp_tele_idle_after": (*_int(10, 1800), 60),
    # SmartMonitor HID panel: flash cover and title again on every new song (the
    # panel restarts ~10 s each time and its flash wears; on by default).
    "sm_bmp_track_refresh": (*BOOL, True),
    # SmartMonitor HID panel: Brother Away tells its stories as scenes flashed one
    # after another every N minutes ("0": a single scene per time of day).
    "sm_ba_scene_minutes": (*_choice("0", "15", "30", "60"), "30"),
    # SmartMonitor HID panel: the Standard theme's process list, a snapshot flashed
    # with the theme and renewed every N minutes ("0": off; the panel restarts ~17 s
    # each time and its flash wears).
    "sm_std_processes": (*_choice("0", "15", "30", "60"), "0"),
    # SmartMonitor HID panel: the Planet theme's globe is drawn at the real time and
    # flashed again every N minutes (the panel restarts ~17 s each time).
    "sm_planet_minutes": (*_choice("30", "60", "180"), "180"),
    "bmp_tele_alert_cpu": (*_int(50, 100), 90),
    "bmp_tele_alert_temp": (*_int(50, 110), 85),
    "bmp_tele_clock": (*BOOL, True),
    "bmp_tele_cpu": (*BOOL, True),
    "bmp_tele_cpu_temp": (*BOOL, True),
    "bmp_tele_ram": (*BOOL, True),
    "bmp_tele_swap": (*BOOL, True),
    "bmp_tele_disk": (*BOOL, True),
    "bmp_tele_gpu": (*BOOL, True),
    "bmp_tele_gpu_temp": (*BOOL, True),
    "bmp_tele_icons": (*BOOL, True),
    "bmp_tele_separator": (*_choice("bar", "dot", "space"), "bar"),
    "bmp_tele_opacity": (*_int(30, 100), 85),
    "bmp_tele_animate": (*BOOL, True),
    "bmp_idle_mode": (*_choice("screen", "last_art", "clock", "telemetry", "rest", "theme"), "screen"),
    "bmp_idle_after": (*_int(5, 3600), 120),
    "bmp_idle_dim": (*BOOL, False),
    "bmp_idle_theme": (*_choice("standard", "gkrellm", "planet", "old_computer", "brother_away", "kojiro",
                                "segmentcrew"),
                       "standard"),
    "bmp_preview_demo": (*BOOL, True),
    "bmp_night": (*BOOL, False),
    "bmp_night_start": (*_int(0, 23), 22),
    "bmp_night_end": (*_int(0, 23), 7),
    "bmp_night_skin": (*_choice("same", *BMP_SKINS), "same"),
    "bmp_app_skins": (*_text(200), ""),
    # Animation level for every skin ("auto" keeps the 4.3 behaviour).
    "bmp_animations": (*_choice("auto", "off", "economy", "balanced", "fluid"), "auto"),
    "bmp_volume_osd": (*_choice("modern", "all", "off"), "modern"),
    # Modern Collection (bsmd.bigmedia.modern); the classic skins ignore these.
    "bmp_palette": (*_choice("skin", "cover", "custom", "mono", "contrast"), "skin"),
    "bmp_accent_color": (*_text(7), ""),
    "bmp_modern_radius": (*_choice("skin", "square", "soft", "round"), "skin"),
    "bmp_modern_shadow": (*_int(0, 100), 60),
    "bmp_modern_texture": (*_int(0, 100), 50),
    "bmp_modern_disc": (*_choice("skin", "show", "hide"), "skin"),
    "bmp_modern_spin": (*BOOL, True),
    "bmp_modern_font": (*_choice("skin", "system", "dejavu"), "skin"),
    "bmp_pure_tone": (*_choice("white", "beige", "grey", "graphite"), "white"),
    "bmp_track_banner": (*BOOL, False),
    # SegmentCrew clock (bsmd.segmentcrew), as a theme and as the screen rest
    "sc_hours": (*_choice("24", "12"), "24"),
    "sc_colon": (*_choice("blink", "fixed"), "blink"),
    "sc_reduced_motion": (*BOOL, False),
    "sc_footer": (*BOOL, True),
    "sc_footer_clock": (*BOOL, True),
    "sc_burn_in": (*BOOL, True),
    # Screen rest (bsmd.rest): what each display does when nobody uses the computer.
    "rest_enabled": (*BOOL, True),                    # a file from before this key: see read_file_checked
    "rest_after": (*_int(1, 240), 5),                 # minutes
    "rest_dim": (*_choice("keep", "instant", "gradual"), "gradual"),
    "rest_brightness": (*_int(1, 100), 10),
    "rest_ramp": (*_int(1, 300), 30),                 # seconds
    "rest_keep_playing": (*BOOL, False),
    # DeepCool digital coolers (per display; bsmd/displays/deepcool)
    "dc_preset": (*_choice("auto", "essentials", "advanced", "guardian", "performance", "minimal", "custom"),
                  "auto"),
    "dc_main": (*_choice("auto", "temp", "usage", "power"), "auto"),
    "dc_temp_unit": (*_choice("c", "f"), "c"),
    "dc_alarm": (*BOOL, True),
    "dc_alarm_temp": (*_int(60, 100), 90),
    "dc_interval": (*_choice("0.5", "1", "2", "3", "5"), "1"),
    "dc_freq_source": (*_choice("max", "average"), "max"),
    "dc_rotation": (*_choice("0", "90", "180", "270"), "0"),
    "dc_lead_zeros": (*BOOL, True),
    # Host side sound (optional, off by default)
    "sound_enabled": (*BOOL, False),
    "sound_volume": (*_int(0, 100), 40),
    "ui_sound_feedback": (*BOOL, False),
}
for _key in GK_KEYS:
    SCHEMA[_key] = (*BOOL, _key not in GK_DEFAULT_OFF)

# Per-display entries ("displays": {"usb-5-1.4.4": {...}}): these keys plus
# any SCHEMA key a display may override (theme, orientation, brightness,
# theme options...). Global-only keys cannot be overridden.
DISPLAY_SCHEMA = {
    "enabled": (*BOOL, True),
    "name": ("text", 40, ""),
    "profile": (*_choice("auto", *PROFILE_IDS), "auto"),
    "rev_c_size": (*_choice("auto", "2.1", "2.8", "5", "8.8"), "auto"),
    "led_color": (*_choice(*LED_COLORS), "off"),
    "touch_enabled": (*BOOL, True),       # touch panels (FOSTON): interact on the panel itself
    "touch_media": (*BOOL, True),         # Big Media Player controls on a touch panel
    # Android displays: picture quality, render size (long side), rotation and screen.
    "android_quality": (*_choice("auto", "lossless", "balanced", "economy"), "auto"),
    "android_resolution": (*_choice("auto", "native", "1920", "1280", "960", "640"), "auto"),
    "android_auto_rotate": (*BOOL, False),
    "android_keep_screen_on": (*BOOL, True),
    "android_burn_in": (*BOOL, True),
}
GLOBAL_ONLY = {"model", "size", "language", "sound_enabled", "sound_volume", "ui_sound_feedback", "android_network",
               "android_port", "android_usb"}
MAX_DISPLAYS = 16
# Per-display commands accepted from the configuration window (command spool).
SPOOL_ACTIONS = ("reconnect", "pattern", "identify", "clear_pattern", "calibrate", "touch_test", "quit_client",
                 "rest_test", "rest_test_stop",
                 "android_pair_open", "android_pair_close", "android_approve", "android_deny", "android_revoke")
PATTERN_NAMES = ("identify", "bars", "grid", "gradient", "orientation", "white", "black")
# Used with fullmatch(): "$" would let a trailing newline pass.
DISPLAY_ID = re.compile(r"usb-[0-9][0-9.-]{0,30}|simulated(-[0-9]{1,2})?|android-[0-9a-f]{12}")
ANDROID_SECRET = re.compile(r"[A-Za-z0-9_-]{22,64}")      # base64url, >= 128 bits
ANDROID_REQUEST = re.compile(r"[0-9a-f]{16}")


def defaults():
    result = {key: spec[2] for key, spec in SCHEMA.items()}
    result["displays"] = {}
    result["kojiro"] = kojiro_defaults()
    return result


def kojiro_defaults():
    from .kojiro import model
    return model.defaults()


def _validate_kojiro(value, problems, prefix="kojiro"):
    from .kojiro import model
    clean, found = model.validate(value)
    problems.extend(f"{prefix}: {problem}" for problem in found[:20])
    return clean


def display_defaults():
    return {key: spec[2] for key, spec in DISPLAY_SCHEMA.items()}


def _validate_display(display_id, entry, problems):
    clean = {}
    if not isinstance(entry, dict):
        problems.append(f"displays.{display_id} is not an object")
        return clean
    for key, value in entry.items():
        if key in DISPLAY_SCHEMA:
            kind, constraint, default = DISPLAY_SCHEMA[key]
            if kind == "text":
                ok = isinstance(value, str) and value.isprintable() and len(value) <= constraint
                clean[key] = value.strip() if ok else default
            else:
                clean[key], ok = _coerce_spec(key, value, DISPLAY_SCHEMA[key])
        elif key == "kojiro":
            clean[key], ok = _validate_kojiro(value, problems, f"displays.{display_id}.kojiro"), True
        elif key in SCHEMA and key not in GLOBAL_ONLY:
            clean[key], ok = _coerce(key, value)
        else:
            continue
        if not ok:
            problems.append(f"displays.{display_id}.{key}={reprlib.repr(value)} invalid, using {clean[key]!r}")
    if clean.get("theme") in LEGACY_STANDARD:
        clean.setdefault("std_scheme", clean["theme"])
        clean["theme"] = "standard"
    return clean


def _valid_secret(secret):
    if not isinstance(secret, str) or not ANDROID_SECRET.fullmatch(secret):
        return False
    try:
        base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4))
    except ValueError:
        return False
    return True


def _is_number(value):
    """A finite number. An integer of any size is one: it may be past what a float holds."""
    return isinstance(value, int) and not isinstance(value, bool) or isinstance(value, float) and math.isfinite(value)


def _seconds(value, low, high, default):
    if not _is_number(value):
        return default
    return max(low, min(high, int(value)))


def validate_command(command):
    """A spool command, cleaned; None when it is not acceptable."""
    if not isinstance(command, dict):
        return None
    action, display = command.get("action"), command.get("display", "*")
    if action not in SPOOL_ACTIONS or not isinstance(display, str) or not (
            display == "*" or DISPLAY_ID.fullmatch(display)):
        return None
    clean = {"action": action, "display": display}
    if action == "pattern":
        if command.get("pattern") not in PATTERN_NAMES:
            return None
        clean["pattern"] = command["pattern"]
        clean["seconds"] = _seconds(command.get("seconds"), 2, 60, 10)
    elif action == "android_pair_open":
        # The window generates the pairing secret and shows it as a QR code; it
        # reaches the service only through the spool, a directory only the service
        # account opens, never the world-readable status file.
        secret, ticket = command.get("secret"), command.get("ticket")
        if not (_valid_secret(secret) and isinstance(ticket, str) and ANDROID_REQUEST.fullmatch(ticket)):
            return None
        clean.update(secret=secret, ticket=ticket, seconds=_seconds(command.get("seconds"), 30, 900, 300))
    elif action in ("android_approve", "android_deny"):
        request = command.get("request")
        if not (isinstance(request, str) and ANDROID_REQUEST.fullmatch(request)):
            return None
        clean["request"] = request
    elif action == "android_revoke" and not display.startswith("android-"):
        return None
    return clean


def merged(settings, display_id):
    """Effective settings of one display: global values + its overrides."""
    entry = (settings.get("displays") or {}).get(display_id) or {}
    result = {key: value for key, value in settings.items() if key != "displays"}
    result.update(display_defaults())
    result.update(entry)
    result["display_id"] = display_id
    return result


def rest_delays(values):
    """Minutes until the rest of each display that rests, the default one included."""
    entries = [entry for entry in (values.get("displays") or {}).values() if entry.get("enabled", True)]
    return [chosen["rest_after"] for chosen in ({**values, **entry} for entry in [{}, *entries])
            if chosen["rest_enabled"]]


def shows_media(values):
    """Whether ``values`` (global, or :func:`merged`) need to know what is playing: the
    theme draws it, or the screen rest waits for it to end."""
    theme = values.get("theme")
    if values.get("rest_enabled") and values.get("rest_keep_playing"):
        return True
    return theme == "big_media_player" or (theme == "gkrellm" and values.get("gk_show_media", True))


def needs_agent(values):
    """Whether ``values`` need the program running in the session of the person: it tells
    what is playing and whether the computer is being used."""
    return bool(values.get("rest_enabled")) or shows_media(values)


def _coerce(key, value):
    """Return (valid_value, ok). Invalid values fall back to the default."""
    return _coerce_spec(key, value, SCHEMA[key])


def _coerce_spec(key, value, spec):
    kind, constraint, default = spec
    if kind == "bool":
        if isinstance(value, bool):
            return value, True
        return default, False
    if kind == "int":
        if not _is_number(value):
            return default, False
        low, high = constraint
        number = int(value)
        return max(low, min(high, number)), low <= number <= high
    if kind == "text":
        if isinstance(value, str) and len(value) <= constraint and value.isprintable():
            return value.strip(), True
        return default, False
    if kind == "choice":
        if key == "model" and value == "other":
            return "auto", True  # legacy "Outro (Genérico)"
        if isinstance(value, str) and value in constraint:
            return value, True
        return default, False
    return default, False


def validate(data):
    """Validate a mapping. Returns (settings, problems).

    Unknown keys are dropped, wrong values are replaced by defaults and
    reported, so a damaged file can never stop the service.
    """
    result = defaults()
    problems = []
    if not isinstance(data, dict):
        return result, ["root is not an object"]
    for key, value in data.items():
        if key == "displays":
            result["displays"] = _validate_displays(value, problems)
            continue
        if key == "kojiro":
            result["kojiro"] = _validate_kojiro(value, problems)
            continue
        if key not in SCHEMA:
            continue
        coerced, ok = _coerce(key, value)
        result[key] = coerced
        if not ok:
            problems.append(f"{key}={reprlib.repr(value)} invalid, using {coerced!r}")
    if result["theme"] in LEGACY_STANDARD:
        # 3.x Dark/Light/Neon/Cyberpunk -> Standard with that colour scheme.
        if "std_scheme" not in data:
            result["std_scheme"] = result["theme"]
        result["theme"] = "standard"
    return result, problems


def _validate_displays(value, problems):
    if not isinstance(value, dict):
        problems.append("displays is not an object")
        return {}
    result = {}
    for display_id, entry in value.items():
        if not isinstance(display_id, str) or not DISPLAY_ID.fullmatch(display_id):
            problems.append(f"displays: invalid id {reprlib.repr(display_id)}")
            continue
        if len(result) >= MAX_DISPLAYS:
            problems.append(f"displays: more than {MAX_DISPLAYS} entries, extra ignored")
            break
        result[display_id] = _validate_display(display_id, entry, problems)
    return result


# What to remember instead of ``file_stamp`` so that the next check reads the file again.
READ_AGAIN = object()


def file_stamp(path):
    """Changes whenever the file is replaced, edited or gets another mode; None without a file."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_ctime_ns, info.st_size, info.st_ino


def read_file(path):
    """Read and validate a settings file. Missing file -> defaults."""
    settings, problems, _error = read_file_checked(path)
    return settings, problems


def read_file_checked(path):
    """(settings, problems, error). ``error`` is None, a ValueError when the file is
    damaged (truncated, not JSON, too large) or an OSError when it could not be read,
    which says nothing about what it holds."""
    try:
        data = _parse(_read(path))
    except FileNotFoundError:
        return defaults(), [], None
    except (OSError, ValueError) as error:
        return {**defaults(), "rest_enabled": False}, [f"{path}: {error}"], error
    # Only a new installation (no file) starts with the screen rest on: who already had
    # settings keeps the behavior they know until they turn it on.
    settings, problems = validate({"rest_enabled": False, **data})
    return settings, problems, None


def _read(path):
    with open(path, "rb") as handle:
        return handle.read(MAX_FILE_SIZE + 1)


def _parse(raw):
    """The JSON object in ``raw``, not validated. Raises ValueError."""
    if len(raw) > MAX_FILE_SIZE:
        raise ValueError("file too large")
    data = parse_json(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def parse_json(text):
    """``json.loads`` whose only refusal is ValueError (nesting too deep included)."""
    try:
        return json.loads(text)
    except RecursionError as error:
        raise ValueError("nested too deep") from error


def backup_path(path):
    return path + ".bak"


def load():
    return read_file(config_path())[0]


def atomic_write_json(path, data, mode=0o644, durable=False):
    """Write JSON atomically (temp file + rename). ``durable`` waits for the disk:
    only for the settings, never for state written while frames are drawn."""
    text = json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    atomic_write(path, text.encode("utf-8"), mode, durable)


def atomic_write(path, content, mode=0o644, durable=False):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def _write_lock(path):
    """One writer at a time, across processes. The lock file is private: anyone able
    to open it could hold the lock and stop every other writer."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def save(settings, path=None):
    """Validate and replace the whole file; the previous one is kept as ``.bak``, or
    as ``.damaged`` when it is damaged. Raises OSError, with nothing replaced, when the
    previous one cannot be read."""
    path = path or config_path()
    with _write_lock(path):
        return _write(settings, path)


def update(changed, path=None, over_damage=None):
    """Merge ``changes()`` into the file as it is now. A damaged or missing file is
    replaced by ``over_damage`` as it is; without it, a damaged one is replaced by the last
    good copy (else the defaults) with the change applied. Raises OSError, with nothing
    replaced, when it cannot be read."""
    path = path or config_path()
    with _write_lock(path):
        current, _problems, error = read_file_checked(path)
        if isinstance(error, OSError):
            raise error
        if over_damage is not None and (error or not os.path.exists(path)):
            return _write(over_damage, path)
        if error:
            current = read_backup(path) or current
        return _write(patched(current, changed), path)


def _write(settings, path):
    clean, problems = validate(settings)
    try:
        previous = _read(path)
        _parse(previous)
    except FileNotFoundError:
        pass
    except ValueError:
        kept = damaged_path(path)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(kept)
        os.link(path, kept)       # a link: the file under its own name is never missing
        problems.append(f"the damaged settings file was kept as {kept}")
    else:
        with contextlib.suppress(OSError):
            atomic_write(backup_path(path), previous)
    atomic_write_json(path, clean, durable=True)
    return clean, problems


def changes(before, after):
    """What ``after`` changes in ``before``: ``{key: value}``, with ``displays`` as
    ``{id: {key: value}}`` where None removes a key."""
    result = {key: value for key, value in after.items()
              if key != "displays" and (key not in before or before[key] != value)}
    old, new = before.get("displays") or {}, after.get("displays") or {}
    displays = {}
    for display_id in {*old, *new}:
        own, wanted = old.get(display_id) or {}, new.get(display_id) or {}
        entry = {key: value for key, value in wanted.items() if key not in own or own[key] != value}
        entry.update({key: None for key in own if key not in wanted})
        if entry:
            displays[display_id] = entry
    if displays:
        result["displays"] = displays
    return result


def patched(settings, changed):
    """A copy of ``settings`` with ``changes()`` applied. A display left with no key
    of its own is removed."""
    result = copy.deepcopy(settings)
    result.update(copy.deepcopy({key: value for key, value in changed.items() if key != "displays"}))
    displays = result.setdefault("displays", {})
    patches = changed.get("displays")
    for display_id, patch in (patches.items() if isinstance(patches, dict) else ()):
        if not isinstance(patch, dict):
            continue
        entry = displays.setdefault(display_id, {})
        for key, value in patch.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = copy.deepcopy(value)
        if not entry:
            del displays[display_id]
    return result


def damaged_path(path):
    return path + ".damaged"


def read_backup(path=None):
    """The last good settings, or None when there is no readable copy."""
    path = backup_path(path or config_path())
    settings, _problems, error = read_file_checked(path)
    return settings if error is None and os.path.exists(path) else None


def legacy_path(home):
    """Where 3.x kept the settings of one account."""
    return os.path.join(home, LEGACY_RELATIVE)


def _import_accounts():
    """Accounts whose 3.x settings may become the system's, in order of preference:
    who started the import, root, then the administrators, newest file first. Any
    other account would be choosing what polkit asks a password for."""
    accounts = []
    for uid in (os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID"), 0):
        with contextlib.suppress(KeyError, OverflowError, TypeError, ValueError):
            accounts.append(pwd.getpwuid(int(uid)))
    administrators, group_ids = [], set()
    for group_name in ADMINISTRATOR_GROUPS:
        with contextlib.suppress(KeyError):
            group = grp.getgrnam(group_name)
            group_ids.add(group.gr_gid)
            for name in group.gr_mem:            # getpwall() may leave out a directory server's accounts
                with contextlib.suppress(KeyError):
                    administrators.append(pwd.getpwnam(name))
    administrators += [account for account in pwd.getpwall() if account.pw_gid in group_ids]

    def modified(account):
        try:
            return os.lstat(legacy_path(account.pw_dir)).st_mtime
        except OSError:
            return 0.0

    return accounts + sorted(administrators, key=modified, reverse=True)


def _read_legacy(account):
    """The 3.x settings of an account. Root reads a path the account controls: only a
    regular file of its own, never a link, a pipe or a device."""
    fd = os.open(legacy_path(account.pw_dir), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != account.pw_uid:
            raise ValueError("not a regular file of this account")
        return _parse(handle.read(MAX_FILE_SIZE + 1))


def migrate_legacy(target=None):
    """Create the system file from a 3.x per-user file, once.

    Returns the source path used, or None when nothing was migrated.
    """
    target = target or config_path()
    if os.path.exists(target):
        return None
    for account in _import_accounts():
        try:
            data = _read_legacy(account)
        except (OSError, ValueError):
            continue                      # none, damaged or refused: the next account may hold a good one
        brightness = data.get("brightness")
        if type(brightness) is int and 1 <= brightness <= 7:
            data["brightness"] = int(10 + (brightness - 1) * 90 / 6)      # 3.x scale of the AX206 -> percent
        save({"rest_enabled": False, **data}, target)
        return legacy_path(account.pw_dir)
    return None


class SettingsStore:
    """Thread-safe cached view of the settings file with cheap change checks."""

    def __init__(self, path=None):
        self.path = path or config_path()
        self._lock = threading.Lock()
        self._signature = None
        self._loaded = False           # valid settings were read at least once
        self.problems = []
        self._settings = defaults()
        self.refresh(force=True)

    def refresh(self, force=False):
        """Reload when the file changed. Returns the set of changed keys."""
        signature = file_stamp(self.path)
        if not force and signature == self._signature:
            return set()
        settings, problems, error = read_file_checked(self.path)
        if isinstance(error, OSError):
            signature = READ_AGAIN
        if error is not None and self._loaded:
            # A damaged or unreadable file (edited by hand, disk full...) must not wipe
            # the running configuration: keep the last valid settings.
            with self._lock:
                self._signature = signature
                self.problems = problems + ["kept the last valid settings"]
            return set()
        with self._lock:
            old = self._settings
            self._settings = settings
            self._loaded = error is None
            self._signature = signature
            self.problems = problems
        return {key for key in settings if old.get(key) != settings[key]} if not force else set(settings)

    def get(self):
        with self._lock:
            return dict(self._settings)
