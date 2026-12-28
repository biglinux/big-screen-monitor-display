#!/usr/bin/env python3
"""Big Screen Monitor Display - configuration window (GTK4 / libadwaita).

Layout (AshyWall design family): a sidebar with grouped sections, and a
content area where each section is an ``Adw.NavigationView`` (galleries
push detail pages). Sections are built the first time they are shown.

Editing model: every control edits ``self.values`` (a copy of the settings);
previews follow at once; a bar at the bottom shows pending changes, and
"Apply" sends only them to the polkit helper, which merges them into the file
(validated, atomic): the tray apps write the same file. A file changed by
another program is read again, keeping the pending changes. The service
reloads the file within a second, so nothing restarts.
"""

import copy
import json
import os
import subprocess
import sys
import threading
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ.setdefault("GSK_RENDERER", "cairo")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from bsmd import (APP_ID, APPLICATION_ID, ISSUES_NEW_URL, PROJECT_URL, SERVICE_NAME, __version__,  # noqa: E402
                  control, dashboard, diagnostics, runtime, settings, sound, telemetry, themes)
from bsmd.i18n import N_, _, ngettext  # noqa: E402
from displays_page import DisplaysPage  # noqa: E402
from gui import components as ui  # noqa: E402
from gui import deepcool_page, smartmonitor_view  # noqa: E402
from gui.brother_away_page import BrotherAwayPage  # noqa: E402
from gui.dashboard import Dashboard  # noqa: E402
from gui import tray_settings  # noqa: E402
from gui.preferences_page import PreferencesPage, apply_style, load_gui_settings, save_gui_settings  # noqa: E402
from gui.rest_page import RestPage, clock_group  # noqa: E402
from gui.theme_gallery import ThemeGallery  # noqa: E402

HELPER = "/usr/lib/big-screen-monitor-display/bsm-helper"
# (key, sidebar group, title, icon) in sidebar order.
SECTIONS = (
    ("home", N_("Overview"), N_("Home"), "go-home-symbolic"),
    ("displays", N_("Overview"), N_("My Displays"), "video-display-symbolic"),
    ("themes", N_("Customise"), N_("Theme Gallery"), "view-grid-symbolic"),
    ("kojiro", N_("Customise"), N_("Kojiro Design Studio"), "applications-graphics-symbolic"),
    ("big_media_player", N_("Customise"), N_("Big Media Player"), "audio-x-generic-symbolic"),
    ("brother_away", N_("Customise"), N_("Brother Away"), "weather-clear-symbolic"),
    ("rest", N_("Customise"), N_("Screen Rest"), "weather-clear-night-symbolic"),
    ("performance", N_("System"), N_("Performance"), "power-profile-performance-symbolic"),
    ("diagnostics", N_("System"), N_("Diagnostics"), "applications-engineering-symbolic"),
    ("preferences", N_("System"), N_("Preferences"), "preferences-system-symbolic"),
)
SECTION_TITLES = {key: title for key, _group, title, _icon in SECTIONS}
PREVIEW_SIZES = {"3.5": (480, 320), "5": (800, 480), "8.8": (480, 320), "2.1": (480, 480)}
# Expected effect of each profile (limits from the code, not measurements).
PROFILE_EFFECT = {
    "auto": N_("Up to {fps:g} frames per second in animated themes, less on slow serial panels, on battery or "
               "when the computer is busy. Hardware data every {telemetry:g} s."),
    "economy": N_("Up to {fps:g} frames per second; dashboards redrawn every {period:g} s; hardware data every "
                  "{telemetry:g} s. Lowest CPU use."),
    "balanced": N_("Up to {fps:g} frames per second; dashboards redrawn every {period:g} s; hardware data every "
                   "{telemetry:g} s."),
    "fluid": N_("Up to {fps:g} frames per second for smoother animation; dashboards every {period:g} s; hardware "
                "data every {telemetry:g} s. Uses more CPU."),
}
PROFILE_TITLE = {"auto": N_("Automatic"), "economy": N_("Economy"), "balanced": N_("Balanced"), "fluid": N_("Fluid")}
PROFILE_ICON = {"auto": "emblem-system-symbolic", "economy": "power-profile-power-saver-symbolic",
                "balanced": "power-profile-balanced-symbolic", "fluid": "power-profile-performance-symbolic"}


# ------------------------------------------------------------------ helpers

def run_helper(args, payload=None, timeout=120):
    """Run the privileged helper via pkexec. Returns (ok, message)."""
    return control.run_helper(args, payload, timeout, helper=HELPER)


def save_settings(values):
    """Replace every setting: directly when writable (development), else via helper."""
    return control.save_settings(values, helper=HELPER)


def save_changes(before, after, over_damage=False):
    """Write only what ``after`` changes in ``before``."""
    return control.save_changes(before, after, helper=HELPER, over_damage=over_damage)


def play_success_sound():
    for command in (["canberra-gtk-play", "-i", "complete"], ["canberra-gtk-play", "-i", "message"]):
        try:
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            continue


def set_accessible_label(widget, text):
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])


class _Groups(list):
    """Collects the PreferencesGroups a theme option builder creates."""

    def add(self, group):
        self.append(group)


# ------------------------------------------------------------------ preview

class PreviewRenderer:
    """Renders a theme in a worker thread for a Gtk.Picture.

    Sleeps (no wake-ups at all) while ``active`` is False: the window turns
    it on only while its picture is on screen.
    """

    def __init__(self, picture, ready, max_fps=None):
        self.picture = picture
        self.ready = ready          # set while there are readings: a still frame must not be drawn without
        self.max_fps = max_fps
        self.values = None
        self.face = None            # telemetry devices (DeepCool): callable drawing the cooler's face
        self.theme = None
        self.theme_key = None
        self.ctx = runtime.RenderContext(preview=True)
        self.size = (480, 320)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._told = None
        self.active = True
        self.still = False
        self._stale = True
        self._player = None
        self._sound_seq = 0
        self._rng = __import__("random").Random()
        self.frames = 0
        threading.Thread(target=self._loop, name="preview", daemon=True).start()

    def update(self, values, size):
        self.values = dict(values)
        self.size = size
        self._stale = True
        self._wake.set()

    def set_active(self, active, still=False):
        """``active``: animate. ``still``: on screen but paused (window unfocused): draw the
        current state once per change, then sleep."""
        self.active = active
        self.still = still
        self._stale = True
        self._wake.set()

    def tell(self, action):
        """Run ``action(theme)`` in the thread of the preview, before its next frame."""
        self._told = action
        self._wake.set()

    def play_story(self, story):
        self.tell(lambda theme: theme.debug_seek(0.1, story))

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _play_sounds(self, values):
        events = getattr(self.theme, "sound_events", None)
        if not events:
            return
        new = [(seq, event) for seq, event in list(events) if seq > self._sound_seq]
        if new:
            self._sound_seq = new[-1][0]
        if not values.get("sound_enabled"):
            return
        if self._player is None:
            self._player = sound.Player()
        for _seq, event in new:
            kind = sound.sound_for(event, values.get("ba_dialogue_frequency", "normal"), self._rng)
            if kind:
                self._player.play(kind, values.get("sound_volume", 40))

    def _loop(self):
        while not self._stop.is_set():
            values = self.values
            if values is None or not (self.active or (self.still and self._stale)):
                self._wake.wait()
                self._wake.clear()
                continue
            self.ready.wait(1.0)
            self._stale = False
            face = self.face
            if face is not None:
                try:
                    texture = ui.texture_from_image(face())
                except Exception as error:  # noqa: BLE001 - show the failure instead of crashing the window
                    print(f"preview failed: {error!r}", file=sys.stderr)
                    texture = None
                if texture is not None:
                    self.frames += 1
                    GLib.idle_add(self.picture.set_paintable, texture)
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            width, height = self.size
            if str(values.get("orientation")).startswith("vertical") and width > height:
                width, height = height, width
            key = (values.get("theme"), width, height)
            if key != self.theme_key:
                if self.theme:
                    self.theme.close()
                self.theme = themes.create(values.get("theme"), self.ctx)
                self.theme_key = key
            if self._told is not None:
                action, self._told = self._told, None
                action(self.theme)
            started = time.monotonic()
            try:
                image = themes.render_for_panel(self.theme, width, height, values, self.ctx)
                interval = self.theme.frame_interval(values, self.ctx)
                if self.max_fps:
                    # Overview previews: dashboards (no animation) once per second, the clock's pace.
                    fps = self.max_fps if self.theme.info.animated else min(self.max_fps, 1.0)
                    interval = max(interval, 1.0 / fps)
            except Exception as error:  # noqa: BLE001 - show the failure instead of crashing the window
                print(f"preview failed: {error!r}", file=sys.stderr)
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            self._play_sounds(values)
            texture = ui.texture_from_image(image)
            self.frames += 1
            GLib.idle_add(self.picture.set_paintable, texture)
            remaining = max(0.05, interval - (time.monotonic() - started))
            self._wake.wait(min(remaining, 1.0))
            self._wake.clear()


# ------------------------------------------------------------------ window

class ConfigWindow(Adw.ApplicationWindow):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.set_title(_("Big Screen Monitor Display"))
        self.set_default_size(1180, 800)
        self.set_size_request(360, 480)
        ui.load_css()
        apply_style(load_gui_settings().get("style", "system"))
        self._replace_all = False        # defaults restored: Apply writes the whole file
        self.saved = None
        self.damage_banner = Adw.Banner(use_markup=False)      # it shows an error of the system
        self.damage_banner.connect("button-clicked", lambda *_: self._repair())
        self._read_saved()
        self.values = copy.deepcopy(self.saved)
        self.status = self._read_status()       # None while the service is stopped or hung
        self._loading = True
        self._widgets = {}
        self._previews = []
        self._banners = {}
        self._closed = False
        self._status_source = None      # set while the window is on screen
        self._close_after_apply = False
        self.welcome_dismissed = False
        self.rest_hint = not load_gui_settings().get("rest_hint_answered")
        self.current_section = None
        self.sections = {}
        self.worker = ui.SerialWorker()
        self.collector = telemetry.Collector(interval=2.0)
        self.thumbnailer = ui.Thumbnailer(self.collector.sampled)
        self.collector.want_sensors = True      # GKrellM preview lists real sensors
        self.collector.start()

        self.startup_row = Adw.SwitchRow(title=_("Start with the computer"),
                                         subtitle=_("Runs the monitor service at boot"))
        self.startup_row.connect("notify::active", self._on_startup_toggled)
        self.worker.submit("startup", lambda: diagnostics.systemctl_query("is-enabled"),
                           self._startup_state)

        self.displays_page = DisplaysPage(self, run_helper)
        self.displays_page.add_defaults(self._global_display_group())

        self.content_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120,
                                       hhomogeneous=False, vhomogeneous=False)
        content = Adw.ToolbarView(content=self.content_stack)
        content.add_bottom_bar(self.damage_banner)
        content.add_bottom_bar(self._pending_bar())
        self.content_page = Adw.NavigationPage(child=content, title=_("Home"))
        self.split = Adw.NavigationSplitView(sidebar=self._build_sidebar(), content=self.content_page,
                                             min_sidebar_width=220, max_sidebar_width=280)
        ui.ADAPTIVE.attach(self, collapse_targets=[
            (self.split, "collapsed", True),
            (self.pending_revealer.get_child(), "orientation", Gtk.Orientation.VERTICAL)])
        self.toasts = Adw.ToastOverlay(child=self.split)
        self.set_content(self.toasts)
        self._install_actions()

        self._loading = False
        self.show_section("home")
        self._refresh_dirty()
        self.connect("close-request", self._on_close)
        # Previews pause while the window is in the background; everything does while it is not seen.
        self.connect("notify::is-active", lambda *_: self._focus_changed())
        for signal in ("map", "unmap", "notify::suspended"):
            self.connect(signal, lambda *_: self._visibility_changed())

    def _visibility_changed(self):
        """Follow the service, the sensors and the player only while the window can be seen."""
        seen = self.get_mapped() and not self.is_suspended() and not self._closed
        if seen != (self._status_source is not None):
            if seen:
                self.displays_page.refresh()
                self._refresh_status()
                self._status_source = GLib.timeout_add_seconds(2, self._refresh_status)
            else:
                GLib.source_remove(self._status_source)
                self._status_source = None
            self._follow_section()
        self._focus_changed()

    def _follow_section(self):
        """Run what the section on screen needs, and nothing else."""
        section = self.current_section if self._status_source is not None else None
        self.collector.active = section not in (None, "performance", "diagnostics", "preferences")
        if hasattr(self, "kojiro_page") and self.kojiro_page.worker.active != (section == "kojiro"):
            self.kojiro_page.set_active(section == "kojiro")
        if hasattr(self, "media_page"):
            self.media_page.set_active(section == "big_media_player")

    def _focused(self):
        return (self.is_active() or os.environ.get("BSM_PREVIEW_ALWAYS")) and not self.is_suspended()

    def _focus_changed(self):
        focused = self._focused()
        for entry in self._previews:
            mapped = entry.get("mapped", False)
            entry["renderer"].set_active(mapped and focused, still=mapped)

    # ---------------------------------------------------------- sidebar
    def _build_sidebar(self):
        self.sidebar = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.sidebar.add_css_class("navigation-sidebar")
        set_accessible_label(self.sidebar, _("Sections"))
        self.sidebar_rows = {}
        self.sidebar_suffix = {}
        for key, group, title, icon in SECTIONS:
            box = Gtk.Box(spacing=12)
            box.append(Gtk.Image(icon_name=icon))
            box.append(Gtk.Label(label=_(title), xalign=0, hexpand=True))
            suffix = Gtk.Label(visible=False)
            suffix.add_css_class("dim-label")
            suffix.add_css_class("numeric")
            box.append(suffix)
            row = Gtk.ListBoxRow(child=box)
            row.key, row.group = key, group
            set_accessible_label(row, _(title))
            self.sidebar_rows[key] = row
            self.sidebar_suffix[key] = suffix
            self.sidebar.append(row)
        self.sidebar.set_header_func(self._sidebar_header)
        self.sidebar.connect("row-activated", lambda _l, row: self.show_section(row.key))

        menu = Gio.Menu()
        main = Gio.Menu()
        main.append(_("Restore Defaults…"), "win.restore")
        main.append(_("Preferences"), "win.section::preferences")
        menu.append_section(None, main)
        app = Gio.Menu()
        app.append(_("About Big Screen Monitor Display"), "app.about")
        app.append(_("Quit"), "app.quit")
        menu.append_section(None, app)
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("Big Screen Monitor")))
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                                       tooltip_text=_("Main Menu")))

        self.status_dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self.status_dot.add_css_class("sidebar-dot")
        self.status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self.status_label.add_css_class("caption")
        status = Gtk.Box(spacing=10)
        status.add_css_class("sidebar-status")
        status.append(self.status_dot)
        status.append(self.status_label)
        status_button = Gtk.Button(child=status, tooltip_text=_("Open the diagnostics"))
        status_button.add_css_class("flat")
        status_button.connect("clicked", lambda _b: self.show_section("diagnostics"))

        toolbar = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.sidebar,
                                                             hscrollbar_policy=Gtk.PolicyType.NEVER))
        toolbar.add_top_bar(header)
        toolbar.add_bottom_bar(status_button)
        return Adw.NavigationPage(child=toolbar, title=_("Big Screen Monitor"))

    @staticmethod
    def _sidebar_header(row, before):
        if before is not None and before.group == row.group:
            row.set_header(None)
            return
        label = Gtk.Label(label=_(row.group), xalign=0, margin_start=12, margin_top=12 if before else 6,
                          margin_bottom=6)
        label.add_css_class("heading")
        label.add_css_class("dim-label")
        row.set_header(label)

    # ---------------------------------------------------------- sections
    def section_keys(self):
        return [key for key, *_rest in SECTIONS]

    def show_section(self, key):
        if key not in SECTION_TITLES:
            return
        if key not in self.sections:
            nav = Adw.NavigationView()
            nav.add(self._build_section(key, nav))
            self.sections[key] = nav
            self.content_stack.add_named(nav, key)
        self.current_section = key
        self.content_stack.set_visible_child_name(key)
        self.content_page.set_title(_(SECTION_TITLES[key]))
        self.sidebar.select_row(self.sidebar_rows[key])
        self.split.set_show_content(True)
        self._follow_section()
        if key == "home":
            self.dashboard.update()
        elif key == "preferences" and hasattr(self, "preferences_page"):
            self.preferences_page.trays.refresh()       # a tray menu may have changed it
        elif key == "diagnostics":
            self._refresh_diagnostics()
        elif key == "performance":
            self._refresh_perf()
        elif key == "rest":
            self.rest_page.status_changed()

    def rest_hint_answered(self):
        self.rest_hint = False
        save_gui_settings(dict(load_gui_settings(), rest_hint_answered=True))

    def _build_section(self, key, nav):
        if key == "home":
            self.dashboard = Dashboard(self)
            return self.dashboard.page
        if key == "displays":
            self.displays_page.set_navigation(nav)
            return self.displays_page.page
        if key == "themes":
            self.theme_gallery = ThemeGallery(self, nav)
            return self.theme_gallery.page
        if key == "kojiro":
            from kojiro_page import KojiroPage
            self.kojiro_page = KojiroPage(self, run_helper)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.append(self.theme_banner("kojiro"))
            self.kojiro_page.widget.set_vexpand(True)
            box.append(self.kojiro_page.widget)
            return ui.navigation_page(_("Kojiro Design Studio"), box, tag="kojiro")
        if key == "big_media_player":
            from media_player_page import MediaPlayerPage
            self.media_page = MediaPlayerPage(self, run_helper, nav)
            return self.media_page.page
        if key == "brother_away":
            self.brother_away_page = BrotherAwayPage(self)
            return self.brother_away_page.page
        if key == "rest":
            self.rest_page = RestPage(self)
            return self.rest_page.page
        if key == "performance":
            return self._page_performance()
        if key == "diagnostics":
            return self._page_diagnostics()
        self.preferences_page = PreferencesPage(self)
        return self.preferences_page.page

    def theme_banner(self, theme_id):
        """'This theme is not on any display' banner with a one-click choice."""
        banner = Adw.Banner(title=_("This theme is not in use on any display."), button_label=_("Use It"))
        banner.connect("button-clicked", lambda _b: (self._set("theme", theme_id),
                                                     self.toast(_("Theme selected. Press Apply to send it to the "
                                                                  "display."))))
        self._banners[theme_id] = banner
        self._update_banner(theme_id)
        return banner

    @staticmethod
    def _theme_used(theme_id, values):
        return values.get("theme") == theme_id or any(
            isinstance(entry, dict) and entry.get("theme") == theme_id
            for entry in (values.get("displays") or {}).values())

    def _update_banner(self, theme_id):
        banner = self._banners.get(theme_id)
        if banner is not None:
            banner.set_revealed(not self._theme_used(theme_id, self.values))

    # ---------------------------------------------------------- previews
    def live_preview(self, theme_id, description, height=300, max_fps=None):
        """A display preview rendered by the real theme engine; it renders only while on screen."""
        frame = ui.DisplayPreview(description, height=height)
        renderer = PreviewRenderer(frame.picture, self.collector.sampled, max_fps)
        renderer.active = False
        entry = {"frame": frame, "renderer": renderer, "theme": theme_id, "display": None, "mapped": False,
                 "drawn": None}
        frame.connect("visible-changed", self._preview_visible)
        self._previews.append(entry)
        self._update_preview(entry)
        return frame

    def _preview_visible(self, frame, visible):
        for entry in self._previews:
            if entry["frame"] is frame:
                entry["mapped"] = visible
                entry["renderer"].set_active(visible and self._focused(), still=visible)

    def release_preview(self, frame):
        """Stop drawing a preview whose page is gone."""
        for entry in [entry for entry in self._previews if entry["frame"] is frame]:
            entry["renderer"].stop()
            self._previews.remove(entry)

    def renderer_of(self, frame):
        return next(entry["renderer"] for entry in self._previews if entry["frame"] is frame)

    def set_preview_display(self, frame, display_id):
        for entry in self._previews:
            if entry["frame"] is frame:
                entry["display"] = display_id
                self._update_preview(entry)

    def display_status(self, display_id):
        """What the service says of one display, or None."""
        return next((d for d in (self.status or {}).get("displays") or [] if d.get("id") == display_id), None)

    def shown_values(self, display_id):
        """Settings a display is shown with: a theme chosen on the display itself counts, unless
        the window has a change of its own."""
        values = settings.merged(self.values, display_id)
        live = ((self.display_status(display_id) or {}).get("settings") or {}).get("theme")
        if live and values.get("theme") == settings.merged(self.saved, display_id).get("theme"):
            values["theme"] = live
        return values

    def _display_size(self, display_id):
        device = (self.display_status(display_id) or {}).get("device")
        if device and device.get("width") and device.get("height"):
            return device["width"], device["height"]
        return None

    def _update_preview(self, entry):
        face = deepcool_page.face_renderer(self, entry["display"]) if entry["display"] else None
        face_size = deepcool_page.PREVIEW_SIZE
        if face is None and entry["display"]:
            face = smartmonitor_view.face_renderer(self, entry["display"])
            face_size = smartmonitor_view.PREVIEW_SIZE
        if face is not None:
            values, size = self.shown_values(entry["display"]), face_size
        else:
            size = self._display_size(entry["display"]) if entry["display"] else None
            if entry["display"]:
                values = self.shown_values(entry["display"])
            elif entry["theme"]:
                values = dict(self.values, theme=entry["theme"])
            else:
                values = self.values
            size = size or self._device_size()
        drawn = (face is not None, size, values)
        if drawn == entry["drawn"]:
            return
        entry["drawn"] = copy.deepcopy(drawn)
        width, height = size
        if face is None and str(values.get("orientation")).startswith("vertical") and width > height:
            width, height = height, width
        entry["renderer"].face = face
        entry["frame"].set_ratio(width, height)
        entry["renderer"].update(entry["drawn"][2], size)

    # ---------------------------------------------------------- building helpers
    def _register(self, key, widget, extra):
        self._widgets.setdefault(key, []).append((widget, extra))

    def _combo(self, key, title, options, subtitle=None):
        labels = [label for _value, label in options]
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(labels))
        if subtitle:
            row.set_subtitle(subtitle)
        values = [value for value, _label in options]
        current = self.values.get(key)
        row.set_selected(values.index(current) if current in values else 0)
        row.connect("notify::selected", lambda r, _p: self._set(key, values[r.get_selected()]))
        self._register(key, row, values)
        return row

    def _switch(self, key, title, subtitle=None):
        row = Adw.SwitchRow(title=title)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_active(bool(self.values.get(key)))
        row.connect("notify::active", lambda r, _p: self._set(key, r.get_active()))
        self._register(key, row, None)
        return row

    def _scale(self, key, title, low, high, step, subtitle=None):
        row = Adw.ActionRow(title=title)
        if subtitle:
            row.set_subtitle(subtitle)
        scale = ui.slider(low, high, step)
        scale.set_value(self.values.get(key, low))
        scale.set_size_request(200, -1)
        scale.set_valign(Gtk.Align.CENTER)
        scale.set_draw_value(True)
        scale.set_value_pos(Gtk.PositionType.RIGHT)
        set_accessible_label(scale, title)
        scale.connect("value-changed", lambda s: self._set(key, int(s.get_value())))
        row.add_suffix(scale)
        row.set_activatable_widget(scale)
        self._register(key, scale, "scale")
        return row

    @staticmethod
    def _group(title, description=None):
        group = Adw.PreferencesGroup(title=title)
        if description:
            group.set_description(description)
        return group

    def _global_display_group(self):
        group = self._group(_("Defaults for all displays"),
                            _("Used by every display that does not set its own value."))
        group.add(self._combo("orientation", _("Orientation"), [
            ("horizontal", _("Horizontal (landscape)")), ("vertical", _("Vertical (portrait)")),
            ("horizontal_flipped", _("Horizontal, upside down")), ("vertical_flipped", _("Vertical, upside down"))]))
        group.add(self._scale("brightness", _("Brightness"), 0, 100, 5))
        group.add(self._combo("performance_profile", _("Performance"), [
            ("auto", _("Automatic (recommended)")), ("economy", _("Economy")),
            ("balanced", _("Balanced")), ("fluid", _("Fluid"))]))
        group.add(self._combo("model", _("Automatic detection"), [
            ("auto", _("All supported models")), ("ax206", _("Only AX206 (USB photo frame)")),
            ("turing", _("Only Turing Smart Screen 3.5\" (USB serial)"))],
            _("Limits which detected displays start automatically.")))
        group.add(self._combo("size", _("Preview size"), [
            ("3.5", "3.5\""), ("5", "5\""), ("8.8", "8.8\""), ("2.1", "2.1\" / 2.8\"")],
            _("Used for the previews while no display is connected.")))
        return group

    def _pending_bar(self):
        bar = Gtk.Box(spacing=12)
        bar.add_css_class("toolbar")
        bar.add_css_class("pending-bar")
        icon = Gtk.Image(icon_name="document-edit-symbolic")
        icon.add_css_class("accent")
        self.changes_label = Gtk.Label(xalign=0, hexpand=True, wrap=True)
        self.changes_label.add_css_class("heading")
        self.revert_button = Gtk.Button(label=_("Discard"), tooltip_text=_("Discard unsaved changes"))
        self.revert_button.connect("clicked", lambda *_: self._revert())
        self.apply_spinner = Adw.Spinner(visible=False)
        self.apply_button = Gtk.Button(label=_("Apply"), tooltip_text=_("Save and send to the displays (Ctrl+S)"))
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", lambda *_: self._apply())
        text = Gtk.Box(spacing=12)
        text.append(icon)
        text.append(self.changes_label)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        for button in (self.apply_spinner, self.revert_button, self.apply_button):
            buttons.append(button)
        bar.append(text)
        bar.append(buttons)
        self.pending_revealer = Gtk.Revealer(child=bar, transition_type=Gtk.RevealerTransitionType.SLIDE_UP,
                                             reveal_child=False)
        return self.pending_revealer

    def _install_actions(self):
        for name, callback in (("restore", lambda *_: self._confirm_restore()),
                               ("apply", lambda *_: self.apply_button.get_sensitive() and self._apply()),
                               ("search", lambda *_: self._search_themes()),
                               ("back", lambda *_: self._go_back())):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)
        section = Gio.SimpleAction.new("section", GLib.VariantType.new("s"))
        section.connect("activate", lambda _a, param: self.show_section(param.get_string()))
        self.add_action(section)
        story = Gio.SimpleAction.new("story", GLib.VariantType.new("s"))
        story.connect("activate", lambda _a, param: (self.show_section("brother_away"),
                                                     self.brother_away_page.play(param.get_string())))
        self.add_action(story)

    def _search_themes(self):
        self.show_section("themes")
        self.sections["themes"].pop_to_tag("themes")
        self.theme_gallery.search_button.set_active(True)
        self.theme_gallery.search.grab_focus()

    def _go_back(self):
        nav = self.sections.get(self.current_section)
        if nav is not None and nav.get_navigation_stack().get_n_items() > 1:
            nav.pop()

    # ---------------------------------------------------------- theme options
    def theme_option_groups(self, theme_id):
        return list(getattr(self, f"_options_{theme_id}")())

    def _options_standard(self):
        page = _Groups()
        look = self._group(_("Appearance"))
        look.add(self._combo("std_scheme", _("Colour scheme"),
                             [(key, _(scheme["name"])) for key, scheme in dashboard.SCHEMES.items()]))
        look.add(self._combo("std_text_size", _("Text size"), [
            ("small", _("Small")), ("normal", _("Normal")), ("large", _("Large"))]))
        look.add(self._combo("std_bar_style", _("Bar style"), [
            ("rounded", _("Rounded")), ("flat", _("Flat")), ("segmented", _("Segmented"))]))
        look.add(self._switch("std_colored_labels", _("Coloured labels")))
        look.add(self._switch("std_alert_colors", _("Alert colours"),
                              _("Bars turn orange above 75% and red above 90%.")))
        look.add(self._switch("std_history", _("History in the background"),
                              _("A faint graph of the last 30 seconds behind each item.")))
        page.add(look)

        header = self._group(_("Header"))
        header.add(self._switch("std_header", _("Show header")))
        header.add(self._switch("std_logo", _("Distribution logo")))
        header.add(self._switch("std_host_line", _("Host name and kernel")))
        header.add(self._switch("std_date", _("Date")))
        header.add(self._switch("std_clock_24h", _("24-hour clock")))
        header.add(self._switch("std_seconds", _("Show seconds")))
        page.add(header)

        items = self._group(_("Information"))
        for key, title in (("std_show_cpu", _("CPU usage and temperature")), ("std_show_ram", _("Memory")),
                           ("std_show_swap", _("Swap")), ("std_show_disk", _("Disk")),
                           ("std_show_gpu", _("GPU usage and temperature")),
                           ("std_gpu_details", _("Video memory (VRAM)")), ("std_network", _("Network traffic"))):
            items.add(self._switch(key, title))
        items.add(self._combo("std_values", _("Show values as"), [
            ("absolute", _("Used / total")), ("percent", _("Percentage"))]))
        items.add(self._combo("std_temp_unit", _("Temperature unit"), [("c", "°C"), ("f", "°F")]))
        page.add(items)

        side = self._group(_("Side panel"), _("Below the information in portrait orientation."))
        side.add(self._combo("std_side_panel", _("Content"), [
            ("processes", _("Top processes")), ("graphs", _("Graphs")), ("none", _("Nothing"))]))
        side.add(self._combo("std_process_count", _("Processes listed"),
                             [("5", "5"), ("8", "8"), ("10", "10"), ("12", "12")]))
        side.add(self._combo("std_process_sort", _("Order processes by"), [
            ("cpu", _("CPU usage")), ("memory", _("Memory usage"))]))
        side.add(self._switch("std_footer", _("Footer"), _("Uptime, load, process count and power profile.")))
        page.add(side)
        return page

    def _options_gkrellm(self):
        page = _Groups()
        look = self._group(_("Appearance"))
        look.add(self._combo("gk_theme_color", _("Visual style"), [
            ("urlicht", "Urlicht (Neon Blue)"), ("classic", _("Classic (green phosphor)")),
            ("cyber_red", "Cyber-Red")]))
        look.add(self._combo("gk_columns", _("Columns"), [
            ("auto", _("Automatic")), ("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")]))
        look.add(self._combo("gk_text_size", _("Text size"), [
            ("small", _("Small")), ("normal", _("Normal")), ("large", _("Large"))]))
        look.add(self._combo("gk_chart_height", _("Chart height"), [
            ("small", _("Small")), ("normal", _("Normal")), ("large", _("Large"))]))
        look.add(self._combo("gk_disk_count", _("Partitions listed"), [("1", "1"), ("2", "2"), ("3", "3"),
                                                                      ("4", "4")]))
        page.add(look)
        modules = self._group(_("Modules"), _("Modules that do not fit on the display are skipped."))
        for key, title in (
                ("gk_show_host", _("Host name and kernel")), ("gk_show_date", _("Date")), ("gk_show_time", _("Time")),
                ("gk_show_uptime", _("Uptime")), ("gk_show_cpu", _("CPU usage")), ("gk_show_cores", _("CPU cores")),
                ("gk_show_proc", _("Processes and load")), ("gk_show_temp", _("Temperatures")),
                ("gk_show_hda", _("Disk I/O")), ("gk_show_eth0", _("Main network interface")),
                ("gk_show_inet", _("Other network interfaces")), ("gk_show_mem", _("Memory")),
                ("gk_show_swap", _("Swap")), ("gk_show_disk", _("Partitions")), ("gk_show_gpu", _("GPU")),
                ("gk_show_battery", _("Battery")), ("gk_show_sys", _("Fans and power")),
                ("gk_show_devices", _("Removable media")), ("gk_show_media", _("Media player"))):
            modules.add(self._switch(key, title))
        page.add(modules)
        return page

    def _options_planet(self):
        page = _Groups()
        look = self._group(_("Appearance"))
        look.add(self._combo("planet_accent", _("Accent colour"), [
            ("blue", _("Blue")), ("green", _("Green")), ("amber", _("Amber")), ("violet", _("Violet")),
            ("red", _("Red"))]))
        look.add(self._switch("planet_seconds", _("Show seconds")))
        page.add(look)
        globe = self._group(_("Globe"))
        globe.add(self._switch("planet_night", _("Night side"), _("Shade the half of the Earth without sunlight.")))
        globe.add(self._switch("planet_city_lights", _("City lights")))
        globe.add(self._switch("planet_show_paths", _("Sun and Moon tracks"),
                               _("Where they were and will be over 24 hours.")))
        globe.add(self._switch("planet_show_moon", _("Moon")))
        page.add(globe)
        return page

    def _options_segmentcrew(self):
        page = _Groups()
        page.add(clock_group(self, _("Clock")))
        return page

    def _options_old_computer(self):
        page = _Groups()
        look = self._group(_("Appearance"))
        look.add(self._combo("oc_scheme", _("Colour scheme"), [
            ("classic", _("Classic grey")), ("slate", _("Slate (dark)")), ("amber", _("Amber")),
            ("plum", _("Plum"))]))
        look.add(self._switch("oc_titlebar", _("Title bar")))
        look.add(self._switch("oc_statusbar", _("Status bar")))
        look.add(self._switch("oc_seconds", _("Show seconds")))
        page.add(look)
        cards = self._group(_("Cards"), _("CPU and memory are always shown."))
        cards.add(self._switch("oc_show_gpu", _("GPU and video memory")))
        cards.add(self._switch("oc_show_storage", _("Disk and swap")))
        page.add(cards)
        return page

    def _options_brother_away(self):
        page = _Groups()
        anim = self._group(_("Animation"))
        anim.add(self._switch("ba_animation", _("Animate"),
                              _("When off, a still island is shown and only the data updates.")))
        anim.add(self._combo("ba_event_frequency", _("Events"), [
            ("low", _("Rare")), ("normal", _("Normal")), ("high", _("Frequent"))]))
        anim.add(self._switch("ba_day_night", _("Day and night cycle"), _("Follows the computer clock.")))
        anim.add(self._switch("ba_weather", _("Weather"), _("Wind, rain, storms, fog and rainbows (simulated).")))
        anim.add(self._switch("ba_story_continuity", _("Story continuity"),
                              _("The raft and the souvenirs are kept between sessions.")))
        anim.add(self._switch("ba_telemetry_reactions", _("React to the computer"),
                              _("Heat, busy memory, full disk and a busy GPU change the island.")))
        page.add(anim)

        humor = self._group(_("Humour and speech"))
        humor.add(self._combo("ba_humor", _("Humour"), [
            ("family", _("Family")), ("classic", _("Classic")), ("adult", _("Sarcastic"))]))
        humor.add(self._switch("ba_catchphrases", _("Classic catchphrases"),
                               _("Tributes such as \"AWAAAAAY!\" and \"morô?\".")))
        humor.add(self._switch("ba_subtitles", _("Speech balloons")))
        page.add(humor)

        audio = self._group(_("Sound"), _("Played by this computer: the display has no speaker. Off by default."))
        audio.add(self._switch("sound_enabled", _("Retro sound effects")))
        audio.add(self._scale("sound_volume", _("Volume"), 0, 100, 5))
        audio.add(self._combo("ba_dialogue_frequency", _("Speech sounds"), [
            ("low", _("Rare")), ("normal", _("Normal")), ("high", _("Frequent"))]))
        page.add(audio)

        hud = self._group(_("Telemetry overlay"), _("Clock, CPU, RAM, disk and GPU over the scene."))
        hud.add(self._switch("overlay_enabled", _("Show overlay")))
        hud.add(self._combo("overlay_size", _("Size"), [("expanded", _("Expanded")), ("compact", _("Compact"))]))
        hud.add(self._combo("overlay_position", _("Position"), [
            ("top_left", _("Top left")), ("top_right", _("Top right")),
            ("bottom_left", _("Bottom left")), ("bottom_right", _("Bottom right"))]))
        hud.add(self._scale("overlay_opacity", _("Background opacity"), 0, 100, 5))
        hud.add(self._switch("overlay_auto_dim", _("Shrink during stories"),
                             _("The overlay becomes compact while something important happens.")))
        sensors = Adw.ExpanderRow(title=_("Visible information"))
        for key, title in (("overlay_show_clock", _("Clock")), ("overlay_show_cpu", "CPU"),
                           ("overlay_show_ram", "RAM"), ("overlay_show_disk", _("Disk")),
                           ("overlay_show_gpu", "GPU")):
            sensors.add_row(self._switch(key, title))
        hud.add(sensors)
        page.add(hud)
        return page

    # ---------------------------------------------------------- performance
    def _page_performance(self):
        cards = Gtk.FlowBox(homogeneous=True, min_children_per_line=1, max_children_per_line=4,
                            selection_mode=Gtk.SelectionMode.NONE, column_spacing=12, row_spacing=12)
        self.profile_buttons = {}
        first = None
        for key in ("auto", "economy", "balanced", "fluid"):
            effect = _(PROFILE_EFFECT[key]).format(
                fps=runtime.FPS_PROFILES[key], telemetry=runtime.TELEMETRY_INTERVAL[key],
                period=themes.static_period({"performance_profile": key}, None))
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            head = Gtk.Box(spacing=8)
            head.append(Gtk.Image(icon_name=PROFILE_ICON[key]))
            title = Gtk.Label(label=_(PROFILE_TITLE[key]), xalign=0)
            title.add_css_class("heading")
            head.append(title)
            box.append(head)
            box.append(ui.caption(effect))
            button = Gtk.ToggleButton(child=box)
            button.add_css_class("card")
            button.add_css_class("choice-card")
            set_accessible_label(button, f"{_(PROFILE_TITLE[key])}. {effect}")
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.set_active(self.values.get("performance_profile") == key)
            button.connect("toggled", lambda b, k=key: b.get_active() and self._set("performance_profile", k))
            self.profile_buttons[key] = button
            cards.append(button)
        self._register("performance_profile", self.profile_buttons, "profile")
        profile_group = self._group(_("Profile for all displays"),
                                    _("How often the displays are redrawn and the hardware is read. These are limits "
                                      "set by the profile, not measurements; what the service measures is shown "
                                      "below. A display can use its own profile in My Displays."))
        live = self._group(_("Measured now"), _("Reported by the running service."))
        self.perf_rows = {}
        for key, title in (("cpu", _("Service CPU")), ("ram", _("Service memory")), ("fps", _("Frames per second")),
                           ("usb", _("Transfer time")), ("data", _("Data sent")), ("drop", _("Frames skipped"))):
            row = Adw.ActionRow(title=title, subtitle="—")
            row.add_css_class("property")
            row.set_subtitle_selectable(True)
            self.perf_rows[key] = row
            live.add(row)
        content = ui.page_layout(profile_group, cards, live, maximum=1100)
        return ui.navigation_page(_("Performance"), content, tag="performance")

    # ---------------------------------------------------------- diagnostics
    def _page_diagnostics(self):
        self.diag_card = ui.StateCard()
        state = self._group(_("Current state"))
        self.diag_rows = {}
        for key, title in (("service", _("Service")), ("device", _("Display")),
                           ("last", _("Last confirmed transfer")), ("recoveries", _("Automatic recoveries")),
                           ("pipeline", _("Pipeline")), ("presence", _("Detection of use"))):
            row = ui.info_row(title)
            self.diag_rows[key] = row
            state.add(row)

        tools = self._group(_("Tools"))
        for title, subtitle, icon, callback in (
                (_("Recover the display now"), _("Reconnects and redraws without restarting the service."),
                 "view-refresh-symbolic",
                 lambda row: self._helper_action(["recover"], _("Recovery requested."), row)),
                (_("Restart the service"), _("Use if the display stays frozen."), "system-reboot-symbolic",
                 lambda row: self._helper_action(["service", "restart"], _("Service restarted."), row)),
                (_("Export diagnostics"), _("Saves a report to share when asking for help."),
                 "document-save-symbolic", self._export),
                (_("Report a problem"), _("Copies the diagnostic report and opens the issue form. "
                                          "Review it before posting."),
                 "dialog-question-symbolic", self._report_problem)):
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.add_prefix(Gtk.Image.new_from_icon_name(icon))
            row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
            row.connect("activated", callback)
            tools.add(row)

        self.results_group = self._group(_("Diagnosis"))
        self.results_group.set_visible(False)
        self._result_rows = []
        self.diag_spinner = Adw.Spinner(visible=False)
        self.results_group.set_header_suffix(self.diag_spinner)

        self.incidents_group = self._group(_("Recent events"))
        self._incident_rows = []
        diagnose = Gtk.Button(label=_("Diagnose"), tooltip_text=_("Check service, permissions, displays and "
                                                                  "settings"))
        diagnose.add_css_class("suggested-action")
        diagnose.connect("clicked", lambda *_: self._run_diagnostics())
        content = ui.page_layout(self.diag_card, self.results_group, state, tools, self.incidents_group,
                                 maximum=900)
        return ui.navigation_page(_("Diagnostics"), content, tag="diagnostics", main_action=diagnose)

    def diagnose(self):
        self.show_section("diagnostics")
        self._run_diagnostics()

    # ---------------------------------------------------------- state
    def _set(self, key, value):
        if self._loading:
            return
        self.values[key] = value
        self._sync_widgets(key)
        self._refresh_dirty()
        if key.startswith("bmp_") and hasattr(self, "media_page"):
            self.media_page.values_changed()

    def _sync_widgets(self, key):
        """Several controls may edit the same key (dashboard and defaults): keep them equal."""
        entries = self._widgets.get(key, [])
        if len(entries) < 2:
            return
        loading, self._loading = self._loading, True
        try:
            for widget, extra in entries:
                self._set_widget(widget, extra, self.values.get(key))
        finally:
            self._loading = loading

    @staticmethod
    def _set_widget(widget, extra, value):
        if extra == "scale":
            if widget.get_value() != value:
                widget.set_value(value)
        elif extra == "entry":
            if widget.get_text() != (value or ""):
                widget.set_text(value or "")
        elif extra == "profile":
            if value in widget and not widget[value].get_active():
                widget[value].set_active(True)
        elif extra is None:
            if widget.get_active() != bool(value):
                widget.set_active(bool(value))
        else:
            index = extra.index(value) if value in extra else 0
            if widget.get_selected() != index:
                widget.set_selected(index)

    def _refresh_dirty(self):
        dirty = settings.changes(self.saved, self.values)
        if not dirty:
            self._replace_all = False
        applying = self.apply_spinner.get_visible()
        self.apply_button.set_sensitive(bool(dirty) and not applying and not self._unreadable)
        self.revert_button.set_sensitive(bool(dirty) and not applying)
        self.changes_label.set_label(_("Unsaved changes ({count})").format(count=len(dirty)) if dirty else
                                     (_("Applying…") if applying else ""))
        self.pending_revealer.set_reveal_child(bool(dirty) or applying)
        for entry in self._previews:
            self._update_preview(entry)
        for theme_id in self._banners:
            self._update_banner(theme_id)
        if hasattr(self, "theme_gallery"):
            self.theme_gallery.values_changed()
        if hasattr(self, "rest_page"):
            self.rest_page.values_changed()
        if hasattr(self, "dashboard") and self.current_section == "home":
            self.dashboard.update()

    def _device_size(self):
        device = (self.status or {}).get("device")
        if device and device.get("width") and device.get("height"):     # coolers report no pixel size
            return device["width"], device["height"]
        return PREVIEW_SIZES.get(self.values.get("size"), (480, 320))

    def _read_saved(self):
        stamp = settings.file_stamp(settings.config_path())
        saved, _problems, error = settings.read_file_checked(settings.config_path())
        self._unreadable = error if isinstance(error, OSError) else None
        self._damaged = error is not None and self._unreadable is None
        self._saved_stamp = settings.READ_AGAIN if self._unreadable else stamp
        if self.saved is None or self._unreadable is None:
            self.saved = saved
        self._good_copy = settings.read_backup() if self._damaged else None
        if isinstance(self._unreadable, PermissionError):
            self.damage_banner.set_title(_("This account may not read the settings file, so changes cannot be "
                                           "saved. Repair Permissions allows it again."))
            self.damage_banner.set_button_label(_("Repair Permissions"))
        elif self._unreadable:
            self.damage_banner.set_title(_("The settings file could not be read, so changes cannot be saved: "
                                           "{error}. The window keeps trying. If this message stays, check the "
                                           "disk.").format(error=self._unreadable.strerror))
            self.damage_banner.set_button_label(None)
        elif self._damaged:
            self.damage_banner.set_title(_("The settings file is damaged and could not be read, so the "
                                           "options show the default values. The damaged file is kept."))
            self.damage_banner.set_button_label(_("Restore the Last Good Copy") if self._good_copy
                                                else _("Use the Default Values"))
        self.damage_banner.set_revealed(error is not None)

    def _reread(self, before):
        """Take the file as it is now and keep what was edited here since ``before``."""
        shown, pending = self.values, settings.changes(before, self.values)
        self._read_saved()
        if not self._replace_all:
            self.values = settings.patched(self.saved, pending)
        changed = settings.changes(shown, self.values)
        if changed:
            self._reload_widgets(kojiro="kojiro" in changed or any(
                "kojiro" in entry for entry in changed.get("displays", {}).values()))
        else:
            self._refresh_dirty()

    def _repair(self):
        """Replace the damaged file with the last good copy (else the defaults), or
        make an unreadable one readable."""
        if self._unreadable:
            self._helper_action(["migrate"], _("Permissions repaired."), self.damage_banner)
            return
        pending = settings.changes(self.saved, self.values)
        self.saved = self._good_copy or settings.defaults()
        self.values = settings.patched(self.saved, pending)
        self._reload_widgets()
        self._apply()

    def _reload_widgets(self, kojiro=True):
        self._loading = True
        for key, entries in self._widgets.items():
            for widget, extra in entries:
                self._set_widget(widget, extra, self.values.get(key))
        self._loading = False
        self.displays_page.sync_pages()
        self.displays_page.refresh(force=True)
        if kojiro and hasattr(self, "kojiro_page"):
            self.kojiro_page.reload()
        if hasattr(self, "media_page"):
            self.media_page.sync_skin()
            self.media_page.reload()
        self._refresh_dirty()

    def _revert(self):
        self._replace_all = False
        self.values = copy.deepcopy(self.saved)
        self._reload_widgets()
        self.toast(_("Changes discarded."))

    def _confirm_restore(self):
        dialog = Adw.AlertDialog(heading=_("Restore defaults?"),
                                 body=_("Every theme, display and performance option goes back to its original "
                                        "value, including the names and themes of each display and the Kojiro "
                                        "layout. Nothing changes on the displays until you press Apply."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("restore", _("Restore"))
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, response: response == "restore" and self._restore())
        dialog.present(self)

    def _restore(self):
        self.values = settings.defaults()
        self._replace_all = True
        self._reload_widgets()
        self.toast(_("Defaults loaded. Press Apply to use them."))

    def _apply(self):
        if self._unreadable:
            self._error(_("Could not apply the settings"), self.damage_banner.get_title())
            return False
        before, values, damaged = self.saved, copy.deepcopy(self.values), self._damaged
        restored, self._replace_all = self._replace_all, False
        self.apply_spinner.set_visible(True)
        self._refresh_dirty()

        def worker():
            ok, message = save_settings(values) if restored else save_changes(before, values, damaged)
            GLib.idle_add(self._applied, ok, message, values, restored)

        threading.Thread(target=worker, daemon=True).start()
        return True

    def _applied(self, ok, message, values, restored):
        self.apply_spinner.set_visible(False)
        closing, self._close_after_apply = self._close_after_apply, False
        if ok:
            theme_changed = values.get("theme") != self.saved.get("theme")
            self._reread(values)
            self._update_sound_agent(self.saved)
            self._update_media_agent(self.saved)
            editor = values.get("theme") if theme_changed else None
            self.toast(_("Settings applied. The display updates in a moment."),
                       (_("Customise"), lambda: self.show_section(editor))
                       if editor in ("kojiro", "big_media_player", "brother_away") else None)
            if values.get("ui_sound_feedback"):
                play_success_sound()
            if message:
                self._error(_("Some values were corrected"), message)
            elif closing:
                self.close()
        else:
            self._replace_all = self._replace_all or restored
            self._refresh_dirty()
            self._error(_("Could not apply the settings"), message)
        return False

    def _update_sound_agent(self, values):
        enabled = bool(values.get("sound_enabled"))
        main_py = os.path.join(BASE_DIR, "main.py")
        try:
            sound.set_autostart(enabled, main_py)
            if enabled:
                subprocess.Popen([sys.executable, main_py, "--sound-agent"], start_new_session=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            self._error(_("The sound agent did not start"), str(error))

    def _update_media_agent(self, values):
        """The session agent tells what is playing and whether the computer is used; start it
        when a display needs that (it is also autostarted at login, and one is enough)."""
        from bsmd.media import agent as media_agent
        if media_agent.needed(values):
            main_py = os.path.join(BASE_DIR, "main.py")
            try:
                subprocess.Popen([sys.executable, main_py, "--media-agent"], start_new_session=True,
                                 stdout=subprocess.DEVNULL)
            except OSError as error:
                self._error(_("The media agent did not start"), str(error))

    def run_busy(self, work, done, widget=None):
        """Run ``work`` off the main loop and give what it returns to ``done``; ``widget``, the
        control that asked, cannot ask again before that."""
        if widget is not None:
            ui.set_busy(widget, True)

        def finished(result):
            if widget is not None:
                ui.set_busy(widget, False)
            done(*result)
            return GLib.SOURCE_REMOVE
        threading.Thread(target=lambda: GLib.idle_add(finished, work()), daemon=True).start()

    def _helper_action(self, args, success, widget=None):
        self.run_busy(lambda: run_helper(args),
                      lambda ok, message: self.toast(success) if ok else self._error(_("Operation failed"), message),
                      widget)

    def _startup_state(self, state, _error):
        self._loading, loading = True, self._loading
        self.startup_row.set_active(state == "enabled")
        self._loading = loading

    def _on_startup_toggled(self, row, _pspec):
        if self._loading:
            return
        verb = "enable" if row.get_active() else "disable"

        def done(ok, message):
            if ok:
                self.toast(_("The service will start with the computer.") if verb == "enable"
                           else _("The service will no longer start with the computer."))
            else:
                self._loading = True
                row.set_active(not row.get_active())
                self._loading = False
                self._error(_("Could not change the startup setting"), message)
        self.run_busy(lambda: run_helper(["service", verb]), done, row)

    def toast(self, text, action=None):
        """A confirmation; ``action``: (label, callback) of its button. A failure goes to ``_error``."""
        toast = Adw.Toast(use_markup=False, title=text, timeout=4)
        if action is not None:
            label, callback = action
            toast.set_button_label(label)
            toast.connect("button-clicked", lambda _t: callback())
        self.toasts.add_toast(toast)

    def _error(self, heading, body):
        dialog = Adw.AlertDialog(heading=heading, body=body or _("Unknown error"))
        dialog.add_response("ok", _("Close"))
        dialog.present(self)

    # ---------------------------------------------------------- status
    @staticmethod
    def _read_status():
        path = runtime.find_status_file()
        try:
            if path is None or time.time() - os.path.getmtime(path) >= control.STATUS_STALE_AFTER:
                return None
        except OSError:
            return None
        return runtime.read_status(path)

    def _refresh_status(self):
        if settings.file_stamp(settings.config_path()) != self._saved_stamp and not self.apply_spinner.get_visible():
            self._reread(self.saved)
        self.status = self._read_status()
        self.displays_page.follow_status()
        if hasattr(self, "kojiro_page"):
            self.kojiro_page.status_changed()
        for entry in self._previews:
            self._update_preview(entry)
        self._update_sidebar_status()
        tray_settings.status_changed(self, load_gui_settings, save_gui_settings)
        if self.current_section == "home" and hasattr(self, "dashboard"):
            self.dashboard.update()
        if hasattr(self, "diag_rows") and self.current_section == "diagnostics":
            self._refresh_diagnostics()
        if hasattr(self, "perf_rows") and self.current_section == "performance":
            self._refresh_perf()
        if hasattr(self, "rest_page") and self.current_section == "rest":
            self.rest_page.status_changed()
        return GLib.SOURCE_CONTINUE

    def _update_sidebar_status(self):
        status = self.status
        for kind in ("success", "warning", "error"):
            self.status_dot.remove_css_class(kind)
        displays = (status or {}).get("displays") or []
        connected = [d for d in displays if d.get("connected")]
        if status is None:
            kind, text = "error", _("Service stopped")
        elif not connected:
            kind, text = "warning", _("Waiting for a display")
        elif status.get("state") == "healthy":
            kind, text = "success", ngettext("Running · {count} display", "Running · {count} displays",
                                                len(connected)).format(count=len(connected))
        else:
            kind, text = "warning", diagnostics.describe_state(status)
        self.status_dot.add_css_class(kind)
        self.status_label.set_label(text)
        count = self.sidebar_suffix["displays"]
        count.set_visible(bool(displays))
        count.set_label(str(len(connected)))
        problems = self.sidebar_suffix["diagnostics"]
        problems.set_visible(kind == "error")
        problems.set_label("!")

    def _refresh_perf(self):
        status = self.status
        if status is None:
            for row in self.perf_rows.values():
                row.set_subtitle(_("The service is not running."))
            return
        stats, proc = status.get("stats", {}), status.get("process", {})
        self.perf_rows["cpu"].set_subtitle(f"{proc.get('cpu_percent', 0):.1f} %")
        self.perf_rows["ram"].set_subtitle(f"{proc.get('rss_mb', 0):.0f} MB")
        self.perf_rows["fps"].set_subtitle(_("{fps:.1f} (target {target:g})").format(
            fps=min(stats.get("fps", 0), stats.get("target_fps", 0) or 99), target=stats.get("target_fps", 0)))
        self.perf_rows["usb"].set_subtitle(f"{stats.get('transfer_ms', 0):.1f} ms")
        frames = stats.get("frames_sent", 0)
        frames_text = ngettext("{frames} frame", "{frames} frames", frames).format(frames=frames)
        self.perf_rows["data"].set_subtitle(f"{stats.get('bytes_sent', 0) / 1048576:.1f} MB · " + frames_text)
        self.perf_rows["drop"].set_subtitle(str(stats.get("frames_dropped", 0)))

    def _refresh_diagnostics(self):
        status = self.status
        if status is None:
            self.diag_card.show("error", "dialog-error-symbolic", _("The monitor service is not running"),
                                _("Run the diagnosis to find out why, or start the service."),
                                [(_("Start Service"), lambda: self._helper_action(
                                    ["service", "start"], _("Service started."), self.diag_card.pressed))])
            for row in self.diag_rows.values():
                row.set_subtitle("—")
            self.worker.submit("is-active", lambda: diagnostics.systemctl_query("is-active"),
                               lambda state, _e: self.diag_rows["service"].set_subtitle(
                                   diagnostics.unit_state(state) or "—"))
            self._show_incidents([])
            return
        state = status.get("state")
        description = diagnostics.describe_state(status)
        if state == "healthy" and not status.get("stalled"):
            self.diag_card.show("accent", "object-select-symbolic", _("Everything is working"), description, [])
        else:
            self.diag_card.show("warning", "dialog-warning-symbolic", _("Attention needed"), description,
                                [(_("Diagnose"), self._run_diagnostics)])
        stats = status.get("stats", {})
        device = status.get("device") or {}
        self.diag_rows["service"].set_subtitle(_("Running for {time}").format(
            time=_duration(status.get("uptime_s", 0))))
        location = f" · {device['location']}" if device.get("location") else ""
        self.diag_rows["device"].set_subtitle(description.rstrip(".") + location)
        age = stats.get("last_transfer_age_s")
        self.diag_rows["last"].set_subtitle(_("{seconds:.0f} s ago").format(seconds=age) if age is not None
                                            else _("Nothing sent yet"))
        self.diag_rows["recoveries"].set_subtitle(str(status.get("recoveries", 0)))
        self.diag_rows["pipeline"].set_subtitle(_("A thread stopped making progress.") if status.get("stalled")
                                                else _("Telemetry, rendering and transfer are progressing."))
        self.diag_rows["presence"].set_subtitle(diagnostics.describe_presence(status))
        self._show_incidents(status.get("incidents", []))

    def _show_incidents(self, incidents):
        signature = tuple((i.get("time"), i.get("message")) for i in incidents[-12:])
        if getattr(self, "_incident_signature", None) == signature and self._incident_rows:
            return
        self._incident_signature = signature
        for row in self._incident_rows:
            self.incidents_group.remove(row)
        self._incident_rows = []
        for incident in list(reversed(incidents))[:12]:
            icon = {"info": "object-select-symbolic", "warning": "dialog-warning-symbolic"}.get(
                incident.get("severity"), "dialog-error-symbolic")
            row = ui.plain_row(incident.get("message", ""), incident.get("time", "")[:19].replace("T", " "),
                               title_lines=2)
            image = Gtk.Image.new_from_icon_name(icon)
            set_accessible_label(image, incident.get("severity", ""))
            row.add_prefix(image)
            self.incidents_group.add(row)
            self._incident_rows.append(row)
        if not incidents:
            row = Adw.ActionRow(title=_("No events recorded."))
            self.incidents_group.add(row)
            self._incident_rows.append(row)

    def _run_diagnostics(self):
        if not hasattr(self, "diag_spinner"):
            self.show_section("diagnostics")
        self.diag_spinner.set_visible(True)
        self.results_group.set_visible(True)
        self.worker.submit("diagnose", diagnostics.run_checks, self._show_report)

    def _show_report(self, report, error):
        self.diag_spinner.set_visible(False)
        if error is not None:
            self._error(_("The diagnosis failed"), repr(error))
            return
        for row in self._result_rows:
            self.results_group.remove(row)
        self._result_rows = []
        for check in report["checks"]:
            icon = "object-select-symbolic" if check["ok"] else (
                "dialog-error-symbolic" if check["severity"] == "error" else "dialog-warning-symbolic")
            row = ui.plain_row(check["title"], check["detail"], subtitle_lines=3)
            image = Gtk.Image.new_from_icon_name(icon)
            set_accessible_label(image, _("OK") if check["ok"] else _("Problem"))
            row.add_prefix(image)
            fix = check.get("fix")
            if fix:
                labels = {"restart": _("Restart service"), "recover": _("Recover"), "enable": _("Enable"),
                          "reconnect": _("Reconnect"), "migrate": _("Import")}
                args = {"restart": ["service", "restart"], "recover": ["recover"], "enable": ["service", "enable"],
                        "migrate": ["migrate"]}.get(fix)
                button = Gtk.Button(label=labels[fix], valign=Gtk.Align.CENTER)
                if fix == "reconnect":
                    button.connect("clicked", lambda b, d=check["display"]: self.displays_page.command(
                        {"action": "reconnect", "display": d}, b))
                else:
                    button.connect("clicked", lambda b, a=args: self._helper_action(a, _("Done."), b))
                row.add_suffix(button)
            self.results_group.add(row)
            self._result_rows.append(row)
        self.results_group.set_visible(True)
        problems = sum(1 for c in report["checks"] if not c["ok"])
        self.toast(_("No problems found.") if not problems else
                   ngettext("{count} item needs attention.", "{count} items need attention.", problems).format(
                       count=problems))

    @staticmethod
    def _report_text(journal_lines=300):
        """Diagnostic report (checks, status.json and the service journal); runs off the GTK thread."""
        report = diagnostics.run_checks()
        parts = [f"Big Screen Monitor Display {__version__}", time.strftime("%Y-%m-%d %H:%M:%S"), "",
                 diagnostics.format_report(report), "", "== status.json ==",
                 json.dumps(report.get("status"), indent=2, ensure_ascii=False), "", "== journal =="]
        try:
            parts.append(subprocess.run(["journalctl", "-u", SERVICE_NAME, "-n", str(journal_lines), "--no-pager"],
                                        capture_output=True, text=True, timeout=10, check=False).stdout
                         or _("(journal not readable by this user)"))
        except (OSError, subprocess.SubprocessError) as error:
            parts.append(str(error))
        return "\n".join(parts)

    def _report_problem(self, row):
        """Copy a report (shorter journal: it is pasted into a web form) and open the issue chooser."""
        def done(text):
            self.get_clipboard().set(f"```text\n{text}\n```")
            Gtk.UriLauncher.new(ISSUES_NEW_URL).launch(self, None, None, None)
            self.toast(_("Report copied. Paste it into the form."))
        self.run_busy(lambda: (self._report_text(journal_lines=80),), done, row)

    def _export(self, row):
        dialog = Gtk.FileDialog(title=_("Export diagnostics"),
                                initial_name=f"big-screen-monitor-{time.strftime('%Y%m%d-%H%M%S')}.txt")
        dialog.save(self, None, self._export_finish, row)

    def _export_finish(self, dialog, result, row):
        try:
            target = dialog.save_finish(result)
        except GLib.Error as error:
            if not error.matches(Gtk.dialog_error_quark(), Gtk.DialogError.DISMISSED):
                self._error(_("Could not save the report"), error.message)
            return

        def work():
            """The folder may be on a phone or in the network: only GIO can write there."""
            try:
                target.replace_contents(self._report_text().encode(), None, False, Gio.FileCreateFlags.NONE, None)
            except GLib.Error as error:
                return False, error.message
            return True, target.get_parse_name()

        def done(saved, text):
            if saved:
                self.toast(_("Report saved to {path}").format(path=text))
            else:
                self._error(_("Could not save the report"), text)
        self.run_busy(work, done, row)

    def _ask_to_close(self):
        """Keep the window open for what would be lost: True while the person or Apply decides."""
        if self.apply_spinner.get_visible():
            self._close_after_apply = True
            return True
        changes = len(settings.changes(self.saved, self.values))
        if not changes:
            return False
        dialog = Adw.AlertDialog(
            heading=_("Apply the changes before closing?"),
            body=ngettext("{count} change was not applied and will be lost if you discard it.",
                          "{count} changes were not applied and will be lost if you discard them.",
                          changes).format(count=changes))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("discard", _("Discard"))
        dialog.add_response("apply", _("Apply"))
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_response_enabled("apply", not self._unreadable)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._close_answered)
        dialog.present(self)
        return True

    def _close_answered(self, _dialog, answer):
        if answer == "discard":
            self._replace_all = False
            self.values = copy.deepcopy(self.saved)
            self.close()
        elif answer == "apply":
            self._close_after_apply = self._apply()

    def _on_close(self, *_args):
        if self._ask_to_close():
            return True
        self._closed = True
        self._visibility_changed()
        for entry in self._previews:
            entry["renderer"].stop()
        self.thumbnailer.stop()
        if hasattr(self, "kojiro_page"):
            self.kojiro_page.close()
        if hasattr(self, "media_page"):
            self.media_page.close()
        self.displays_page.close()
        self.collector.stop()
        return False


def _duration(seconds):
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min"


# 4.x tab names accepted by --page.
LEGACY_PAGES = {"display": "displays", "theme_kojiro": "kojiro", "theme_big_media_player": "big_media_player",
                "theme_brother_away": "brother_away", "theme_standard": "themes", "theme_gkrellm": "themes",
                "theme_planet": "themes", "theme_old_computer": "themes"}


class ConfigApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APPLICATION_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        # Window identity (docs/windowmaker/icon-windowmaker.md): Wayland app_id = APPLICATION_ID
        # = name of the .desktop file; X11 WM_CLASS = prgname = StartupWMClass; and the icon by
        # name for every window (GTK publishes it as _NET_WM_ICON on X11, which Window Maker uses).
        GLib.set_prgname(APP_ID)
        GLib.set_application_name(_("Big Screen Monitor Display"))
        Gtk.Window.set_default_icon_name(APP_ID)
        for name, kind, text, value in (
                ("page", GLib.OptionArg.STRING, _("Open this section: {sections}").format(
                    sections=", ".join(SECTION_TITLES)), _("SECTION")),
                ("add-android", GLib.OptionArg.NONE, _("Show the code that adds a phone or tablet"), None),
                ("screenshot", GLib.OptionArg.STRING, _("Save a picture of the window and quit"), _("FILE.png"))):
            self.add_main_option(name, 0, GLib.OptionFlags.NONE, kind, text, value)

    def do_handle_local_options(self, options):
        """Runs in the process that was started, also when the window is already open in another."""
        page = options.lookup_value("page", GLib.VariantType("s"))
        if page is not None and LEGACY_PAGES.get(page.get_string(), page.get_string()) not in SECTION_TITLES:
            print(_("There is no section \"{name}\". Sections: {sections}").format(
                name=page.get_string(), sections=", ".join(SECTION_TITLES)), file=sys.stderr)
            return 1
        if options.contains("screenshot"):
            self.set_flags(self.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
        return -1

    def do_command_line(self, command_line):
        options = command_line.get_options_dict().end().unpack()
        self.activate()
        window = self.window
        if "page" in options:
            window.show_section(LEGACY_PAGES.get(options["page"], options["page"]))
        if "add-android" in options:
            window.show_section("displays")
            window.displays_page.android.open_pairing()
        if "screenshot" in options:
            GLib.timeout_add(2500, self._save_screenshot, window, options["screenshot"])
        return 0

    def do_activate(self):
        window = self.props.active_window
        if not window:
            self.window = window = ConfigWindow(application=self)
            for name, callback in (("about", self._about), ("quit", lambda *_: window.close())):
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", callback)
                self.add_action(action)
            self.set_accels_for_action("app.quit", ["<Control>q"])
            self.set_accels_for_action("win.apply", ["<Control>s"])
            self.set_accels_for_action("win.search", ["<Control>f"])
            self.set_accels_for_action("win.back", ["<Alt>Left"])
            for index, (key, *_rest) in enumerate(SECTIONS, start=1):
                self.set_accels_for_action(f"win.section::{key}", [f"<Control>{index % 10}"])
        window.present()
        # Tray apps switched on in Preferences run whenever the window opens (and are offered once).
        GLib.timeout_add(1500, tray_settings.ensure_running, window, load_gui_settings, save_gui_settings)

    def _save_screenshot(self, window, path):
        """Development helper (--screenshot): render the window to a PNG."""
        paintable = Gtk.WidgetPaintable.new(window)
        width, height = window.get_width(), window.get_height()
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None:
            texture = window.get_native().get_renderer().render_texture(node, None)
            texture.save_to_png(path)
        self.quit()
        return False

    def _about(self, *_args):
        about = Adw.AboutDialog(
            application_name=_("Big Screen Monitor Display"), application_icon=APP_ID, version=__version__,
            developers=["Rafael Ruscher <rruscher@gmail.com>", "BigLinux Team"], copyright="© 2026 BigLinux Team",
            license_type=Gtk.License.GPL_3_0, website=PROJECT_URL,
            issue_url=ISSUES_NEW_URL,
            comments=_("Free hardware monitor for small USB displays, with themes, the Brother Away island, "
                       "the Kojiro studio and the Big Media Player."))
        about.add_acknowledgement_section(_("Testing"), [
            "Cristian Philipe <cristianphilipe1234@hotmail.com>",
            "Reinaldo Nunes Rodrigues Junior <reinaldodeuseamor8@gmail.com>",
            "Leandro Silva <leandroruizbrabo@ig.com>",
        ])
        about.present(self.props.active_window)


def main(argv):
    return ConfigApp().run(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
