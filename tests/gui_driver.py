"""Drives the real configuration window and reports what it observed (JSON).

Run by tests/test_gui.py inside ``dbus-run-session`` with a temporary
settings file (BSM_CONFIG), a fake service status (BSM_STATUS), memory
GSettings and private XDG directories. Never touches the desktop or /etc.

    python3 tests/gui_driver.py APP_DIR SCENARIO
"""

import copy
import errno
import gc
import glob
import json
import os
import socket
import subprocess
import sys
import time
import traceback

APP, SCENARIO = sys.argv[1], sys.argv[2]
sys.path.insert(0, APP)

import config_gui  # noqa: E402
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from bsmd import settings  # noqa: E402
from bsmd.displays import discovery, registry  # noqa: E402

# The displays come from the fake status only: whatever is plugged into the
# machine running the tests must not appear (an unidentified USB device made
# the "needs your choice" card show up and failed the dashboard checks).
scans = []
discovery.scan_usb = lambda sysfs=None: scans.append(time.monotonic()) or []
udev, _announcements = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
_announcements.setblocking(False)
discovery.udev_events = lambda: _announcements

context = GLib.MainContext.default()
result = {"errors": [], "checks": {}}
_hook = sys.excepthook


def excepthook(kind, value, tb):
    result["errors"].append("".join(traceback.format_exception(kind, value, tb))[-1500:])
    _hook(kind, value, tb)


sys.excepthook = excepthook


def pump(seconds):
    end = time.monotonic() + seconds
    status = os.environ.get("BSM_STATUS")
    if SCENARIO != "stopped" and status and os.path.exists(status):
        os.utime(status)                    # a running service rewrites it every 2 s
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.003)


def pump_until(condition, timeout=10.0):
    """Wait for work another thread finishes; the check that follows says whether it did."""
    end = time.monotonic() + timeout
    while not condition() and time.monotonic() < end:
        pump(0.05)


def applied(window):
    """Wait for Apply to finish: the settings are synced to the disk, which may be busy."""
    pump(0.2)
    deadline = time.monotonic() + 20
    while window.apply_spinner.get_visible() and time.monotonic() < deadline:
        pump(0.1)
    pump(0.5)


def until(condition):
    """Wait for what the window notices by itself, at its next check of the file (2 to 3 s)."""
    deadline = time.monotonic() + 10
    while not condition() and time.monotonic() < deadline:
        pump(0.2)
    return condition()


def check(name, value):
    result["checks"][name] = value


def saved_value(key):
    with open(os.environ["BSM_CONFIG"], encoding="utf-8") as handle:
        return json.load(handle).get(key)


def report(change):
    """The service reports ``change(status)`` next; waits until the window has read it."""
    path = os.environ["BSM_STATUS"]
    with open(path, encoding="utf-8") as handle:
        status = json.load(handle)
    change(status)
    settings.atomic_write_json(path, status)
    pump(2.5)


def widgets(root):
    """Every widget below ``root``, in the order they are drawn."""
    child = root.get_first_child()
    while child is not None:
        yield child
        yield from widgets(child)
        child = child.get_next_sibling()


def row(root, title):
    """The preferences row called ``title``."""
    return next(w for w in widgets(root) if isinstance(w, Adw.PreferencesRow) and w.get_title() == title)


def press(root, label):
    """Click the button called ``label`` below ``root``."""
    next(w for w in widgets(root) if isinstance(w, Gtk.Button) and w.get_label() == label).emit("clicked")


def choose(combo, label):
    """Pick ``label`` in a drop-down row."""
    options = [combo.get_model().get_string(index) for index in range(combo.get_model().get_n_items())]
    combo.set_selected(options.index(label))


def choice(combo):
    return combo.get_selected_item().get_string()


def frames(window):
    return sum(entry["renderer"].frames for entry in window._previews)


def run_main(window):
    pump(1.5)
    check("sections", window.section_keys())
    built = []
    for key in window.section_keys():
        window.show_section(key)
        pump(0.8)
        built.append(key in window.sections and window.content_stack.get_visible_child_name() == key)
    check("all_sections_built", all(built))
    sliders = [w for w in widgets(window) if isinstance(w, Gtk.Scale)]
    check("sliders_leave_the_wheel", len(sliders) > 10 and not any(
        isinstance(c, Gtk.EventControllerScroll) and c.get_propagation_phase() != Gtk.PropagationPhase.NONE
        for scale in sliders for c in scale.observe_controllers()))
    check("collapsed_at_default_width", window.split.get_collapsed())

    # Unfocused window: the visible preview shows a still frame and does not animate.
    window.show_section("brother_away")
    pump(1.5)
    real_focused = window._focused
    window._focused = lambda: False
    window._focus_changed()
    pump(0.5)
    before = frames(window)
    pump(1.5)
    check("unfocused_preview_still", frames(window) <= before + 1 and frames(window) > 0)
    window._focused = real_focused                  # BSM_PREVIEW_ALWAYS: behave as focused
    window._focus_changed()
    # Previews only render while visible.
    pump(1.0)
    before = frames(window)
    pump(1.0)
    check("visible_preview_renders", frames(window) > before)
    window.show_section("preferences")
    pump(0.6)
    before = frames(window)
    pump(1.5)
    check("hidden_previews_idle", frames(window) <= before + 1)      # the frame being drawn when it was hidden
    check("renderers_inactive", not any(e["renderer"].active for e in window._previews))
    trays = window.preferences_page.trays
    check("tray_switches", sorted(trays.rows) == ["big-screen-monitor-deepcool", "big-screen-monitor-tray"]
          and not any(row.get_active() for row in trays.rows.values()))
    # Window open with Preferences already built: the tray switched on by the
    # first-run offer must show on its switch (host and start simulated here).
    from gui import preferences_page, tray_settings
    from traykit import autostart, session
    saved = (session.qt_available, session.tray_host_available, session.start, window.status)
    session.qt_available, session.tray_host_available = (lambda: True), (lambda: True)
    session.start = lambda app_id: True
    os.environ.pop("BSM_NO_TRAY_START", None)
    window.status = {"displays": [{"id": "usb-1-2", "source": {"profile": "turing_rev_a"},
                                   "capabilities": {"output": "raster"}}]}
    tray_settings.ensure_running(window, preferences_page.load_gui_settings, preferences_page.save_gui_settings)
    pump(0.2)
    check("tray_switch_follows_window_open", trays.rows["big-screen-monitor-tray"].get_active()
          and not trays.rows["big-screen-monitor-deepcool"].get_active())
    autostart.disable("big-screen-monitor-tray")
    load, save = preferences_page.load_gui_settings, preferences_page.save_gui_settings

    def offer(done):
        data = load()
        data[session.OFFER_KEY] = done
        save(data)

    # A cooler plugged in after the window opened gets the first-run offer too.
    offer(False)
    window.tray_kinds = set()
    window.status = {"displays": [{"id": "usb-1-3", "source": {"profile": "deepcool_ak"},
                                   "capabilities": {"output": "segment"}}]}
    tray_settings.status_changed(window, load, save)
    pump(0.2)
    check("tray_offer_follows_new_device", autostart.is_enabled("big-screen-monitor-deepcool")
          and trays.rows["big-screen-monitor-deepcool"].get_active() and load()[session.OFFER_KEY] is True)
    trays._updating = True
    trays.rows["big-screen-monitor-deepcool"].set_active(False)
    trays._updating = False
    autostart.disable("big-screen-monitor-deepcool")
    # A switch flipped before any offer is the user's choice: no offer afterwards.
    offer(False)
    saved_send = session.send

    class Launch:
        def __init__(self):
            self.alive, self.terminated = True, False

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.terminated, self.alive = True, False

    launch = Launch()
    session.start = lambda app_id: launch
    session.send = lambda app_id, command: False          # still starting: no socket yet
    switch = trays.rows["big-screen-monitor-tray"]
    switch.set_active(True)
    switch.set_active(False)
    check("tray_switch_is_a_choice", load()[session.OFFER_KEY] is True
          and not autostart.is_enabled("big-screen-monitor-tray"))
    # Switched off while it was starting: it is ended, not left running.
    trays._stop_launch("big-screen-monitor-tray", 1)
    check("tray_switch_off_while_starting", launch.terminated and "big-screen-monitor-tray" not in trays.launches)
    session.send = saved_send
    session.qt_available, session.tray_host_available, session.start, window.status = saved
    os.environ["BSM_NO_TRAY_START"] = "1"
    trays.refresh()

    # Edit -> pending bar -> apply -> saved.
    window.show_section("home")
    pump(0.3)
    check("bar_hidden_initially", not window.pending_revealer.get_reveal_child())
    window._set("std_scheme", "nord")
    check("bar_shown_after_edit", window.pending_revealer.get_reveal_child())
    check("apply_enabled", window.apply_button.get_sensitive())
    window._apply()
    applied(window)
    check("applied_value_saved", saved_value("std_scheme") == "nord")
    check("bar_hidden_after_apply", not window.pending_revealer.get_reveal_child())

    # Discard.
    window._set("std_scheme", "dracula")
    window._revert()
    pump(0.3)
    check("discard_restores", window.values["std_scheme"] == "nord" and saved_value("std_scheme") == "nord")

    # Shared controls stay in sync (dashboard brightness and the defaults group).
    window._set("brightness", 35)
    scales = [w for w, extra in window._widgets["brightness"] if extra == "scale"]
    check("brightness_controls", len(scales))
    check("brightness_synced", all(int(s.get_value()) == 35 for s in scales))
    window._revert()

    # Restore defaults: nothing saved until Apply.
    window._set("std_scheme", "solarized")
    window._apply()
    applied(window)
    window._restore()
    pump(0.3)
    check("restore_loads_defaults", window.values["std_scheme"] == settings.defaults()["std_scheme"])
    check("restore_not_saved", saved_value("std_scheme") == "solarized")
    window._revert()

    # Theme gallery: every card, every detail page, "Use this theme".
    window.show_section("themes")
    pump(2.5)
    gallery = window.theme_gallery
    check("theme_cards", sorted(gallery.grid.cards))
    textured = 0
    for card in gallery.grid.cards.values():
        textured += card.picture.get_paintable() is not None
    check("theme_thumbnails", textured)
    for theme_id in gallery.grid.cards:
        gallery.open_theme(theme_id)
        pump(0.4)
        window.sections["themes"].pop()
        pump(0.2)
    gallery.open_theme("planet")
    gallery.open_theme("planet")        # double activation
    pump(0.3)
    gallery._use("planet")
    check("use_theme_selects", window.values["theme"] == "planet")
    window.sections["themes"].pop()
    gallery.search.set_text("stacked")       # a word of the card, not of the description
    pump(0.5)
    visible = [key for key, card in gallery.grid.cards.items() if card.get_parent().get_child_visible()]
    check("search_filters", (visible, gallery.empty.get_visible()) == (["gkrellm"], False))
    gallery.search.set_text("")
    window._revert()

    # Brother Away stories.
    window.show_section("brother_away")
    pump(2.5)
    page = window.brother_away_page
    check("story_cards", len(page.grid.cards))
    check("story_thumbnails", sum(c.picture.get_paintable() is not None for c in page.grid.cards.values()))
    seeks = []
    theme = page.renderer.theme
    original_seek = theme.debug_seek
    theme.debug_seek = lambda *args, **kwargs: (seeks.append(args[1] if len(args) > 1 else None),
                                                original_seek(*args, **kwargs))
    page.play("ufo")
    pump(1.0)
    check("story_queued", seeks == ["ufo"] and "ufo" not in page.live.caption.get_label())

    # Big Media Player.
    window.show_section("big_media_player")
    pump(2.0)
    media = window.media_page
    check("skin_cards", len(media.grid.cards))
    media._on_skin_card("big_wave")
    check("skin_selected", window.values["bmp_skin"] == "big_wave")
    media.open_options()
    pump(0.6)
    check("media_options_page", window.sections["big_media_player"].get_visible_page() is media.options_page)
    window.sections["big_media_player"].pop()
    window._revert()

    # Displays (fake status: two simulated panels).
    window.show_section("displays")
    pump(2.0)
    displays = window.displays_page
    check("display_cards_include_status", all(d in displays.grid.cards for d in ("simulated", "simulated-1")))
    displays.open_display("simulated-1")
    pump(0.6)
    check("display_detail_open", window.sections["displays"].get_visible_page() is displays.details["simulated-1"])
    displays._set("simulated-1", "theme", "planet")
    check("display_override", window.values["displays"]["simulated-1"]["theme"] == "planet")
    window._revert()

    # Dashboard with two displays.
    window.show_section("home")
    pump(0.6)
    check("dashboard_selector_visible", window.dashboard.display_combo.get_visible())
    check("dashboard_state_hidden", not window.dashboard.state_card.get_visible())

    # Kojiro activity follows the section.
    window.show_section("kojiro")
    pump(0.8)
    check("kojiro_active", window.kojiro_page.worker.active)
    window.show_section("performance")
    pump(0.3)
    check("kojiro_inactive", not window.kojiro_page.worker.active)
    window.profile_buttons["economy"].set_active(True)
    check("profile_card_sets_value", window.values["performance_profile"] == "economy")
    window._revert()
    check("profile_card_reverted", window.profile_buttons["auto"].get_active())

    window.close()
    pump(0.5)
    check("renderers_stopped", all(e["renderer"]._stop.is_set() for e in window._previews))
    check("status_timer_removed", window._closed)


def run_stopped(window):
    pump(1.5)
    window.show_section("home")
    pump(0.5)
    card = window.dashboard.state_card
    check("state_card_visible", card.get_visible())
    check("state_card_title", card.title.get_label())
    check("sidebar_status", window.status_label.get_label())
    window.show_section("diagnostics")
    pump(0.5)
    check("diag_card_title", window.diag_card.title.get_label())
    window.close()


def run_tools(window):
    """The tools of the Diagnostics page: one request at a time, and a report saved anywhere."""
    class Chosen:
        def __init__(self, file):
            self.file = file

        def save_finish(self, _result):
            return self.file

    calls = []
    config_gui.run_helper = lambda args: calls.append(args) or time.sleep(0.6) or (True, "")
    window._report_text = lambda *_args, **_kw: "report"
    pump(1.0)
    window.show_section("diagnostics")
    pump(0.5)
    check("device", [w.get_label() for w in widgets(window.diag_rows["device"]) if isinstance(w, Gtk.Label)])
    recover = row(window, "Recover the display now")
    for _click in range(3):
        if recover.get_sensitive():
            recover.activate()
        pump(0.1)
    check("held", not recover.get_sensitive())
    pump(1.0)
    check("asked", len(calls))
    check("free_again", recover.get_sensitive())
    export = row(window, "Export diagnostics")
    path = os.path.join(os.environ["XDG_CONFIG_HOME"], "R&D <1>.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    window._export_finish(Chosen(Gio.File.new_for_path(path)), None, export)
    pump(5.0)                           # the message of the recovery leaves first
    with open(path, encoding="utf-8") as handle:
        check("saved", handle.read())
    check("saved_told", [w.get_label() for w in widgets(window.toasts) if isinstance(w, Gtk.Label)
                         and w.get_label().startswith("Report saved")])
    window._export_finish(Chosen(Gio.File.new_for_uri("nowhere://phone/report.txt")), None, export)
    pump(0.5)
    dialog = window.get_visible_dialog()
    check("failure_told", dialog.get_heading() if dialog else "")
    window.close()


def run_narrow(window):
    pump(1.5)
    check("width", window.get_width())
    check("collapsed", window.split.get_collapsed())
    check("adaptive_narrow", config_gui.ui.ADAPTIVE.narrow)
    window.show_section("themes")
    pump(1.0)
    window.theme_gallery.open_theme("standard")
    pump(1.0)
    check("min_width_fits", window.get_width() <= 420)
    window.close()


def run_deepcool(window):
    """A DeepCool cooler (telemetry device, no pixels) next to a simulated panel."""
    pump(1.5)
    window.show_section("displays")
    pump(2.0)
    displays = window.displays_page
    card = displays.grid.cards.get("usb-3-2")
    check("cooler_card", card is not None)
    pump(1.5)
    check("cooler_card_text", card.subtitle.get_label() if card else "")
    check("cooler_card_thumbnail", bool(card and card.picture.get_paintable() is not None))
    rival = [{"kind": "process", "name": "deepcool-cli", "pid": 7, "project": "x"}]
    config_gui.deepcool_page.conflicts.find_conflicts = lambda: list(rival)
    displays.open_display("usb-3-2")
    pump(0.8)
    page = displays.details.get("usb-3-2")
    detail = getattr(page, "deepcool", None)
    check("rival_told", detail.banner.get_revealed() and "deepcool-cli" in detail.banner.get_title())
    rival.clear()
    window.show_section("home")
    pump(0.3)
    window.show_section("displays")
    pump(0.5)
    check("rival_gone", not detail.banner.get_revealed())
    check("cooler_detail", detail is not None and window.sections["displays"].get_visible_page() is page)
    check("cooler_live_badge", detail.preview.badge.get_label() if detail else "")
    check("cooler_values", detail.values_row.get_subtitle() if detail else "")
    check("cooler_missing", detail.diag["missing"].get_subtitle() if detail else "")
    displays._set("usb-3-2", "dc_preset", "guardian")
    check("cooler_override", window.values["displays"]["usb-3-2"]["dc_preset"] == "guardian")
    report = json.loads(detail.diagnostics_text()) if detail else {}
    check("cooler_diagnostics", report.get("family") == "deepcool_ak_pro" and "rows" in report)
    window.show_section("diagnostics")
    window._show_report({"checks": [{"id": "display:usb-3-2", "title": "Display", "detail": "Waits", "ok": False,
                                     "severity": "warning", "fix": "reconnect", "display": "usb-3-2"}]}, None)
    widgets = [window._result_rows[0]]
    while widgets and not (isinstance(widgets[0], Gtk.Button) and widgets[0].get_label()):
        widget = widgets.pop(0)
        widgets.extend(widget.observe_children())
    widgets[0].emit("clicked")
    spool = os.path.join(os.path.dirname(os.environ["BSM_STATUS"]), "commands")
    pump_until(lambda: glob.glob(os.path.join(spool, "*.json")))
    check("diagnose_reconnect", [json.load(open(path)) for path in glob.glob(os.path.join(spool, "*.json"))])
    window._revert()
    closed = page.weak_ref()
    del page, detail
    displays.open_display("simulated")
    pump(0.6)
    gc.collect()
    check("cooler_page_freed", closed() is None)
    check("panel_detail_still_raster", displays.details["simulated"].deepcool is None)
    window.show_section("home")
    pump(0.5)
    dashboard = window.dashboard
    index = [display_id for display_id, _name in dashboard._names].index("usb-3-2")
    dashboard.display_combo.set_selected(index)
    pump(2.5)
    renderer = window.renderer_of(dashboard.preview)
    check("dashboard_face", renderer.face is not None and renderer.frames > 0)
    check("dashboard_resolution", dashboard.rows["resolution"].get_subtitle())
    window.close()


def run_android(window):
    """An Android phone next to a simulated panel; a pairing request waiting."""
    pump(1.5)
    window.show_section("displays")
    pump(2.0)
    displays = window.displays_page
    group = displays.android
    check("android_group", group.group.get_visible())
    card = displays.grid.cards.get("android-0123456789ab")
    check("android_card", card is not None)
    check("android_card_title", card.title.get_label() if card else "")
    check("android_card_subtitle", card.subtitle.get_label() if card else "")
    check("android_request_rows", (len(group.requests.rows), len(group.paired_rows)))
    request = next(iter(group.requests.rows.values()))
    check("android_request_text", request.get_subtitle())
    check("android_state", group.state_row.get_subtitle())
    spool = os.path.join(os.path.dirname(os.environ["BSM_STATUS"]), "commands")
    press(request, "Allow")
    pump_until(lambda: glob.glob(os.path.join(spool, "*.json")))
    sent = [json.load(open(path)) for path in sorted(glob.glob(os.path.join(spool, "*.json")))]
    check("android_approve_sent", [c.get("action") for c in sent])
    for path in glob.glob(os.path.join(spool, "*.json")):
        os.unlink(path)
    displays.open_display("android-0123456789ab")
    pump(0.8)
    page = displays.details.get("android-0123456789ab")
    check("android_detail", page is not None)
    check("android_connection", page.rows["connection"].get_subtitle() if page else "")
    check("android_protocol", page.rows["protocol"].get_subtitle() if page else "")
    group.open_pairing()
    pump(1.5)
    dialog = group.dialog
    check("android_qr", bool(dialog and dialog.picture.get_paintable() is not None and dialog.picture.get_visible()))
    check("android_address", dialog.address_row.get_subtitle() if dialog else "")
    check("android_steps", dialog.steps.get_label() if dialog else "")
    # the download URL wraps inside the 560 px dialog instead of widening it
    check("android_steps_width", dialog.steps.get_width() if dialog else -1)
    sent = [json.load(open(path)) for path in sorted(glob.glob(os.path.join(spool, "*.json")))]
    opened = [c for c in sent if c.get("action") == "android_pair_open"]
    check("android_pair_open", bool(opened) and len(opened[0].get("secret", "")) >= 22)
    status = open(os.environ["BSM_STATUS"]).read()
    check("android_secret_not_in_status", bool(opened) and opened[0]["secret"] not in status)
    dialog.dialog.close()
    pump(1.0)
    sent = [json.load(open(path)) for path in sorted(glob.glob(os.path.join(spool, "*.json")))]
    check("android_pair_closed", any(c.get("action") == "android_pair_close" for c in sent))
    window.close()


def run_home(window):
    """Home keeps the person's choice and focus, and tells the states of a display apart."""
    pump(1.5)
    window.show_section("home")
    dashboard = window.dashboard
    dashboard.display_combo.set_selected(1)
    pump(0.3)

    def shown():
        card = dashboard.state_card
        return dashboard.rows["name"].get_subtitle(), card.title.get_label() if card.get_visible() else ""

    first = json.load(open(os.environ["BSM_STATUS"], encoding="utf-8"))["displays"][0]
    report(lambda status: status["displays"].insert(0, dict(first, id="usb-1-1", name="Another")))
    check("choice_kept", (shown(), dashboard.display_combo.get_selected()))

    report(lambda status: status["displays"][2].update(state="failed"))
    check("failed", shown()[1])
    button = next(w for w in widgets(dashboard.state_card) if isinstance(w, Gtk.Button)
                  and w.get_label() == "Reconnect")
    button.grab_focus()
    report(lambda status: status["displays"][2].update(name="Renamed"))
    check("focus_kept", window.get_focus() is button and button.get_mapped())
    window.displays_page.unknown = [{"id": "usb-9-9"}]
    dashboard.update()
    check("failed_with_unknown_device", shown()[1])
    report(lambda status: status["displays"][2].update(state="disconnected", connected=False))
    check("disconnected", shown()[1])

    os.utime(os.environ["BSM_STATUS"], (time.time() - 60,) * 2)     # the service died and left its file
    end = time.monotonic() + 3
    while time.monotonic() < end:
        context.iteration(False)
        time.sleep(0.003)
    check("stale", (*shown(), window.status_label.get_label()))
    window.close()


def run_rest(window):
    """The screen rest: its hint, its controls, the test of one display and the values of its own."""
    pump(1.0)
    card = window.dashboard.state_card
    check("hint", card.title.get_label() if card.get_visible() else "")
    press(card, "Set Up")
    pump(1.0)
    page = window.rest_page
    rows = page.rows
    check("hint_opens", window.current_section)
    controls = {"after": rows.after, "dim": rows.dim, "level": rows.level, "ramp": rows.ramp}

    def usable():
        return sorted(name for name, control in controls.items() if control.is_sensitive())
    check("usable_off", usable())
    rows.enabled.set_active(True)
    check("usable_gradual", usable())
    choose(rows.dim, "Reduce at once")
    check("usable_instant", usable())
    choose(rows.dim, "Keep the brightness")
    check("usable_keep", usable())
    choose(rows.dim, "Reduce gradually")
    check("minutes_hidden", not rows.minutes.get_visible())
    choose(rows.after, "Other…")
    check("minutes_shown", rows.minutes.get_visible() and window.values["rest_after"] == 5)
    next(w for w in widgets(rows.minutes) if isinstance(w, Gtk.SpinButton)).set_value(7)
    check("summary", page.when.get_description())

    renderer = window.renderer_of(page.preview)
    pump_until(lambda: renderer.theme is not None)
    press(page.page, "Watch a Minute Change")
    pump_until(lambda: renderer.theme.replaying, 3)
    check("replays", renderer.theme.replaying)

    sent = []
    window.displays_page.run_helper = lambda args, payload=None: (sent.append(json.loads(payload)), (True, ""))[1]
    config_gui.runtime.SYSTEM_STATUS = os.environ["BSM_STATUS"]
    check("displays", [[r.get_title(), r.get_subtitle(), r.button.get_visible(), r.button.is_sensitive()]
                       for r in page.display_rows.values()])
    press(page.display_rows["usb-1-1"], "Test")
    pump_until(lambda: sent, 3)
    report(lambda status: status["displays"][0]["rest"].update(phase="resting", trial=True, brightness=10))
    check("testing", page.display_rows["usb-1-1"].get_subtitle().split("\n")[0])
    press(page.display_rows["usb-1-1"], "Stop")
    pump_until(lambda: len(sent) > 1, 3)
    check("sent", sent)
    check("detection", page.detection.get_subtitle())

    window._apply()
    applied(window)
    window.show_section("displays")
    window.displays_page.open_display("usb-1-1")
    pump(0.6)
    own = window.displays_page.details["usb-1-1"].rest
    check("follows", own.expander.get_subtitle())
    own.expander.set_enable_expansion(True)
    own.rows.enabled.set_active(False)
    check("own", window.values["displays"]["usb-1-1"])
    check("own_usable", own.rows.after.is_sensitive())
    check("default_untouched", window.values["rest_enabled"])
    own.expander.set_enable_expansion(False)
    check("follows_again", window.values.get("displays"))
    window.show_section("home")
    check("hint_gone", not window.rest_hint)
    window.close()


def run_unseen(window):
    """A window nobody sees does nothing; one that is seen looks for devices only when udev has news."""
    pump(2.5)
    window.show_section("displays")
    pump(1.0)
    looked = len(scans)
    report(lambda status: status.update(uptime_s=100))
    report(lambda status: status.update(uptime_s=102))
    check("scans_per_status", len(scans) - looked)
    udev.send(b"libudev\0ACTION=add\0SUBSYSTEM=hidraw\0")
    udev.send(b"libudev\0ACTION=add\0SUBSYSTEM=usb\0")
    pump(1.0)
    check("scans_per_plug", len(scans) - looked)
    udev.send(b"libudev\0ACTION=change\0SUBSYSTEM=power_supply\0")
    pump(1.0)
    check("scans_per_other_event", len(scans) - looked - 1)

    def suspend(suspended):
        window.is_suspended = lambda: suspended
        window.notify("suspended")
    check("awake", (window.collector.active, any(e["renderer"].active for e in window._previews)))
    window.show_section("kojiro")
    pump(0.5)
    suspend(True)
    check("asleep", (window.collector.active, window.kojiro_page.worker.active,
                     any(e["renderer"].active for e in window._previews)))
    before = window.status["uptime_s"]
    report(lambda status: status.update(uptime_s=999))
    check("status_unread", window.status["uptime_s"] == before)
    suspend(False)
    check("back_at_once", (window.status["uptime_s"], window.collector.active, window.kojiro_page.worker.active))
    window.show_section("performance")
    check("sensors_rest_without_themes", window.collector.active)
    window.close()


def run_style(window):
    pump(1.0)
    window.show_section("preferences")
    window.preferences_page.style_row.set_selected(2)
    pump(0.5)
    dialog = window.get_visible_dialog()
    check("told", dialog.get_heading() if dialog else "")
    check("applied", Adw.StyleManager.get_default().get_color_scheme() == Adw.ColorScheme.FORCE_DARK)
    window.close()


def run_second_start(window):
    """Options given while the window is open act on it; a wrong one is told to whoever typed it."""
    def start(*options):
        process = subprocess.Popen([sys.executable, os.path.join(APP, "config_gui.py"), *options],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        pump_until(lambda: process.poll() is not None, 30)
        pump(0.5)
        return process.returncode, process.stdout.read()
    pump(1.0)
    check("page", (start("--page", "diagnostics")[0], window.current_section))
    code = start("--add-android")[0]
    check("add_android", (code, window.current_section, window.displays_page.android.dialog is not None))
    check("unknown_page", start("--page", "no-such-page"))
    check("no_value", start("--page"))
    check("help", start("--help"))


def run_player(window):
    """The player page with a real MPRIS player on the bus, whose name is long and has markup in it."""
    from gi.repository import Gdk, Gio
    from mpris_fake import FakePlayer
    get_bus = Gio.bus_get_sync

    def no_bus(*_args):
        raise GLib.Error("no bus in this test")
    Gio.bus_get_sync = no_bus
    window.show_section("big_media_player")
    pump(1.5)
    media = window.media_page
    controls = [*media.buttons.values(), media.seek, media.volume, media.mute_button, media.player_row]
    check("without_a_bus", (any(control.get_sensitive() for control in controls), media.volume.get_draw_value()))

    Gio.bus_get_sync = get_bus
    connection = Gio.DBusConnection.new_for_address_sync(
        os.environ["DBUS_SESSION_BUS_ADDRESS"], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
    player = FakePlayer(connection, "bsmdtest", identity="R&D <b>Player</b> " + "with a long name " * 4)
    player.set_status("Playing")
    media.open_options()
    pump(0.5)
    window.sections["big_media_player"].pop()
    window.show_section("home")
    window.show_section("big_media_player")
    pump_until(lambda: "R&D" in media.np_state.get_label())
    pump(1.5)
    check("fits_wide", media.page.measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= 1100 - 280)
    config_gui.ui.ADAPTIVE.set_narrow(True)
    check("minimum_width", media.page.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
    config_gui.ui.ADAPTIVE.set_narrow(False)
    check("whole_name_in_tooltip", media.np_state.get_tooltip_text() == media.np_state.get_label())
    check("player_listed", "R&D <b>Player" in media.diag["dbus"].get_subtitle()
          and not media.diag["dbus"].get_use_markup())
    following = media.buttons["next"]
    check("enabled", (following.get_sensitive(), following.get_tooltip_text()))
    player.set_caps(CanGoNext=False)
    pump(1.5)
    check("not_offered", (following.get_sensitive(), following.get_tooltip_text()))
    media.command("next")
    pump(0.5)
    check("problem", (media.problem.get_mapped(), media.problem.get_label()))
    player.set_caps(CanGoNext=True)
    pump(1.5)
    check("offered_again", (following.get_sensitive(), following.get_tooltip_text()))
    media.command("next")
    pump(0.5)
    check("problem_gone", media.problem.get_mapped())

    sent = []
    media.command = lambda action, *_rest: sent.append(action)
    keys = [c for c in window.observe_controllers() if isinstance(c, Gtk.EventControllerKey)
            and c.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE]

    def press_all():
        for key in (Gdk.KEY_space, Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_m):
            for controller in keys:
                controller.emit("key-pressed", key, 0, Gdk.ModifierType.CONTROL_MASK)
    media.volume.grab_focus()
    press_all()
    window.show_section("themes")
    window.theme_gallery.search_button.set_active(True)
    press_all()
    check("shortcuts", sent)

    window.show_section("big_media_player")
    media.open_options()
    pump(0.5)
    accent, fixed = row(media.options_page, "Accent colour (#RRGGBB)"), row(media.options_page, "Fixed player")
    accent.set_text("banana")
    check("wrong_colour", (window.values["bmp_accent_color"], accent.has_css_class("error"),
                           "Not a colour" in accent.get_title()))
    accent.set_text("#aabbcc")
    check("colour", (window.values["bmp_accent_color"], accent.has_css_class("error")))
    fixed.set_text("x" * 500)
    check("text_limit", fixed.get_text() == window.values["bmp_player_fixed"] != "")
    window.close()


def run_pairing(window):
    """Adding a phone: nothing is asked without a click, and what happens is seen in the dialog."""
    import displays_page
    sent, answer = [], [(False, "refused by the test")]

    def send(command, _run_helper):
        sent.append(command["action"])
        return answer[0]
    displays_page.send_display_command = send
    pump(1.0)
    window.show_section("displays")
    pump(1.0)
    group = window.displays_page.android

    def shown(dialog):
        return [w.get_label() for w in widgets(dialog.dialog) if isinstance(w, Gtk.Label) and w.get_mapped()
                and w.get_label()]

    def code_shown(dialog):
        return dialog.picture.get_mapped() and dialog.picture.get_paintable() is not None

    group.open_pairing()
    pump(2.5)
    dialog = group.dialog
    check("refused", (list(sent), code_shown(dialog), "refused by the test" in shown(dialog)))
    answer[0] = (True, "")
    press(dialog.dialog, "Try Again")
    pump(1.0)
    check("accepted", (list(sent), code_shown(dialog)))
    dialog.expires = time.monotonic()
    pump(2.5)
    check("expired", (list(sent), code_shown(dialog), "This code expired" in shown(dialog)))

    request = {"request": "0011223344556677", "name": "R&D <b>phone</b>", "model": "Tab", "code": "123456",
               "transport": "wifi", "address": "192.168.1.30", "expires_in_s": 90}
    report(lambda status: status["android"].update(requests=[request]))
    texts = shown(dialog)
    check("request_in_dialog", ("R&D <b>phone</b> wants to connect" in texts,
                                any("123 456" in text for text in texts), "Allow" in texts, "Refuse" in texts))
    dialog.dialog.close()
    pump(0.5)
    check("expired_ticket_not_closed", list(sent))

    window.show_section("home")
    pump(0.5)
    card = window.dashboard.state_card
    check("home_card", (card.get_mapped(), card.title.get_label()))
    press(card, "See the Request")
    pump(0.5)
    check("request_focused", (window.current_section, window.get_focus().get_label()))
    report(lambda status: status["android"].update(requests=[]))

    group.open_pairing()
    pump(0.5)
    dialog = group.dialog
    phone = {"display_id": "android-aaaaaaaaaaaa", "name": "Mom & Dad", "last_seen": time.time() - 7300}
    report(lambda status: status["android"].update(paired=status["android"]["paired"] + [phone], pairing_open=False))
    texts = shown(dialog)
    check("added", ("Mom &amp; Dad added" in texts, code_shown(dialog), "Add Another" in texts))
    dialog.dialog.close()
    pump(0.5)
    check("used_ticket_not_closed", list(sent))
    subtitle = group.paired_rows["android-aaaaaaaaaaaa"].get_subtitle
    before = subtitle()
    phone["last_seen"] = time.time() - 3 * 3600 - 60
    report(lambda status: status["android"]["paired"].__setitem__(-1, phone))
    check("last_seen", (before.split(" · ")[-1], subtitle().split(" · ")[-1]))

    closed = []
    del dialog
    for _ in range(4):
        group.open_pairing()
        pump(0.4)
        closed.append(group.dialog.dialog.weak_ref())
        group.dialog.dialog.close()
        pump(0.4)
    gc.collect()
    pump(0.1)
    check("dialogs_freed", sum(ref() is not None for ref in closed))
    check("open_ticket_closed", sent.count("android_pair_close"))
    window.close()


def run_empty(window):
    """Service running, nothing detected: the first-use page offers the three ways forward."""
    pump(1.5)
    window.show_section("displays")
    pump(1.5)
    displays = window.displays_page
    check("empty_visible", displays.empty.get_visible())
    check("empty_actions", [button.get_label() for button in displays.empty_actions])
    displays.empty_actions[1].emit("clicked")          # "Use a Phone or Tablet": the pairing QR
    pump(1.0)
    dialog = getattr(displays.android, "dialog", None)
    check("pairing_dialog_opened", dialog is not None)
    if dialog is not None:
        dialog.dialog.close()
        pump(0.3)


def run_shared_file(window):
    """A tray app saves while the window is open and has pending changes."""
    path = os.environ["BSM_CONFIG"]
    pump(1.5)
    window._set("std_scheme", "nord")
    window.displays_page._set("simulated", "name", "Desk")
    settings.update({"brightness": 25, "displays": {"simulated": {"theme": "planet"}}}, path)
    pump(3.0)                                             # the window follows the file by itself
    check("follows_the_file", window.values["brightness"] == 25)
    scales = [w for w, extra in window._widgets["brightness"] if extra == "scale"]
    check("controls_follow", bool(scales) and all(int(s.get_value()) == 25 for s in scales))
    check("pending_kept", window.values["std_scheme"] == "nord" and window.apply_button.get_sensitive())
    settings.update({"brightness": 30}, path)             # and right before Apply, unseen
    window._apply()
    applied(window)
    saved = settings.read_file(path)[0]
    check("both_saved", (saved["brightness"], saved["std_scheme"], saved["displays"]))
    check("nothing_pending", not window.pending_revealer.get_reveal_child())
    before = copy.deepcopy(window.saved)
    window._restore()                                     # then every value put back by hand
    for key in settings.changes(window.values, before):
        if key != "displays":
            window._set(key, before[key])
    for key, value in before["displays"]["simulated"].items():
        window.displays_page._set("simulated", key, value)
    check("undone_by_hand", not window.pending_revealer.get_reveal_child())
    settings.update({"brightness": 45}, path)
    window._set("std_scheme", "dracula")
    window._apply()
    applied(window)
    saved = settings.read_file(path)[0]
    check("undone_restore_replaces_nothing", (saved["brightness"], saved["std_scheme"]))
    window._restore()
    window._apply()
    applied(window)
    check("restore_replaces_everything", settings.read_file(path)[0] == settings.defaults())
    window.close()


def run_damaged(window):
    path = os.environ["BSM_CONFIG"]
    settings.save(dict(settings.defaults(), theme="planet"), path)
    settings.save(dict(settings.defaults(), theme="planet", brightness=30), path)
    until(lambda: window.values["brightness"] == 30)
    check("banner_hidden", not window.damage_banner.get_revealed())
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(",")
    check("banner_shown", until(window.damage_banner.get_revealed))
    check("banner_button", window.damage_banner.get_button_label())
    window._set("std_scheme", "nord")
    window.damage_banner.emit("button-clicked")
    applied(window)
    saved = settings.read_file(path)[0]
    check("good_copy_and_edit_saved", (saved["theme"], saved["std_scheme"]))
    with open(path + ".damaged", encoding="utf-8") as handle:
        check("damaged_kept", handle.read().endswith(","))
    check("banner_gone", not window.damage_banner.get_revealed())
    good = settings.read_file(path)[0]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(",")
    check("banner_back", until(window.damage_banner.get_revealed))
    settings.atomic_write_json(path, dict(good, brightness=44))      # repaired by hand, unseen
    window._set("std_header", False)
    window._apply()
    applied(window)
    saved = settings.read_file(path)[0]
    check("repaired_file_is_kept", (saved["theme"], saved["brightness"], saved["std_header"]))
    window.close()


def run_unreadable(window):
    """The file is good but cannot be opened: nothing is offered in its place."""
    path = os.environ["BSM_CONFIG"]
    settings.save(dict(settings.defaults(), theme="planet"), path)
    until(lambda: window.values["theme"] == "planet")

    def open_as_the_person(file, *args, **kwargs):       # the tests may run as root, which opens any file
        if file == path and not os.stat(path).st_mode & 0o777:
            raise PermissionError(errno.EACCES, "refused by the test", path)
        return open(file, *args, **kwargs)

    settings.open = open_as_the_person
    window._set("std_scheme", "nord")
    os.chmod(path, 0)
    check("banner_shown", until(window.damage_banner.get_revealed))
    check("banner_title", window.damage_banner.get_title())
    check("banner_button", window.damage_banner.get_button_label())
    check("values_kept", (window.values["theme"], window.values["std_scheme"]))
    check("apply_closed", not window.apply_button.get_sensitive() and not window._apply())
    asked = []

    def run_helper(args):
        asked.append(args)
        os.chmod(path, 0o644)
        return True, ""

    config_gui.run_helper = run_helper
    window.damage_banner.emit("button-clicked")
    check("banner_gone", until(lambda: not window.damage_banner.get_revealed()))
    check("helper_asked", asked)
    check("file_untouched", settings.read_file(path)[0]["theme"] == "planet"
          and not os.path.exists(path + ".damaged"))
    check("apply_open", window.apply_button.get_sensitive())

    def failing_open(file, *args, **kwargs):
        if file == path:
            raise OSError(errno.EIO, "disk error", path)
        return open(file, *args, **kwargs)

    settings.open = failing_open
    settings.atomic_write_json(path, settings.defaults())
    check("disk_error_shown", until(window.damage_banner.get_revealed))
    check("disk_error_button", window.damage_banner.get_button_label() or "")
    os.unlink(path)
    settings.open = open
    check("missing_file_opens_apply", until(window.apply_button.get_sensitive))
    window.close()


def run_smartmonitor(window):
    """The panel's page shows and stores the values of this display, not the ones of all."""
    pump(1.5)
    window.show_section("displays")
    pump(1.0)
    displays = window.displays_page
    displays.open_display("usb-1-4")
    pump(0.5)
    page = displays.details["usb-1-4"]
    planet, scenes = row(page, "Planet: position of the globe"), row(page, "Brother Away: story scenes")
    songs = row(page, "Big Media Player: cover and title of every song")
    processes = row(page, "Standard: process list (snapshot every 30 minutes)")
    check("shown", (choice(planet), choice(scenes), songs.get_active(), processes.get_active()))

    def own():
        return dict(window.values["displays"].get("usb-1-4", {}))
    songs.set_active(False)
    check("songs_off", (own().get("sm_bmp_track_refresh"),
                        settings.merged(window.values, "usb-1-4")["sm_bmp_track_refresh"]))
    songs.set_active(True)
    check("songs_as_default", "sm_bmp_track_refresh" in own())
    processes.set_active(True)
    planet.set_selected(2)
    check("own_values", own())
    window.close()


def run_display_pages(window):
    """The page of a display follows its model, its values and its presence, and leaves nothing behind."""
    pump(1.0)
    window.show_section("displays")
    pump(1.0)
    displays, nav = window.displays_page, window.sections["displays"]
    displays.open_display("usb-1-2")
    pump(0.5)
    page = nav.get_visible_page()
    choose(row(page, "Model / protocol"), registry.get("turing_rev_c").name)
    pump(0.6)
    page = nav.get_visible_page()
    check("model_rows", [w.get_title() for w in widgets(page) if isinstance(w, Adw.ComboRow)].count("Panel size"))
    check("model_keeps_focus", row(page, "Model / protocol").get_focus_child() is not None
          or window.get_focus() is row(page, "Model / protocol"))

    choose(row(page, "Theme"), "Planet")
    choose(row(page, "Brightness"), "30%")
    row(page, "Name").set_text("Desk")
    check("edited", window.values["displays"]["usb-1-2"])
    window._revert()
    pump(0.6)
    page = nav.get_visible_page()
    check("discarded", (choice(row(page, "Theme")), choice(row(page, "Brightness")), row(page, "Name").get_text()))
    window._set("brightness", 20)
    pump(2.5)
    check("default_named", "20%" in row(page, "Brightness").get_subtitle())
    window._revert()

    def opened(display_id):
        window.show_section("home")
        window.dashboard.selected = display_id
        window.dashboard._open_display()
        pump(0.5)
        return nav.get_visible_page().get_title(), nav.get_navigation_stack().get_n_items()
    check("opened_from_home", [opened("usb-1-3"), opened("usb-1-2"), opened("usb-1-3"), opened("usb-1-3")])
    window.show_section("themes")
    window.theme_gallery.open_theme("planet")
    window.theme_gallery.open_theme("planet")
    pump(0.5)
    window.show_section("displays")

    pages = []
    for _ in range(6):
        for display_id in ("usb-1-2", "usb-1-3"):
            displays.open_display(display_id)
            pages.append(nav.get_visible_page().weak_ref())
            pump(0.3)
    previews = len(window._previews)
    nav.pop()
    pump(0.6)
    gc.collect()
    pump(0.2)
    check("closed_pages_freed", (sum(ref() is not None for ref in pages), previews - len(window._previews)))

    window.displays_page._set("usb-1-2", "name", "Desk")
    displays.open_display("usb-1-2")
    pump(0.5)
    page = nav.get_visible_page()
    check("present", (row(page, "Reconnect").get_sensitive(), page.forget.get_visible()))
    report(lambda status: status["displays"].pop(0))
    texts = [w.get_label() for w in widgets(page) if isinstance(w, Gtk.Label) and w.get_mapped()]
    check("gone", ("Not connected" in texts, "Working" in texts, row(page, "Reconnect").get_sensitive(),
                   page.forget.get_visible(), page.get_title()))
    row(page, "Forget This Display").emit("activated")
    pump(0.6)
    check("forgotten", (window.values["displays"], sorted(displays.grid.cards),
                        nav.get_visible_page() is displays.page))
    window.close()


def run_closing(window):
    """Closing with changes asks first; only a save that worked closes the window."""
    pump(1.0)
    window._set("std_scheme", "nord")
    window.close()
    pump(0.5)
    dialog = window.get_visible_dialog()
    check("asks", isinstance(dialog, Adw.AlertDialog) and not window._closed)
    check("default", dialog.get_default_response())
    dialog.close()                                     # what Escape does
    pump(0.5)
    check("escape_keeps", not window._closed and window.values["std_scheme"] == "nord")
    window.close()
    pump(0.3)
    window.close()                                     # again, with the question on screen
    pump(0.5)
    check("second_close_cancels", not window._closed and window.get_visible_dialog() is None)

    save = config_gui.save_changes
    config_gui.save_changes = lambda *args: (False, "refused by the test")
    window.close()
    pump(0.3)
    press(window.get_visible_dialog(), "Apply")
    applied(window)
    check("refused_save_keeps", not window._closed and window.values["std_scheme"] == "nord")
    window.get_visible_dialog().close()                # the error
    pump(0.5)
    config_gui.save_changes = save
    window.close()
    pump(0.3)
    press(window.get_visible_dialog(), "Apply")
    pump_until(lambda: window._closed, 20)
    check("saved_and_closed", window._closed and saved_value("std_scheme") == "nord")


def answer(window, response):
    """Close the open question with one of its answers."""
    dialog = window.get_visible_dialog()
    dialog.set_close_response(response)
    dialog.close()
    pump(0.4)


def tab(page, name):
    page.inspector.set_visible_child_name(name)
    return page._tabs[name][0]


def options(combo):
    return [combo.get_model().get_string(index) for index in range(combo.get_model().get_n_items())]


def toasts(window):
    """The confirmations shown from here on: (text, button's callback)."""
    shown = []
    window.toast = lambda text, action=None: shown.append((text, action and action[1]))
    return shown


def run_kojiro_targets(window):
    window.show_section("kojiro")
    pump(0.8)
    page, values = window.kojiro_page, window.values
    shown = toasts(window)
    common = copy.deepcopy(values["kojiro"])
    check("listed", (options(page.target_combo), options(page.size_combo)[:2]))

    page.target_combo.set_selected(1)
    pump(0.4)
    answer(window, "cancel")
    check("cancelled", (page.target_id, page.target_combo.get_selected(), values["displays"]))
    page.target_combo.set_selected(2)
    pump(0.4)
    answer(window, "copy")
    check("created", (page.target_id, page.target_combo.get_selected(), page.preview_size))
    page.state.set_section("wallpaper", "zoom", 250)
    check("only_that_display", values["kojiro"] == common
          and values["displays"]["wide"]["kojiro"]["wallpaper"]["zoom"] == 250)

    page.target_combo.set_selected(1)
    pump(0.4)
    answer(window, "cancel")
    check("cancel_keeps_the_canvas", (page.target_id, page.target_combo.get_selected(),
                                      page.state.config["wallpaper"]["zoom"]))

    general = tab(page, "general")
    back = row(general, "Use the common layout")
    offered = back.get_visible()
    back.emit("activated")
    pump(0.2)
    check("back_to_common", (offered, back.get_visible(), page.target_id, values["displays"],
                             page.state.config["wallpaper"]["zoom"]))
    shown[-1][1]()
    pump(0.2)
    check("own_layout_again", (page.target_id, values["displays"]["wide"]["kojiro"]["wallpaper"]["zoom"]))

    def plug(status):
        status["displays"].append(dict(status["displays"][0], id="late", name="Late",
                                       device={"model": "Late", "width": 1920, "height": 480}))
    report(plug)
    check("plugged_later", ("Late (uses the common layout)" in options(page.target_combo),
                            any(size.startswith("Late") for size in options(page.size_combo)), page.target_id))

    page.canvas.grab_focus()
    window._restore()
    page.state.select("cpu-1")
    pump(0.2)
    check("restored", (page.target_id, window.values["displays"], page.state.config["wallpaper"]["zoom"]))


def run_kojiro_tabs(window):
    window.show_section("kojiro")
    pump(0.8)
    page, state = window.kojiro_page, window.kojiro_page.state
    shown = toasts(window)
    background = tab(page, "background")
    zoom = next(w for w in widgets(row(background, "Zoom (%)")) if isinstance(w, Gtk.Scale))
    zoom.set_value(300)
    followed = [state.config["wallpaper"]["zoom"]]
    state.undo()
    followed += [zoom.get_value()]
    state.redo()
    check("undo_moves_the_slider", followed + [zoom.get_value()])

    state.select("cpu-1")
    element = tab(page, "element")
    visible, width = row(element, "Visible"), row(element, "Width")
    layers = [page._layer_rows["cpu-1"], page._layer_rows["gpu-1"]]
    layers[0].eye.emit("clicked")
    layers[0].lock.emit("clicked")
    check("hidden_and_locked", (state.widget("cpu-1")["visible"], visible.get_active(), layers[0].eye.get_icon_name(),
                                row(element, "Lock position").get_active(), width.get_sensitive()))
    layers[1].emit("activated")
    check("layers_keep_their_rows", [page._layer_rows["cpu-1"], page._layer_rows["gpu-1"]] == layers
          and layers[1].mark.get_visible() and not layers[0].mark.get_visible())
    check("canvas", (page.canvas.get_accessible_role().value_nick, "gpu-1" in page._selection_text()))

    before = copy.deepcopy(state.config)
    page._apply_preset("matrix")
    shown[-1][1]()
    check("preset_undone", state.config == before)
    while len(state.widgets()) < 64:
        state.add("text")
    page._act("duplicate")
    check("full", (len(state.widgets()), shown[-1][0]))


def run_kojiro_files(window):
    from bsmd.kojiro import store
    window.show_section("kojiro")
    pump(0.8)
    page, state = window.kojiro_page, window.kojiro_page.state
    shown, errors = toasts(window), []
    window._error = lambda heading, body: errors.append(heading)

    os.makedirs(store.presets_dir(), exist_ok=True)
    with open(os.path.join(store.presets_dir(), "broken.json"), "w", encoding="utf-8") as handle:
        handle.write("{")
    page._write_preset("R&D <1>")
    general = tab(page, "general")
    saved = row(general, "R&D <1>")
    check("damaged_named", row(general, "Files that could not be read").get_subtitle())
    page._confirm_replace_preset("R&D <1>")
    pump(0.4)
    state.set_section("wallpaper", "zoom", 222)
    answer(window, "cancel")
    _presets, _damaged = store.read_user_presets()
    path = _presets[0][1]
    check("not_replaced", store.load_preset_file(path)[1]["wallpaper"]["zoom"])
    next(w for w in widgets(saved) if w.get_tooltip_text() == "Delete preset").emit("clicked")
    gone = not os.path.exists(path)
    shown[-1][1]()
    check("preset_deleted_and_back", (gone, store.load_preset_file(path)[0]))

    class Picked:
        """What a file dialog hands over."""
        def __init__(self, path):
            self.path = path

        def save_finish(self, _result):
            return self

        open_finish = save_finish

        def get_path(self):
            return self.path

    page._export_to(Picked("/proc/nothing/layout.json"), None, False)
    page._export_to(Picked(None), None, False)
    page._import_chosen(Picked(None), None)
    real, store.normalize_image = store.normalize_image, lambda path: (_ for _ in ()).throw(OSError(28, "full"))
    page._import_chosen(Picked("/any.png"), None)
    pump_until(lambda: len(errors) == 4)
    store.normalize_image = real
    check("errors", errors)

    from PIL import Image
    picture = os.path.join(os.environ["XDG_CACHE_HOME"], "mine.png")
    os.makedirs(os.path.dirname(picture), exist_ok=True)
    Image.new("RGB", (64, 64), "red").save(picture)
    page._import_chosen(Picked(picture), None)
    pump_until(lambda: state.config["wallpaper"]["source"].startswith("user:"))
    source = state.config["wallpaper"]["source"]
    kept = store.wallpaper_path(source[5:])
    page._confirm_delete_wallpaper(source[5:])
    pump(0.4)
    named = "All displays" in window.get_visible_dialog().get_body()
    answer(window, "cancel")
    still = os.path.exists(kept)
    page._confirm_delete_wallpaper(source[5:])
    pump(0.4)
    answer(window, "remove")
    pump_until(lambda: state.config["wallpaper"]["source"] != source)
    while state.undo():
        if state.config["wallpaper"]["source"] == source:
            break
    check("wallpaper", (named, still, os.path.exists(kept), state.config["wallpaper"]["source"] == source))


def run_kojiro_live(window):
    window.show_section("kojiro")
    pump(0.8)
    page = window.kojiro_page
    release, save = [], config_gui.save_changes

    def slow(*args, **kwargs):
        while not release:
            time.sleep(0.02)
        return save(*args, **kwargs)
    config_gui.save_changes = slow
    page.live_switch.set_active(True)
    page.state.set_section("wallpaper", "zoom", 120)
    pump_until(window.apply_spinner.get_visible)
    page.state.set_section("wallpaper", "zoom", 180)
    pump(1.6)
    release.append(True)
    pump_until(lambda: saved_value("kojiro")["wallpaper"]["zoom"] == 180)
    check("last_change_saved", saved_value("kojiro")["wallpaper"]["zoom"])


def run_kojiro_narrow(window):
    window.show_section("kojiro")
    page = window.kojiro_page
    heights = {}
    for width in (360, 700):
        window.set_default_size(width, 720)
        pump(1.5)
        heights[width] = (page.canvas.get_height(), page.inspector.get_height())
    check("heights", heights)


def run_discarding(window):
    pump(1.0)
    window._set("std_scheme", "nord")
    window.close()
    pump(0.5)
    press(window.get_visible_dialog(), "Discard")
    pump(0.5)
    check("closed", window._closed and saved_value("std_scheme") == settings.defaults()["std_scheme"])


SCENARIOS = {name.removeprefix("run_"): function for name, function in list(globals().items())
             if name.startswith("run_")}
original = config_gui.ConfigWindow.__init__


def patched(self, *args, **kwargs):
    original(self, *args, **kwargs)
    if SCENARIO == "narrow":
        self.set_default_size(400, 800)

    def go(window):
        try:
            SCENARIOS[SCENARIO](window)
        except Exception:  # noqa: BLE001 - reported to the test
            result["errors"].append(traceback.format_exc()[-2000:])
        print("RESULT " + json.dumps(result), flush=True)
        os._exit(0)
    self.connect("map", lambda w: GLib.timeout_add(1, lambda: go(w) and False))


config_gui.ConfigWindow.__init__ = patched
config_gui.main([sys.argv[0]])
