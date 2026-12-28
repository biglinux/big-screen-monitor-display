"""Configuration window: real GTK sessions driven by tests/gui_driver.py, plus
the helper/persistence paths that need no display.

The window tests need a graphical session (DISPLAY or WAYLAND_DISPLAY),
PyGObject with libadwaita and dbus-run-session; they are skipped otherwise
(minimal CI images). Each one runs in its own private D-Bus session with a
temporary settings file and a fake service status, so the desktop, /etc and
the running service are never touched.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time

import pytest

from bsmd import settings

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.abspath(os.path.join(HERE, "..", "usr", "share", "big-screen-monitor-display"))
# A line GTK writes about the driven window, not about a portal started on its bus.
PROGRAM_ERROR = re.compile(r"\((gui_driver\.py|big-screen-monitor-display):.*-(CRITICAL|WARNING) \*\*")


def gui_available():
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    if not shutil.which("dbus-run-session"):
        return False
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw  # noqa: F401
    except (ImportError, ValueError):
        return False
    return True


needs_gui = pytest.mark.skipif(not gui_available(), reason="needs a graphical session with GTK4/libadwaita")


def fake_status(path, displays, extra=None):
    status = {"version": "test", "state": "healthy", "uptime_s": 60, "stalled": False, "recoveries": 0,
              "device": displays[0]["device"] if displays else None, "displays": displays, "pending": [],
              "incidents": [], "stats": {"fps": 8.0, "target_fps": 8}, "process": {"cpu_percent": 1.0,
                                                                                       "rss_mb": 80}}
    status.update(extra or {})
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(status, handle)
    os.utime(path, (time.time(), time.time()))


def simulated(display_id, size):
    return {"id": display_id, "name": None, "connected": True, "state": "healthy", "state_since_s": 30,
            "device": {"model": f"Simulated {size[0]}x{size[1]}", "width": size[0], "height": size[1]},
            "source": {"profile": "simulated", "name": "Simulated panel", "transport": "memory"},
            "capabilities": {"brightness": True, "partial_update": True, "encoding": "rgb565"},
            "stats": {"fps": 8.0, "frames_sent": 10, "transfer_ms": 3.0}, "settings": {"theme": "standard"},
            "recoveries": 0}


def drive(tmp_path, scenario, displays=None, extra=None, values=None):
    config = tmp_path / "settings.json"
    settings.save(dict(settings.defaults(), **(values or {})), str(config))
    status = tmp_path / "status.json"
    if displays is not None:
        fake_status(status, displays, extra)
    env = dict(os.environ, BSM_CONFIG=str(config), BSM_STATUS=str(status), GSETTINGS_BACKEND="memory",
               XDG_CONFIG_HOME=str(tmp_path / "config"), XDG_CACHE_HOME=str(tmp_path / "cache"),
               XDG_STATE_HOME=str(tmp_path / "state"), XDG_RUNTIME_DIR=str(tmp_path / "run"), LANGUAGE="en",
               BSM_PREVIEW_ALWAYS="1", BSM_NO_TRAY_START="1", BSM_SYSFS=str(tmp_path / "sysfs"))
    os.makedirs(tmp_path / "run", mode=0o700, exist_ok=True)
    os.makedirs(tmp_path / "sysfs", exist_ok=True)       # no USB devices: the PC's own never leak in
    log = tmp_path / "driver.log"
    # A file, not a pipe: desktop portals started on this bus inherit it and outlive the driver.
    with open(log, "wb") as output:
        subprocess.run(["dbus-run-session", "--", sys.executable, os.path.join(HERE, "gui_driver.py"), APP, scenario],
                       env=env, stdout=output, stderr=subprocess.STDOUT, timeout=240, check=False)
    text = log.read_text(encoding="utf-8", errors="replace")
    line = next((ln for ln in text.splitlines() if ln.startswith("RESULT ")), None)
    assert line, text[-5000:]
    result = json.loads(line[7:])
    result["errors"] += [ln for ln in text.splitlines() if PROGRAM_ERROR.match(ln)]
    assert result["errors"] == [], "\n".join(result["errors"])
    return result["checks"]


@needs_gui
def test_window_flows(tmp_path):
    checks = drive(tmp_path, "main", [simulated("simulated", (480, 320)), simulated("simulated-1", (320, 480))])
    assert checks["sections"] == ["home", "displays", "themes", "kojiro", "big_media_player", "brother_away",
                                  "rest", "performance", "diagnostics", "preferences"]
    for name in ("all_sections_built", "sliders_leave_the_wheel", "unfocused_preview_still",
                 "visible_preview_renders", "hidden_previews_idle", "renderers_inactive",
                 "bar_hidden_initially", "bar_shown_after_edit", "apply_enabled", "applied_value_saved",
                 "bar_hidden_after_apply", "discard_restores", "brightness_synced", "restore_loads_defaults",
                 "restore_not_saved", "use_theme_selects", "search_filters", "story_queued", "skin_selected",
                 "media_options_page", "display_cards_include_status", "display_detail_open", "display_override",
                 "dashboard_selector_visible", "dashboard_state_hidden", "kojiro_active", "kojiro_inactive",
                 "profile_card_sets_value", "profile_card_reverted", "renderers_stopped", "status_timer_removed",
                 "tray_switches", "tray_switch_follows_window_open",
                 "tray_offer_follows_new_device", "tray_switch_is_a_choice", "tray_switch_off_while_starting"):
        assert checks[name] is True, name
    assert checks["collapsed_at_default_width"] is False
    assert checks["brightness_controls"] >= 2
    assert checks["theme_cards"] == sorted(["standard", "gkrellm", "planet", "old_computer", "brother_away",
                                            "kojiro", "big_media_player", "segmentcrew"])
    assert checks["theme_thumbnails"] == 8            # real renders, not placeholders
    assert checks["story_cards"] == 14
    assert checks["story_thumbnails"] == 14
    assert checks["skin_cards"] == 15


def cooler(display_id):
    return {"id": display_id, "name": None, "connected": True, "state": "healthy", "state_since_s": 12,
            "device": {"model": "AK620 DIGITAL PRO", "width": 0, "height": 0,
                       "details": {"family": "AK500/AK620 DIGITAL PRO", "hidraw": "/dev/hidraw9"}},
            "source": {"profile": "deepcool_ak_pro", "name": "AK500/AK620 DIGITAL PRO", "transport": "hid"},
            "capabilities": {"output": "telemetry", "display": "segment", "brightness": False,
                             "partial_update": False, "encoding": "metrics"},
            "stats": {"fps": 1.0, "frames_sent": 30, "transfer_ms": 0.4}, "settings": {"theme": "standard"},
            "recoveries": 0,
            "metrics": {"family": "deepcool_ak_pro", "fields": {"power": None, "temp": 61.5, "usage": 37.0,
                                                                 "freq": 4525.0},
                        "main": None, "alarm": False, "fahrenheit": False, "missing": ["power"],
                        "preset": "essentials", "source_theme": "standard", "updated": time.time(),
                        "reasons": {"power": "no permission to read the CPU energy counter (the package's udev "
                                             "rule grants it to the service)"},
                        "temp_source": "k10temp Tctl", "power_source": "intel-rapl:0",
                        "power_status": "permission"}}


@needs_gui
def test_deepcool_cooler_pages(tmp_path):
    checks = drive(tmp_path, "deepcool", [simulated("simulated", (480, 320)), cooler("usb-3-2")])
    for name in ("cooler_card", "cooler_card_thumbnail", "cooler_detail", "cooler_override", "cooler_diagnostics",
                 "cooler_page_freed", "rival_told", "rival_gone",
                 "panel_detail_still_raster", "dashboard_face"):
        assert checks[name] is True, name
    assert "Numeric display" in checks["cooler_card_text"] and "CPU Essentials" in checks["cooler_card_text"]
    assert checks["cooler_live_badge"] == "Live"
    assert "CPU temperature: 62 °C" in checks["cooler_values"] and "CPU power: —" in checks["cooler_values"]
    assert "permission" in checks["cooler_missing"] and "Sent as 0" in checks["cooler_missing"]
    assert checks["dashboard_resolution"].startswith("Numeric display")
    assert checks["diagnose_reconnect"] == [{"action": "reconnect", "display": "usb-3-2"}]


def smartmonitor(display_id):
    return {"id": display_id, "name": None, "connected": True, "state": "healthy", "state_since_s": 12,
            "device": {"model": "SmartMonitor", "width": 480, "height": 320},
            "source": {"profile": "smartmonitor_hid", "name": "SmartMonitor", "transport": "hid"},
            "capabilities": {"output": "telemetry", "brightness": False}, "stats": {"fps": 1.0, "frames_sent": 3},
            "settings": {"theme": "standard"}, "recoveries": 0, "metrics": {"fields": {}}}


@needs_gui
def test_smartmonitor_page_shows_its_own_values(tmp_path):
    own = {"sm_planet_minutes": "30", "sm_ba_scene_minutes": "0"}
    checks = drive(tmp_path, "smartmonitor", [smartmonitor("usb-1-4")], values={"displays": {"usb-1-4": own}})
    assert checks["shown"] == ["Every 30 minutes", "Off: one scene per time of day", True, False]
    assert checks["songs_off"] == [False, False]
    assert checks["songs_as_default"] is False
    assert checks["own_values"] == {"sm_ba_scene_minutes": "0", "sm_std_processes": "30"}


def turing(display_id):
    entry = simulated(display_id, (480, 320))
    entry["device"]["model"] = f"Panel {display_id}"
    entry.update(source={"profile": "turing_rev_a", "name": "Turing", "transport": "serial"})
    return entry


@needs_gui
def test_display_page_follows_its_display(tmp_path):
    checks = drive(tmp_path, "display_pages", [turing("usb-1-2"), turing("usb-1-3")])
    assert checks["model_rows"] == 1 and checks["model_keeps_focus"] is True
    assert checks["edited"] == {"profile": "turing_rev_c", "theme": "planet", "brightness": 30, "name": "Desk"}
    assert checks["discarded"] == ["Default", "Default", ""]
    assert checks["default_named"] is True
    assert checks["opened_from_home"] == [["Panel usb-1-3", 2], ["Panel usb-1-2", 2], ["Panel usb-1-3", 2],
                                          ["Panel usb-1-3", 2]]
    assert checks["closed_pages_freed"] == [0, 1]
    assert checks["present"] == [True, False]
    assert checks["gone"] == [True, False, False, True, "Desk"]
    assert checks["forgotten"] == [{}, ["usb-1-3"], True]


@needs_gui
def test_closing_with_changes_asks(tmp_path):
    checks = drive(tmp_path, "closing", [simulated("simulated", (480, 320))])
    for name in ("asks", "escape_keeps", "second_close_cancels", "refused_save_keeps", "saved_and_closed"):
        assert checks[name] is True, name
    assert checks["default"] == "cancel"


@needs_gui
def test_closing_discards_when_told(tmp_path):
    assert drive(tmp_path, "discarding", [simulated("simulated", (480, 320))])["closed"] is True


@needs_gui
def test_first_use_without_displays(tmp_path):
    checks = drive(tmp_path, "empty", [])
    assert checks["empty_visible"] is True
    assert checks["empty_actions"] == ["Look Again", "Use a Phone or Tablet", "My Model Is Not Listed"]
    assert checks["pairing_dialog_opened"] is True


@needs_gui
def test_service_stopped_states(tmp_path):
    checks = drive(tmp_path, "stopped", None)
    assert checks["state_card_visible"] is True
    assert "not running" in checks["state_card_title"]
    assert checks["sidebar_status"] == "Service stopped"
    assert "not running" in checks["diag_card_title"]


@needs_gui
def test_diagnostic_tools_run_once_and_tell_the_result(tmp_path):
    checks = drive(tmp_path, "tools", [simulated("simulated", (480, 320))],
                   {"device": {"model": "R&D <1>", "width": 480, "height": 320}})
    assert "Working normally (R&D <1> 480x320)" in checks["device"]
    assert (checks["held"], checks["asked"], checks["free_again"]) == (True, 1, True)
    assert checks["saved"] == "report"
    assert checks["saved_told"] == [f"Report saved to {tmp_path}/config/R&D <1>.txt"]
    assert checks["failure_told"] == "Could not save the report"


@needs_gui
def test_window_and_trays_share_the_settings_file(tmp_path):
    checks = drive(tmp_path, "shared_file", [simulated("simulated", (480, 320))])
    for name in ("follows_the_file", "controls_follow", "pending_kept", "nothing_pending",
                 "undone_by_hand", "restore_replaces_everything"):
        assert checks[name] is True, name
    assert checks["undone_restore_replaces_nothing"] == [45, "dracula"]
    assert checks["both_saved"] == [30, "nord", {"simulated": {"name": "Desk", "theme": "planet"}}]


@needs_gui
def test_damaged_settings_offer_the_good_copy(tmp_path):
    checks = drive(tmp_path, "damaged", [simulated("simulated", (480, 320))])
    for name in ("banner_hidden", "banner_shown", "damaged_kept", "banner_gone", "banner_back"):
        assert checks[name] is True, name
    assert checks["repaired_file_is_kept"] == ["planet", 44, False]
    assert checks["banner_button"] == "Restore the Last Good Copy"
    assert checks["good_copy_and_edit_saved"] == ["planet", "nord"]


@needs_gui
def test_unreadable_settings_are_not_replaced(tmp_path):
    checks = drive(tmp_path, "unreadable", [simulated("simulated", (480, 320))])
    for name in ("banner_shown", "apply_closed", "file_untouched", "banner_gone", "apply_open", "disk_error_shown",
                 "missing_file_opens_apply"):
        assert checks[name] is True, name
    assert "Repair Permissions" in checks["banner_title"] and checks["banner_button"] == "Repair Permissions"
    assert checks["helper_asked"] == [["migrate"]] and checks["disk_error_button"] == ""
    assert checks["values_kept"] == ["planet", "nord"]


@needs_gui
def test_narrow_window_collapses(tmp_path):
    checks = drive(tmp_path, "narrow", [simulated("simulated", (480, 320))])
    if checks["width"] > 420:
        # Some compositors (wlmaker, the Big WindowMaker Wayland session) place new windows
        # at their own size: the narrow layout cannot be reached, so there is nothing to check.
        pytest.skip(f"the compositor ignored the requested 400 px width (got {checks['width']} px)")
    assert checks["collapsed"] is True
    assert checks["adaptive_narrow"] is True
    assert checks["min_width_fits"] is True


# ---------------------------------------------------------------- no display needed

@pytest.fixture
def config_gui(monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
    except ValueError:
        pytest.skip("GTK4/libadwaita not installed")
    sys.path.insert(0, APP)
    import config_gui as module
    from bsmd import i18n
    i18n.set_language("en")
    yield module
    i18n.set_language("auto")


def fake_pkexec(tmp_path, monkeypatch, code, stdout=""):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "pkexec"
    script.write_text(f"#!/bin/sh\necho '{stdout}'\nexit {code}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    helper = tmp_path / "bsm-helper"
    helper.write_text("")


def test_polkit_cancel_is_reported(config_gui, tmp_path, monkeypatch):
    fake_pkexec(tmp_path, monkeypatch, 126)
    monkeypatch.setattr(config_gui, "HELPER", str(tmp_path / "bsm-helper"))
    ok, message = config_gui.run_helper(["service", "start"])
    assert not ok and message == "Authorization was cancelled or denied."


def test_helper_errors_and_success(config_gui, tmp_path, monkeypatch):
    fake_pkexec(tmp_path, monkeypatch, 0, json.dumps({"ok": True, "problems": ["brightness corrected"]}))
    monkeypatch.setattr(config_gui, "HELPER", str(tmp_path / "bsm-helper"))
    assert config_gui.run_helper(["apply-settings"], "{}") == (True, "brightness corrected")
    monkeypatch.setattr(config_gui, "HELPER", str(tmp_path / "missing"))
    ok, message = config_gui.run_helper(["recover"])
    assert not ok and "not installed" in message


def test_save_settings_validates_invalid_values(config_gui, tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setenv("BSM_CONFIG", str(path))
    values = dict(settings.defaults(), brightness=999, theme="no-such-theme", std_scheme=["bad"])
    ok, problems = config_gui.save_settings(values)
    assert ok and problems
    data = json.loads(path.read_text())
    assert data["brightness"] == 100 and data["theme"] == "standard" and data["std_scheme"] == "dark"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644


def test_gui_preferences_are_per_user(config_gui, tmp_path, monkeypatch):
    from gui import preferences_page
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert preferences_page.load_gui_settings() == {}
    preferences_page.save_gui_settings({"style": "dark"})
    assert preferences_page.load_gui_settings() == {"style": "dark"}
    (tmp_path / "big-screen-monitor-display" / "gui.json").write_text("not json")
    assert preferences_page.load_gui_settings() == {}


@needs_gui
def test_style_that_cannot_be_saved_is_told(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "big-screen-monitor-display").write_text("a file where the folder should be")
    checks = drive(tmp_path, "style", [simulated("simulated", (480, 320))])
    assert checks["told"] == "The style could not be saved" and checks["applied"] is True


def test_pairing_code_carries_the_vpn_address(config_gui):
    import urllib.parse
    from gui.android_page import pairing_url
    status = {"server_id": "a" * 32, "name": "PC", "fingerprint": "fp", "port": 7717,
              "addresses": [{"iface": "enp7s0", "address": "192.168.0.235", "kind": "lan"},
                            {"iface": "tailscale0", "address": "100.109.119.104", "kind": "vpn"},
                            {"iface": "enp10s0u4", "address": "192.168.7.1", "kind": "lan"},
                            {"iface": "zt0", "address": "172.29.133.40", "kind": "vpn"},
                            {"iface": "zt1", "address": "192.168.193.137", "kind": "vpn"}]}
    query = urllib.parse.parse_qs(urllib.parse.urlparse(pairing_url(status, "t" * 16, "s")).query)
    assert query["a"][0].split(",")[:2] == ["192.168.0.235", "100.109.119.104"]
    assert len(query["a"][0].split(",")) == 5


@pytest.mark.parametrize("libadwaita", ["1.6", "1.7+"])
def test_kojiro_inspector_builds_on_every_supported_libadwaita(config_gui, monkeypatch, libadwaita):
    """Adw.InlineViewSwitcher only exists from libadwaita 1.7; the package asks for 1.6."""
    # Gtk.init_check() can report success without a display and the widgets then
    # crash the whole run (segfault), so the display is checked too.
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("no display for GTK")
    import kojiro_page
    from gi.repository import Adw, Gdk, Gtk
    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        pytest.skip("no display for GTK")

    class Adw16:
        def __getattr__(self, name):
            if name.startswith("InlineViewSwitcher"):
                raise AttributeError(name)
            return getattr(Adw, name)
    if libadwaita == "1.6":
        monkeypatch.setattr(kojiro_page, "Adw", Adw16())
    page = kojiro_page.KojiroPage.__new__(kojiro_page.KojiroPage)
    page._refresh_advanced = lambda: None
    box = page._inspector()
    switcher = box.get_first_child()
    expected = "ViewSwitcher" if libadwaita == "1.6" else "InlineViewSwitcher"
    assert type(switcher).__name__ == expected
    assert page.inspector.get_pages().get_n_items() == 6


def test_theme_signature_follows_only_relevant_keys(config_gui):
    from bsmd import themes
    from gui.theme_gallery import theme_signature
    values = settings.defaults()
    info = themes.REGISTRY["planet"]
    base = theme_signature(values, info)
    assert theme_signature(dict(values, std_scheme="nord"), info) == base       # another theme's option
    assert theme_signature(dict(values, planet_accent="red"), info) != base


ANDROID_STATUS = {"android": {
    "ready": True, "listening": True, "network": True, "port": 7717, "error": None,
    "server_id": "0123456789abcdef0123456789abcdef", "name": "Test PC", "fingerprint": "A" * 43,
    "addresses": [{"iface": "eth0", "address": "192.168.1.20"}], "pairing_open": False,
    "requests": [{"request": "0011223344556677", "name": "Tablet", "model": "Lenovo Tab", "code": "123456",
                  "transport": "wifi", "address": "192.168.1.30", "expires_in_s": 90}],
    "paired": [{"display_id": "android-0123456789ab", "name": "Galaxy S24", "model": "SM-S921B",
                "manufacturer": "samsung", "paired_at": 1, "last_seen": time.time(), "last_transport": "wifi"}],
    "connected": [{"display_id": "android-0123456789ab", "transport": "wifi", "address": "192.168.1.31",
                   "in_use": True, "bytes_in": 10, "bytes_out": 2000}],
    "counters": {}}}


def android_display():
    entry = simulated("android-0123456789ab", (1280, 576))
    entry["settings"] = {"theme": "kojiro"}         # chosen on the phone (touch), not in settings.json
    entry.update(name="Galaxy S24", source={"profile": "android", "name": "Galaxy S24", "transport": "android"},
                 device={"driver": "android", "model": "samsung SM-S921B", "width": 1280, "height": 576,
                         "location": "wifi 192.168.1.31",
                         "details": {"android": "14", "app": "1.0.0", "screen": "2340x1080", "density_dpi": 450,
                                     "transport": "wifi", "address": "192.168.1.31", "tls": True}},
                 capabilities={"brightness": True, "partial_update": True, "encoding": "rgb888+zlib/jpeg",
                               "orientation": "device", "touch": "single"})
    return entry


@needs_gui
def test_android_in_my_displays(tmp_path):
    pytest.importorskip("qrcode")
    checks = drive(tmp_path, "android", [simulated("simulated", (480, 320)), android_display()], ANDROID_STATUS)
    assert checks["android_group"] is True and checks["android_card"] is True
    assert checks["android_card_title"] == "Galaxy S24"
    assert "Kojiro" in checks["android_card_subtitle"]        # the theme the phone really shows
    assert checks["android_request_rows"] == [1, 1]         # one request, one paired phone
    code, advice = checks["android_request_text"].split("\n")
    assert code.startswith("Code 123 456") and "confirm it there first" in advice
    assert "192.168.1.20" in checks["android_state"]
    assert checks["android_approve_sent"] == ["android_approve"]
    assert checks["android_detail"] is True
    assert "Wi-Fi" in checks["android_connection"] and "TLS" in checks["android_protocol"]
    assert checks["android_qr"] is True and "192.168.1.20:7717" in checks["android_address"]
    assert checks["android_pair_open"] is True and checks["android_secret_not_in_status"] is True
    assert checks["android_pair_closed"] is True
    assert "releases/latest/download/big-screen-monitor-display.apk" in checks["android_steps"]
    assert 0 < checks["android_steps_width"] <= 560 - 48


@needs_gui
def test_options_reach_the_open_window(tmp_path):
    checks = drive(tmp_path, "second_start", [simulated("simulated", (480, 320))], ANDROID_STATUS)
    assert checks["page"] == [0, "diagnostics"]
    assert checks["add_android"] == [0, "displays", True]
    assert checks["unknown_page"][0] == 1 and "no-such-page" in checks["unknown_page"][1]
    assert checks["no_value"][0] == 1 and "--page" in checks["no_value"][1]
    assert "Traceback" not in checks["unknown_page"][1] + checks["no_value"][1]
    assert "--add-android" in checks["help"][1] and "--page" in checks["help"][1]


@needs_gui
def test_player_page_follows_the_player(tmp_path):
    checks = drive(tmp_path, "player", [simulated("simulated", (480, 320))])
    assert checks["without_a_bus"] == [False, False]
    assert checks["fits_wide"] is True and checks["minimum_width"] <= 360
    assert checks["whole_name_in_tooltip"] is True and checks["player_listed"] is True
    assert checks["enabled"] == checks["offered_again"] == [True, "Next"]
    assert checks["not_offered"] == [False, "Not available for this media"]
    assert checks["problem"] == [True, "This control is not available for the current media."]
    assert checks["problem_gone"] is False
    assert checks["shortcuts"] == ["play_pause", "previous", "next", "volume_up", "volume_down", "mute"]
    assert checks["wrong_colour"] == ["", True, True] and checks["colour"] == ["#aabbcc", False]
    assert checks["text_limit"] is True


@needs_gui
def test_window_out_of_sight_rests(tmp_path):
    checks = drive(tmp_path, "unseen", [simulated("simulated", (480, 320))])
    assert (checks["scans_per_status"], checks["scans_per_plug"], checks["scans_per_other_event"]) == (0, 1, 0)
    assert checks["awake"][0] is True
    assert checks["asleep"] == [False, False, False]
    assert checks["status_unread"] is True
    assert checks["back_at_once"] == [999, True, True]
    assert checks["sensors_rest_without_themes"] is False


@needs_gui
def test_home_keeps_the_choice_and_tells_states_apart(tmp_path):
    checks = drive(tmp_path, "home", [turing("usb-1-2"), turing("usb-1-3")])
    assert checks["choice_kept"] == [["Panel usb-1-3", ""], 2]
    assert checks["failed"] == checks["failed_with_unknown_device"] == "The display is not responding"
    assert checks["focus_kept"] is True
    assert checks["disconnected"] == "The display is not connected"
    assert checks["stale"] == ["No display connected", "The monitor service is not running", "Service stopped"]


@needs_gui
def test_screen_rest_is_set_and_tried(tmp_path):
    def state(**changes):
        return dict({"phase": "normal", "trial": False, "brightness": 70, "dimming": "backlight", "clock": True,
                     "last_return_ms": None}, **changes)
    displays = [dict(simulated(f"usb-1-{port}", (480, 320)), name=name, rest=rest) for port, (name, rest) in enumerate((
        ("backlight", state()), ("picture", state(dimming="picture")),
        ("numbers", state(dimming=None, clock=False)), ("absent", None)), 1)]
    checks = drive(tmp_path, "rest", displays, {"presence": {"source": "none", "reason": "no_protocol",
                                                             "idle": False}}, {"rest_enabled": False})
    assert checks["hint"] == "New: screen rest" and checks["hint_opens"] == "rest"
    assert checks["usable_off"] == []
    assert checks["usable_gradual"] == ["after", "dim", "level", "ramp"]
    assert checks["usable_instant"] == ["after", "dim", "level"]
    assert checks["usable_keep"] == ["after", "dim"]
    assert checks["minutes_hidden"] is checks["minutes_shown"] is checks["replays"] is True
    assert checks["summary"] == "After 7 min, show SegmentCrew and reduce the brightness to 10% over 30 s"
    assert [(name, tested, usable) for name, _text, tested, usable in checks["displays"]] == [
        ("backlight", True, True), ("picture", True, True), ("numbers", False, True), ("absent", True, False)]
    assert "saves no power" in checks["displays"][1][1]
    assert checks["testing"] == "Testing · 10%"
    assert checks["sent"] == [{"action": "rest_test", "display": "usb-1-1"},
                              {"action": "rest_test_stop", "display": "usb-1-1"}]
    assert "do not rest" in checks["detection"]
    assert checks["follows"].startswith("Default: After 7 min")
    assert checks["own"] == {"rest_enabled": False, "rest_after": 7, "rest_dim": "gradual", "rest_brightness": 10,
                             "rest_ramp": 30, "rest_keep_playing": False}
    assert checks["own_usable"] is False and checks["default_untouched"] is True
    assert checks["follows_again"] == {} and checks["hint_gone"] is True


@needs_gui
def test_pairing_asks_only_on_a_click_and_shows_the_result(tmp_path):
    pytest.importorskip("qrcode")
    status = {"android": dict(ANDROID_STATUS["android"], requests=[])}
    checks = drive(tmp_path, "pairing", [simulated("simulated", (480, 320))], status)
    assert checks["refused"] == [["android_pair_open"], False, True]
    assert checks["accepted"] == [["android_pair_open"] * 2, True]
    assert checks["expired"] == [["android_pair_open"] * 2, False, True]
    assert checks["request_in_dialog"] == [True] * 4
    assert checks["expired_ticket_not_closed"] == ["android_pair_open"] * 2
    assert checks["home_card"] == [True, "R&D <b>phone</b> wants to connect"]
    assert checks["request_focused"] == ["displays", "Refuse"]
    assert checks["added"] == [True, False, True]
    assert checks["used_ticket_not_closed"] == ["android_pair_open"] * 3
    assert checks["last_seen"] == ["last seen 2 h ago", "last seen 3 h ago"]
    assert checks["dialogs_freed"] == 0 and checks["open_ticket_closed"] == 4


def kojiro_panels():
    return [dict(simulated("wide", (480, 320)), name="Wide"), dict(simulated("tall", (600, 1024)), name="Tall")]


@needs_gui
def test_kojiro_layout_of_each_display(tmp_path):
    checks = drive(tmp_path, "kojiro_targets", kojiro_panels())
    assert checks["listed"] == [["All displays", "Tall (uses the common layout)", "Wide (uses the common layout)"],
                                ["Wide — 480x320", "Tall — 600x1024"]]
    assert checks["cancelled"] == [None, 0, {}]
    assert checks["created"] == ["wide", 2, [480, 320]]
    assert checks["only_that_display"] is True
    assert checks["cancel_keeps_the_canvas"] == ["wide", 2, 250]
    assert checks["back_to_common"] == [True, False, None, {}, 100]
    assert checks["own_layout_again"] == ["wide", 250]
    assert checks["plugged_later"] == [True, True, "wide"]
    assert checks["restored"] == [None, {}, 100]


@needs_gui
def test_kojiro_tabs_follow_the_layout(tmp_path):
    checks = drive(tmp_path, "kojiro_tabs", kojiro_panels())
    assert checks["undo_moves_the_slider"] == [300, 100, 300]
    assert checks["hidden_and_locked"] == [False, False, "view-conceal-symbolic", True, False]
    assert checks["layers_keep_their_rows"] is True
    assert checks["canvas"] == ["application", True]
    assert checks["preset_undone"] is True
    assert checks["full"] == [64, "Widget limit reached."]


@needs_gui
def test_kojiro_files_are_not_lost_in_silence(tmp_path):
    checks = drive(tmp_path, "kojiro_files", kojiro_panels())
    assert checks["damaged_named"] == "broken.json"
    assert checks["not_replaced"] == 100
    assert checks["preset_deleted_and_back"] == [True, "R&D <1>"]
    assert checks["errors"] == ["Could not export", "This file is not on this computer",
                                "This file is not on this computer", "The image could not be imported"]
    assert checks["wallpaper"] == [True, True, False, False]


@needs_gui
def test_kojiro_live_sends_the_last_change(tmp_path):
    assert drive(tmp_path, "kojiro_live", kojiro_panels())["last_change_saved"] == 180


@needs_gui
def test_kojiro_inspector_has_room_when_narrow(tmp_path):
    for canvas, inspector in drive(tmp_path, "kojiro_narrow", kojiro_panels())["heights"].values():
        assert canvas >= 180 and inspector >= 200


def test_thumbnails_wait_for_the_first_readings(config_gui):
    readings, drawn = threading.Event(), threading.Event()
    thumbnailer = config_gui.ui.Thumbnailer(readings)
    thumbnailer.request(("theme",), drawn.set, lambda _texture: None)
    assert not drawn.wait(0.3)
    readings.set()
    assert drawn.wait(5)
    thumbnailer.stop()


@needs_gui
def test_icons_come_with_gtk():
    """An icon Adwaita lacks shows as a broken picture for whoever uses no other theme."""
    root = "/usr/share/icons/Adwaita"
    shipped = {name[:-4] for _folder, _folders, names in os.walk(root) for name in names}
    used = set()
    for folder, _folders, names in os.walk(APP):
        for name in names:
            if name.endswith(".py"):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    used.update(re.findall(r'"([a-z0-9-]+-symbolic)"', handle.read()))
    assert len(used) > 40 and used <= shipped


def test_report_text_has_version_checks_and_journal(config_gui, monkeypatch, tmp_path):
    from bsmd import __version__
    monkeypatch.setattr(config_gui.diagnostics, "run_checks",
                        lambda: {"checks": [], "status": {"state": "healthy"}})
    monkeypatch.setattr(config_gui.diagnostics, "format_report", lambda report: "CHECKS")
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="journal line\n")
    monkeypatch.setattr(config_gui.subprocess, "run", fake_run)
    text = config_gui.ConfigWindow._report_text(journal_lines=80)
    assert text.startswith(f"Big Screen Monitor Display {__version__}")
    assert "CHECKS" in text and '"state": "healthy"' in text and "journal line" in text
    assert calls[0][:5] == ["journalctl", "-u", config_gui.SERVICE_NAME, "-n", "80"]


def test_issue_links_point_to_the_project():
    from bsmd import ISSUES_NEW_URL, PROJECT_URL
    assert ISSUES_NEW_URL == PROJECT_URL + "/issues/new/choose"
    templates = os.path.join(HERE, "..", ".github", "ISSUE_TEMPLATE")
    assert {"1-hardware.yml", "2-bug.yml", "3-feature.yml", "config.yml"} <= set(os.listdir(templates))
