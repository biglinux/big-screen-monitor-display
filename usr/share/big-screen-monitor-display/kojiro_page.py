"""Kojiro tab of the configuration window: Design Studio + inspector.

The page edits ``values["kojiro"]`` (all displays) or the Kojiro layout of
one display (``values["displays"][id]["kojiro"]``). Changes show at once in
the canvas; "Apply" (or Ctrl+S, or the "Live on the display" switch) sends
them to the service, which redraws without restarting.
"""

import copy
import json
import os
import threading

import psutil
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from bsmd import settings, telemetry  # noqa: E402
from bsmd.i18n import N_, _, ngettext  # noqa: E402
from bsmd.kojiro import data as kdata  # noqa: E402
from bsmd.kojiro import model, presets, store, wallpaper, widgets  # noqa: E402
from bsmd.kojiro.engine import KojiroTheme  # noqa: E402
from bsmd.themes import REGISTRY  # noqa: E402
from gui import components as ui  # noqa: E402
from kojiro_editor import DesignCanvas, EditorState, PreviewWorker  # noqa: E402

PREVIEW_SIZES = (("800x480", (800, 480)), ("480x320", (480, 320)), ("1024x600", (1024, 600)),
                 ("1280x720", (1280, 720)), ("1920x480 — ultrawide", (1920, 480)), ("480x480", (480, 480)),
                 ("160x80 — micro", (160, 80)))
STYLE_LABELS = {
    "ring": N_("Ring"), "semi": N_("Semicircle"), "arc": N_("Arc"), "double": N_("Double ring"),
    "gauge": N_("Gauge with needle"), "bar": N_("Bar"), "bar_segmented": N_("Segmented bar"),
    "bar_gradient": N_("Gradient bar"), "bar_vertical": N_("Vertical bar"), "thermo": N_("Thermometer"),
    "graph_line": N_("Line graph"), "graph_area": N_("Area graph"), "graph_bars": N_("Bar graph"),
    "sparkline": N_("Sparkline"), "text": N_("Text"), "hud": N_("HUD panel"), "icon": N_("Icon and text"),
    "frame": N_("Futuristic frame"), "plain": N_("Plain"), "digital": N_("Digital (7 segments)"),
    "logo_name": N_("Logo and name"), "logo": N_("Logo only"), "name": N_("Name only"), "bars": N_("Bars"),
    "grid": N_("Grid"), "list": N_("List"), "line": N_("Line"), "glow_line": N_("Light line"), "dots": N_("Dots"),
    "corners": N_("Corner brackets"), "box": N_("Box"),
}
ANCHOR_LABELS = (("auto", N_("Automatic")), ("tl", N_("Top left")), ("tc", N_("Top centre")),
                 ("tr", N_("Top right")), ("ml", N_("Middle left")), ("c", N_("Centre")),
                 ("mr", N_("Middle right")), ("bl", N_("Bottom left")), ("bc", N_("Bottom centre")),
                 ("br", N_("Bottom right")))
TEXT_STYLES = (("normal", N_("Normal")), ("mono", N_("Monospaced")), ("digital", N_("Digital")),
               ("pixel", N_("Pixel")))
STATUS_LINE = 24            # pixels of the line below the canvas
PALETTES = (
    (N_("Cyberpunk"), ("#42E8FF", "#F044DB", "#FF475C", "#83EF4C", "#FFD94A")),
    (N_("Matrix"), ("#33FF77", "#1EDB5A", "#7CFFA8")),
    (N_("Amber"), ("#FFB000", "#FF8A00", "#FFD15C")),
    (N_("Ice"), ("#7FD6FF", "#B8F1FF", "#5AA9FF", "#E8F4FF")),
    (N_("Sunset"), ("#FF6B6B", "#FFA94D", "#FFD43B", "#F783AC")),
    (N_("Mono"), ("#E8F4FF", "#AEB8C4")),
)
OPTION_LABELS = {
    "show_temp": N_("Show temperature"), "show_freq": N_("Show frequency"), "show_model": N_("Show model"),
    "temp_sensor": N_("Temperature sensor"), "index": N_("GPU"), "show_clock": N_("Show clock speed"),
    "show_vram": N_("Show VRAM"), "show_power": N_("Show power"),
    "show_values": N_("Show used / total"), "show_percent": N_("Show percentage"),
    "hide_when_none": N_("Hide when the computer has no swap"), "fan": N_("Fan"), "spin": N_("Spinning animation"),
    "show_rpm": N_("Show RPM"), "mount": N_("Mount point"), "show_io": N_("Show read/write"),
    "show_space": N_("Show used / total"), "iface": N_("Network interface"), "h24": N_("24-hour clock"),
    "seconds": N_("Show seconds"), "date": N_("Show date"), "weekday": N_("Show weekday"),
    "blink": N_("Blinking colon"), "date_format": N_("Date format"), "logo": N_("Logo"),
    "name": N_("Name (empty = detected)"), "show_name": N_("Show name"), "circle": N_("Circular frame"),
    "max": N_("Cores shown"), "count": N_("Processes"), "sort": N_("Sort by"), "text": N_("Text"),
}
WALLPAPER_LABELS = {"cyberpunk": N_("Cyberpunk"), "neon_grid": N_("Neon grid"), "minimal": N_("Minimal"),
                    "matrix": N_("Matrix"), "retro": N_("Retro"), "dark": N_("Dark"), "glass": N_("Glass"),
                    "industrial": N_("Industrial")}
CHOICE_LABELS = {"auto": N_("Automatic"), "none": N_("None"), "cpu": N_("CPU"), "memory": N_("Memory"),
                 "dmy": N_("Day/Month/Year"), "mdy": N_("Month/Day/Year"), "ymd": N_("Year-Month-Day")}


def _rgba(hex_color):
    rgba = Gdk.RGBA()
    rgba.parse(hex_color)
    return rgba


def _hex(rgba):
    return "#{:02X}{:02X}{:02X}".format(int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))


def _texture(image):
    image = image.convert("RGB")
    return Gdk.MemoryTexture.new(image.width, image.height, Gdk.MemoryFormat.R8G8B8,
                                 GLib.Bytes.new(image.tobytes()), image.width * 3)


def _store_writable():
    directory = os.path.dirname(settings.config_path())
    return bool(os.environ.get("BSM_CONFIG")) or (os.path.isdir(directory) and os.access(directory, os.W_OK))


def import_image(run_helper, read):
    """Keep the PNG that ``read`` returns with the wallpapers: (image id, error)."""
    try:
        png = read()
        if _store_writable():
            return store.save_wallpaper(png), None
        ok, message = run_helper(["import-wallpaper"], png)
    except (store.StoreError, OSError) as error:
        return None, str(error)
    return (message, None) if ok else (None, message)


def chosen_path(window, finish, result):
    """Path of the file picked in a dialog; None when there is none, which is said unless it was closed."""
    try:
        path = finish(result).get_path()
    except GLib.Error:
        return None
    if path is None:
        window._error(_("This file is not on this computer"), _("Copy it to a folder of this computer and try again."))
    return path


class LayerRow(Adw.ActionRow):
    """One widget in the Layers list."""

    def __init__(self, state, widget):
        super().__init__(title=_(model.type_label(widget["type"])), subtitle=widget["id"] + (
            f" · {_('group')} {widget['group']}" if widget.get("group") else ""), activatable=True)
        self.mark = Gtk.Image.new_from_icon_name("object-select-symbolic")
        self.add_prefix(self.mark)
        wid = widget["id"]
        self.eye = self._toggle(_("Visible"), lambda on: state.set_prop(wid, "visible", on))
        self.lock = self._toggle(_("Lock position"), lambda on: state.set_prop(wid, "locked", on))
        self.connect("activated", lambda _r: state.select(wid))

    def _toggle(self, label, changed):
        button = Gtk.ToggleButton(valign=Gtk.Align.CENTER, css_classes=["flat"], tooltip_text=label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        button.connect("toggled", lambda b: changed(b.get_active()))
        self.add_suffix(button)
        return button

    def show_state(self, widget, selected):
        self.mark.set_visible(selected)
        (self.add_css_class if selected else self.remove_css_class)("accent")
        visible, locked = widget.get("visible", True), widget.get("locked", False)
        self.eye.set_active(visible)
        self.eye.set_icon_name("view-reveal-symbolic" if visible else "view-conceal-symbolic")
        self.lock.set_active(locked)
        self.lock.set_icon_name("changes-prevent-symbolic" if locked else "changes-allow-symbolic")


class KojiroPage:
    def __init__(self, window, run_helper):
        self.window = window
        self.run_helper = run_helper
        self.target_id = None                   # a display with a layout of its own; None: all the others
        self.element = None                     # the widget shown in the Element tab
        self._element_built = ()
        self._layer_rows, self._layer_order = {}, None
        self._targets = self._sizes = None
        self._filling = False
        self._syncing = False
        self._live_source = None
        self.state = EditorState(self._config_from_values(), self._on_state_change)
        self.preview_size = self._initial_size()
        self.state.target = self.preview_size
        self.state.portrait = self.preview_size[1] > self.preview_size[0]
        self.worker = PreviewWorker(self._frame)
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # The tool row scrolls sideways on narrow windows instead of widening the window.
        self.widget.append(Gtk.ScrolledWindow(child=self._toolbar(), vscrollbar_policy=Gtk.PolicyType.NEVER,
                                              hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                              propagate_natural_height=True))
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True, vexpand=True)
        self.canvas = DesignCanvas(self.state, self._commit)
        self._canvas_actions()
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.append(self.canvas)
        self.status = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], margin_start=12, margin_end=12,
                                margin_bottom=6, ellipsize=3)
        left.append(self.status)
        paned.set_start_child(left)
        paned.set_resize_start_child(True)
        paned.set_shrink_start_child(False)
        paned.set_end_child(self._inspector())
        paned.set_resize_end_child(False)
        paned.set_shrink_end_child(False)
        self.widget.append(paned)
        self.paned = paned
        paned.connect("notify::orientation", lambda *_: GLib.idle_add(self._divide))
        ui.ADAPTIVE.add(paned)
        self._divide()
        shortcuts = Gtk.ShortcutController(scope=Gtk.ShortcutScope.GLOBAL)
        shortcuts.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("<Control>s"),
                                                Gtk.CallbackAction.new(self._save_shortcut)))
        self.widget.add_controller(shortcuts)
        history = Gtk.ShortcutController()          # wherever the focus is; a text entry undoes its own typing first
        for keys, step in (("<Control>z", self._undo), ("<Control><Shift>z|<Control>y", self._redo)):
            history.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(keys),
                                                  Gtk.CallbackAction.new(lambda *_, s=step: s())))
        self.widget.add_controller(history)
        self._refresh_background()
        self._refresh_appearance()
        self._refresh_general()
        self.refresh_all()
        threading.Thread(target=self._build_thumbnails, daemon=True).start()

    # ---------------------------------------------------------- config plumbing
    def _config_from_values(self):
        values = self.window.values
        if self.target_id:
            entry = (values.get("displays") or {}).get(self.target_id) or {}
            if isinstance(entry.get("kojiro"), dict):
                return entry["kojiro"]
        return values.get("kojiro") or model.defaults()

    def _write_values(self):
        config = copy.deepcopy(self.state.config)
        if self.target_id:
            self._set_own_layout(self.target_id, config)
        else:
            self.window.values["kojiro"] = config
            self.window._refresh_dirty()

    def _set_own_layout(self, display_id, config):
        """Give a display its own layout; None gives it back the common one."""
        displays = copy.deepcopy(self.window.values.get("displays") or {})
        entry = displays.setdefault(display_id, {})
        entry.pop("kojiro", None)
        if config is not None:
            entry["kojiro"] = config
        elif not entry:
            del displays[display_id]
        self.window.values["displays"] = displays
        self.window._refresh_dirty()

    def reload(self):
        """Window values were replaced (discard, restore, applied)."""
        self._fill_targets()
        self.state.config = copy.deepcopy(self._config_from_values())
        self.state.selection = []
        self.state.undo_stack.clear()
        self.state.redo_stack.clear()
        self.refresh_all()

    def _panels(self):
        """[(id, name, (width, height))] of the connected displays that show pictures."""
        names = self.window.values.get("displays") or {}
        panels = []
        for display in (self.window.status or {}).get("displays") or []:
            device = display.get("device") or {}
            if device.get("width") and device.get("height"):        # coolers report no pixel size
                name = (names.get(display["id"]) or {}).get("name") or display.get("name") or device["model"]
                panels.append((display["id"], name, (device["width"], device["height"])))
        return panels

    def _initial_size(self):
        panels = self._panels()
        return panels[0][2] if panels else tuple(self.state.config["ref"])

    def status_changed(self):
        """A display was plugged in, removed or renamed."""
        self._fill_targets()
        self._fill_sizes()

    # ---------------------------------------------------------- change flow
    def _on_state_change(self, kind):
        if kind == "edit":
            self._write_values()
            self.request_render()
            self._schedule_live()
        self.canvas.queue_draw()
        self._show_state()
        if kind == "selection":
            self._commit()

    def _commit(self):
        """Says what the canvas shows only as a drawing."""
        if self.state.primary():
            self.canvas.announce(self._selection_text(), Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _show_state(self):
        """Bring every tab to the layout, whatever changed it: the canvas, a tab or undo."""
        widget = self.state.primary()
        built = widget and (widget["id"], widget["type"], len(self.state.selection), self.preview_size)
        self.element = widget
        if built != self._element_built:
            self._element_built = built
            self._rebuild_element()
        self._show_layers()
        self._syncing = True
        try:
            for _page, _groups, shown in self._tabs.values():
                for entry in shown:
                    show, get, last = entry
                    value = get()
                    if value != last:
                        entry[2] = value
                        show(value)
        finally:
            self._syncing = False
        self._update_status()

    def request_render(self):
        settings_extra = {"language": self.window.values.get("language")}
        needs = kdata.needs(self.state.widgets())
        collector = getattr(self.window, "collector", None)
        if collector is not None:
            collector.want_fans = collector.want_fans or needs["fans"]
            collector.want_disks = set(collector.want_disks) | needs["disks"]
            collector.want_processes = collector.want_processes or needs["processes"]
            collector.want_addrs = collector.want_addrs or needs["addrs"]
        self.worker.submit(self.state.config, self.preview_size, settings_extra)

    def _frame(self, image, size):
        self.canvas.set_frame(image, size)
        return False

    def refresh_all(self):
        resized, self.state.target = self.state.target != self.preview_size, self.preview_size
        self.state.portrait = self.preview_size[1] > self.preview_size[0]
        self._fill_sizes()
        self.request_render()
        self.canvas.queue_draw()
        if resized and self.paned.get_orientation() == Gtk.Orientation.VERTICAL:
            self._divide()
        self._show_state()

    def _divide(self):
        """Side by side the canvas is wide; stacked it takes the height of the preview, the inspector the rest."""
        stacked = self.paned.get_orientation() == Gtk.Orientation.VERTICAL
        self.paned.set_resize_start_child(not stacked)
        self.paned.set_resize_end_child(stacked)
        if stacked:
            width, height = self.preview_size
            preview = round(max(0, self.paned.get_width() - 24) * height / width) + 24
            lowest = self.canvas.get_size_request().height
            self.paned.set_position(max(lowest, min(preview, self.paned.get_height() // 2)) + STATUS_LINE)
        else:
            self.paned.set_position(640)
        return GLib.SOURCE_REMOVE

    def set_active(self, active):
        self.worker.active = active
        if active:
            self.request_render()

    def _update_status(self):
        orientation = _("portrait") if self.state.portrait else _("landscape")
        auto = _(" (automatic layout)") if self.state.portrait and self.state.portrait_is_auto() else ""
        text = f"{self.preview_size[0]}×{self.preview_size[1]} · {orientation}{auto}"
        text += " · " + (self._selection_text() if self.state.primary() else
                         _("click a widget to edit it; drag on empty space to select several"))
        self.status.set_label(text)
        self.undo_button.set_sensitive(bool(self.state.undo_stack))
        self.redo_button.set_sensitive(bool(self.state.redo_stack))

    def _selection_text(self):
        widget = self.state.primary()
        x, y, w, h = self.state.box(widget)
        return (f"{widget['id']}{self._others_text()}: X {x:.0f}  Y {y:.0f}  W {w:.0f}  H {h:.0f} "
                f"({x / self.preview_size[0] * 100:.1f}%, {y / self.preview_size[1] * 100:.1f}%)")

    def _others_text(self):
        others = len(self.state.selection) - 1
        return ngettext(" (+{n} selected)", " (+{n} selected)", others).format(n=others) if others > 0 else ""

    def _schedule_live(self):
        if not self.live_switch.get_active():
            return
        if self._live_source:
            GLib.source_remove(self._live_source)
        self._live_source = GLib.timeout_add(1200, self._live_apply)

    def _live_apply(self):
        self._live_source = None
        if self.window.apply_spinner.get_visible():         # an earlier change is still being saved
            self._schedule_live()
        elif self.window.apply_button.get_sensitive():
            self.window._apply()
        return False

    def _save_shortcut(self, *_args):
        if self.window.current_section == "kojiro" and self.window.apply_button.get_sensitive():
            self.window._apply()
            return True
        return False

    # ---------------------------------------------------------- toolbar
    def _button(self, icon, tooltip, callback, label=None):
        button = Gtk.Button(icon_name=icon, tooltip_text=tooltip, css_classes=["flat"]) if not label else \
            Gtk.Button(label=label, tooltip_text=tooltip, css_classes=["flat"])
        button.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        button.connect("clicked", lambda *_: callback())
        return button

    def _toolbar(self):
        bar = Gtk.Box(spacing=4, margin_start=8, margin_end=8, margin_top=6, margin_bottom=6)
        self.target_combo = Gtk.DropDown(tooltip_text=_("Which display this layout belongs to"))
        self.target_combo.connect("notify::selected", self._target_changed)
        bar.append(self.target_combo)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        add_menu = Gio.Menu()
        groups = (("cpu", "gpu", "ram", "swap", "vram", "fan", "encdec", "disk", "net_down", "net_up"),
                  ("clock", "distro", "cores", "processes", "uptime", "hostname", "kernel", "ip", "battery", "power"),
                  ("text", "separator", "frame"))
        for group in groups:
            section = Gio.Menu()
            for widget_type in group:
                section.append(_(model.type_label(widget_type)), f"kojiro.add::{widget_type}")
            add_menu.append_section(None, section)
        add = Gtk.MenuButton(icon_name="list-add-symbolic", menu_model=add_menu, tooltip_text=_("Add widget"),
                             css_classes=["suggested-action"])
        add.update_property([Gtk.AccessibleProperty.LABEL], [_("Add widget")])
        bar.append(add)
        self.undo_button = self._button("edit-undo-symbolic", _("Undo (Ctrl+Z)"), self._undo)
        self.redo_button = self._button("edit-redo-symbolic", _("Redo (Ctrl+Shift+Z)"), self._redo)
        bar.append(self.undo_button)
        bar.append(self.redo_button)
        bar.append(self._button("edit-copy-symbolic", _("Duplicate (Ctrl+D)"), lambda: self._act("duplicate")))
        bar.append(self._button("user-trash-symbolic", _("Delete (Del)"), lambda: self._act("delete")))
        align_menu = Gio.Menu()
        for label, action in ((N_("Align left"), "left"), (N_("Centre horizontally"), "hcenter"),
                              (N_("Align right"), "right"), (N_("Align top"), "top"),
                              (N_("Centre vertically"), "vcenter"), (N_("Align bottom"), "bottom")):
            align_menu.append(_(label), f"kojiro.align::{action}")
        distribute = Gio.Menu()
        distribute.append(_("Distribute horizontally"), "kojiro.distribute::h")
        distribute.append(_("Distribute vertically"), "kojiro.distribute::v")
        align_menu.append_section(None, distribute)
        order = Gio.Menu()
        for label, action in ((N_("Bring to front"), "top"), (N_("Bring forward"), "up"),
                              (N_("Send backward"), "down"), (N_("Send to back"), "bottom")):
            order.append(_(label), f"kojiro.restack::{action}")
        align_menu.append_section(None, order)
        groupm = Gio.Menu()
        groupm.append(_("Group (Ctrl+G)"), "kojiro.group")
        groupm.append(_("Ungroup (Ctrl+Shift+G)"), "kojiro.ungroup")
        groupm.append(_("Copy style (Ctrl+Shift+C)"), "kojiro.copy_style")
        groupm.append(_("Paste style (Ctrl+Shift+V)"), "kojiro.paste_style")
        align_menu.append_section(None, groupm)
        bar.append(Gtk.MenuButton(icon_name="view-grid-symbolic", menu_model=align_menu,
                                  tooltip_text=_("Align, distribute, order and group")))
        # View options in one menu, so the studio fits narrower windows.
        view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=8, margin_bottom=8,
                       margin_start=8, margin_end=8)
        self.grid_toggle = Gtk.CheckButton(label=_("Show grid"))
        self.grid_toggle.connect("toggled", lambda b: self._canvas_flag("show_grid", b.get_active()))
        self.snap_toggle = Gtk.CheckButton(label=_("Snap to edges, centres and other widgets"), active=True)
        self.snap_toggle.connect("toggled", lambda b: self._canvas_flag("snap", b.get_active()))
        self.margin_toggle = Gtk.CheckButton(label=_("Show safe margins"), active=True)
        self.margin_toggle.connect("toggled", lambda b: self._canvas_flag("show_margins", b.get_active()))
        self.demo_toggle = Gtk.CheckButton(label=_("Demo data"),
                                           tooltip_text=_("Moving sample values instead of this computer's data"))
        self.demo_toggle.connect("toggled", self._demo_toggled)
        for widget in (self.grid_toggle, self.snap_toggle, self.margin_toggle, self.demo_toggle):
            view.append(widget)
        bar.append(Gtk.MenuButton(icon_name="view-reveal-symbolic", popover=Gtk.Popover(child=view),
                                  tooltip_text=_("View: grid, snapping, margins, demo data")))
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.size_combo = Gtk.DropDown(tooltip_text=_("Preview resolution"))
        self.size_combo.connect("notify::selected", self._size_changed)
        bar.append(self.size_combo)
        rotate = self._button("object-rotate-right-symbolic", _("Switch portrait / landscape"), self._rotate_preview)
        bar.append(rotate)
        spacer = Gtk.Box(hexpand=True)
        bar.append(spacer)
        live = Gtk.Box(spacing=6)
        live.append(Gtk.Label(label=_("Live")))
        self.live_switch = Gtk.Switch(valign=Gtk.Align.CENTER,
                                      tooltip_text=_("Apply every change to the connected display automatically"))
        live.append(self.live_switch)
        bar.append(live)
        self.actions = Gio.SimpleActionGroup()
        for name, callback in (("add", lambda p: self._add(p.get_string())),
                               ("align", lambda p: self._act("align", p.get_string())),
                               ("distribute", lambda p: self._act("distribute", p.get_string())),
                               ("restack", lambda p: self._act("restack", p.get_string()))):
            action = Gio.SimpleAction.new(name, GLib.VariantType.new("s"))
            action.connect("activate", lambda _a, param, cb=callback: cb(param))
            self.actions.add_action(action)
        for name in ("group", "ungroup", "copy_style", "paste_style"):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, n=name: self._act(n))
            self.actions.add_action(action)
        self.window.insert_action_group("kojiro", self.actions)
        self._fill_targets()
        return bar

    def _canvas_actions(self):
        group = self.canvas.menu_actions
        for name, handler in (("duplicate", lambda: self._act("duplicate")), ("delete", lambda: self._act("delete")),
                              ("front", lambda: self._act("restack", "top")),
                              ("back", lambda: self._act("restack", "bottom")),
                              ("lock", self._toggle_lock), ("hide", lambda: self._set_selected("visible", False)),
                              ("copy_style", lambda: self._act("copy_style")),
                              ("paste_style", lambda: self._act("paste_style")),
                              ("group", lambda: self._act("group")), ("ungroup", lambda: self._act("ungroup"))):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, h=handler: h())
            group.add_action(action)

    def _canvas_flag(self, name, value):
        setattr(self.canvas, name, value)
        self.canvas.queue_draw()

    def _act(self, name, arg=None):
        method = getattr(self.state, name)
        done = method(arg) if arg is not None else method()
        if name == "copy_style":
            self.window.toast(_("Style copied."))
        elif name == "duplicate" and not done:
            self.window.toast(_("Widget limit reached."))

    def _add(self, widget_type):
        if self.state.add(widget_type) is None:
            self.window.toast(_("Widget limit reached."))
        self.canvas.grab_focus()

    def _undo(self):
        return self.state.undo()

    def _redo(self):
        return self.state.redo()

    def _toggle_lock(self):
        primary = self.state.primary()
        if primary:
            self._set_selected("locked", not primary.get("locked"))

    def _set_selected(self, key, value):
        self.state.set_props_selected(key, value)

    def _fill_targets(self):
        displays = self.window.values.get("displays") or {}
        own = {display_id for display_id, entry in displays.items() if isinstance(entry.get("kojiro"), dict)}
        names = {display_id: name for display_id, name, _size in self._panels()}
        targets = [(None, _("All displays"))]
        for display_id in sorted(own | set(names)):
            name = names.get(display_id) or displays[display_id].get("name") or display_id
            targets.append((display_id, name if display_id in own else name + _(" (uses the common layout)")))
        if self.target_id not in own:
            self.target_id = None
        self._targets = self._fill(self.target_combo, self._targets, targets,
                                   [target for target, _label in targets].index(self.target_id))

    def _fill(self, combo, old, new, selected):
        """Show the choices ``new`` ((value, label) pairs) with one selected, which chooses nothing."""
        self._filling = True
        if new != old:
            combo.set_model(Gtk.StringList.new([label for _value, label in new]))
        combo.set_selected(selected)
        self._filling = False
        return new

    def _target_changed(self, combo, _pspec):
        if self._filling:
            return
        target = self._targets[combo.get_selected()][0]
        if target == self.target_id:
            return
        displays = self.window.values.get("displays") or {}
        if target is None or isinstance((displays.get(target) or {}).get("kojiro"), dict):
            self._show_target(target)
            return
        dialog = Adw.AlertDialog(heading=_("Create a layout for this display?"),
                                 body=_("This display uses the common Kojiro layout. A copy will be made that "
                                        "you can change without affecting the other displays."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("copy", _("Create own layout"))
        dialog.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)

        def done(_d, response):
            if response == "copy":
                self._create_layout(target, copy.deepcopy(self.window.values.get("kojiro") or model.defaults()))
            else:
                self._fill_targets()            # back to the layout on the canvas
        dialog.connect("response", done)
        dialog.present(self.window)

    def _create_layout(self, display_id, config):
        self._set_own_layout(display_id, config)
        self._show_target(display_id)
        self._schedule_live()

    def _use_common_layout(self):
        display_id, config = self.target_id, self.window.values["displays"][self.target_id]["kojiro"]
        self._set_own_layout(display_id, None)
        self._show_target(None)
        self._schedule_live()
        self.window.toast(_("This display uses the common layout again."),
                          (_("Undo"), lambda: self._create_layout(display_id, config)))

    def _show_target(self, target):
        self.target_id = target
        self.preview_size = next((size for display_id, _name, size in self._panels() if display_id == target),
                                 self.preview_size)
        self.reload()

    def _fill_sizes(self):
        sizes = [(size, f"{name} — {size[0]}x{size[1]}") for _id, name, size in self._panels()]
        known = {size for size, _label in sizes}
        sizes += [(size, label) for label, size in PREVIEW_SIZES if size not in known]
        shapes = [sorted(size) for size, _label in sizes]
        if sorted(self.preview_size) not in shapes:         # its display was unplugged
            sizes.append((self.preview_size, "{}x{}".format(*self.preview_size)))
            shapes.append(sorted(self.preview_size))
        self._sizes = self._fill(self.size_combo, self._sizes, sizes, shapes.index(sorted(self.preview_size)))

    def _size_changed(self, combo, _pspec):
        if self._filling:
            return
        size = self._sizes[combo.get_selected()][0]
        if self.preview_size[1] > self.preview_size[0] and size[0] > size[1]:
            size = (size[1], size[0])
        self.preview_size = size
        self.state.selection = []
        self.refresh_all()

    def _rotate_preview(self):
        self.preview_size = (self.preview_size[1], self.preview_size[0])
        self.state.selection = []
        self.refresh_all()

    def _demo_toggled(self, button):
        self.worker.demo = button.get_active()
        self.request_render()

    # ---------------------------------------------------------- inspector
    def _inspector(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, width_request=320)
        self.inspector = Adw.ViewStack(vexpand=True)
        margins = {"margin_start": 8, "margin_end": 8, "margin_top": 4}
        if hasattr(Adw, "InlineViewSwitcher"):          # libadwaita 1.7+
            switcher = Adw.InlineViewSwitcher(stack=self.inspector, **margins,
                                              display_mode=Adw.InlineViewSwitcherDisplayMode.ICONS)
            switcher.add_css_class("flat")
        else:                                           # libadwaita 1.6 (the minimum): same pages, wider tabs
            switcher = Adw.ViewSwitcher(stack=self.inspector, policy=Adw.ViewSwitcherPolicy.NARROW, **margins)
        box.append(switcher)
        box.append(self.inspector)
        self._tabs = {}             # name -> (page, its groups, [show, get, value shown] of what follows the layout)
        for name, title, icon in (("element", _("Element"), "document-edit-symbolic"),
                                  ("layers", _("Layers"), "view-list-symbolic"),
                                  ("background", _("Background"), "image-x-generic-symbolic"),
                                  ("appearance", _("Appearance"), "applications-graphics-symbolic"),
                                  ("general", _("General"), "emblem-system-symbolic"),
                                  ("advanced", _("Advanced"), "applications-engineering-symbolic")):
            page = Adw.PreferencesPage()
            self._tabs[name] = (page, [], [])
            self.inspector.add_titled_with_icon(page, name, title, icon)
        self._layers_list()
        self.inspector.connect("notify::visible-child-name", lambda *_: self._refresh_advanced())
        return box

    def _start(self, tab):
        """Empty a tab; the groups that follow are added to it."""
        page, groups, shown = self._tabs[tab]
        for group in groups:
            page.remove(group)
        groups.clear()
        shown.clear()
        self._tab = tab

    def _group(self, title, description=None):
        group = Adw.PreferencesGroup(title=title)
        if description:
            group.set_description(description)
        page, groups, _shown = self._tabs[self._tab]
        page.add(group)
        groups.append(group)
        return group

    def _follow(self, show, get):
        """``show`` what ``get`` returns, now and after each change of the layout."""
        value = get()
        show(value)
        self._tabs[self._tab][2].append([show, get, value])

    def _highlight(self, button, get):
        self._follow(lambda on: (button.add_css_class if on else button.remove_css_class)("suggested-action"), get)

    # -- generic rows
    def _switch_row(self, title, get, callback, subtitle=None):
        row = Adw.SwitchRow(title=title)
        self._follow(row.set_active, get)
        if subtitle:
            row.set_subtitle(subtitle)
        row.connect("notify::active", lambda r, _p: None if self._syncing else callback(r.get_active()))
        return row

    def _combo_row(self, title, options, get, callback, subtitle=None):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new([label for _v, label in options]))
        if subtitle:
            row.set_subtitle(subtitle)
        values = [v for v, _l in options]
        self._follow(lambda value: row.set_selected(values.index(value) if value in values else 0), get)
        row.connect("notify::selected", lambda r, _p: None if self._syncing else callback(values[r.get_selected()]))
        return row

    def _spin_row(self, title, low, high, step, get, callback, digits=0, subtitle=None):
        row = Adw.SpinRow.new_with_range(low, high, step)
        row.set_title(title)
        row.set_digits(digits)
        self._follow(row.set_value, get)
        if subtitle:
            row.set_subtitle(subtitle)
        row.connect("notify::value", lambda r, _p: None if self._syncing else callback(
            r.get_value() if digits else int(r.get_value())))
        return row

    def _scale_row(self, title, low, high, get, callback, step=1):
        row = Adw.ActionRow(title=title)
        scale = ui.slider(low, high, step)
        self._follow(scale.set_value, get)
        scale.set_size_request(150, -1)
        scale.set_draw_value(True)
        scale.set_value_pos(Gtk.PositionType.RIGHT)
        scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
        scale.connect("value-changed", lambda s: None if self._syncing else callback(int(s.get_value())))
        row.add_suffix(scale)
        return row

    def _color_row(self, title, get, callback):
        row = Adw.ActionRow(title=title)
        button = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        self._follow(lambda value: button.set_rgba(_rgba(value)), get)
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        button.connect("notify::rgba", lambda b, _p: None if self._syncing else callback(_hex(b.get_rgba())))
        row.add_suffix(button)
        row.set_activatable_widget(button)
        return row

    def _entry_row(self, title, get, callback, limit=80):
        row = Adw.EntryRow(title=title, show_apply_button=True)
        self._follow(row.set_text, get)
        row.connect("apply", lambda r: callback(r.get_text()[:limit]))
        return row

    def _font_row(self, title, get, callback):
        row = ui.plain_row(title)
        self._follow(lambda value: row.set_subtitle(_("Default") if value == "default" else value), get)
        button = Gtk.FontDialogButton(dialog=Gtk.FontDialog(), level=Gtk.FontLevel.FAMILY, valign=Gtk.Align.CENTER)
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])

        def chosen(b, _p):
            if self._syncing or b.get_font_desc() is None:
                return
            family = b.get_font_desc().get_family() or "default"
            if family != "default" and not model.FONT_FAMILY.match(family):
                self.window.toast(_("This font name cannot be used; choose another font."))
                return
            callback(family)
        button.connect("notify::font-desc", chosen)
        reset = Gtk.Button(icon_name="edit-clear-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                           tooltip_text=_("Use the default font"))
        reset.update_property([Gtk.AccessibleProperty.LABEL], [_("Use the default font")])
        reset.connect("clicked", lambda _b: callback("default"))
        row.add_suffix(button)
        row.add_suffix(reset)
        return row

    # -- element tab
    def _rebuild_element(self):
        self._syncing = True
        try:
            self._start("element")
            if self.element is None:
                self._element_empty()
            else:
                self._element_for(self.element)
        finally:
            self._syncing = False

    def _element_empty(self):
        group = self._group(_("No widget selected"),
                            _("Click a widget in the editor, or add one below. Drag to move, use the handles to "
                              "resize. Shift-click selects several."))
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, row_spacing=6,
                           column_spacing=6, margin_top=6)
        for widget_type in model.widget_types():
            button = Gtk.Button(label=_(model.type_label(widget_type)))
            button.connect("clicked", lambda _b, t=widget_type: self._add(t))
            flow.append(button)
        group.add(flow)

    def _element_for(self, w):
        wid = w["id"]
        widget_type = w["type"]
        set_prop = lambda key: (lambda value: self.state.set_prop(wid, key, value))  # noqa: E731
        set_opt = lambda key: (lambda value: self.state.set_opt(wid, key, value))   # noqa: E731
        prop = lambda key: (lambda: self.element[key])                              # noqa: E731
        title = _(model.type_label(widget_type)) + self._others_text()
        head = self._group(title, wid)
        head.add(self._switch_row(_("Visible"), prop("visible"), set_prop("visible")))
        head.add(self._switch_row(_("Lock position"), prop("locked"), set_prop("locked")))
        styles = model.WIDGET_TYPES[widget_type][1]
        if len(styles) > 1:
            head.add(self._combo_row(_("Style"), [(s, _(STYLE_LABELS.get(s, s))) for s in styles], prop("style"),
                                     set_prop("style")))
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6)
        for label, handler in ((_("Duplicate"), lambda: self._act("duplicate")),
                               (_("Reset style"), lambda: self._act("reset_widget")),
                               (_("Delete"), lambda: self._act("delete"))):
            button = Gtk.Button(label=label)
            if label == _("Delete"):
                button.add_css_class("destructive-action")
            button.connect("clicked", lambda _b, h=handler: h())
            actions.append(button)
        head.add(actions)

        geometry = self._group(_("Position and size"),
                               _("In pixels of the preview resolution."))
        tw, th = self.preview_size
        unlocked = lambda: not self.element["locked"]                               # noqa: E731
        for index, (label, high) in enumerate(((_("X"), tw), (_("Y"), th), (_("Width"), tw), (_("Height"), th))):
            row = self._spin_row(label, -high, high * 2, 1, lambda i=index: round(self.state.box(self.element)[i]),
                                 lambda value, i=index: self._geometry_edit(i, value))
            self._follow(row.set_sensitive, unlocked)
            geometry.add(row)
        geometry.add(self._combo_row(_("Anchor"), [(k, _(v)) for k, v in ANCHOR_LABELS], prop("anchor"),
                                     set_prop("anchor"),
                                     _("Corner or edge the widget stays attached to on other screen sizes.")))
        geometry.add(self._spin_row(_("Rotation"), -180, 180, 5, prop("rotation"), set_prop("rotation")))
        center = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6)
        for label, mode in ((_("Centre H"), "hcenter"), (_("Centre V"), "vcenter")):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _b, m=mode: self._act("align", m))
            center.append(button)
        self._follow(center.set_sensitive, unlocked)
        geometry.add(center)

        colors = self._group(_("Colours and effects"))
        colors.add(self._color_row(_("Main colour"), prop("color"), set_prop("color")))
        colors.add(self._color_row(_("Secondary colour"), prop("color2"), set_prop("color2")))
        colors.add(self._color_row(_("Text colour"), prop("text_color"), set_prop("text_color")))
        colors.add(self._scale_row(_("Glow"), 0, 100, prop("glow"), set_prop("glow")))
        colors.add(self._scale_row(_("Opacity"), 10, 100, prop("opacity"), set_prop("opacity")))
        colors.add(self._switch_row(_("Shadow"), prop("shadow"), set_prop("shadow")))

        text = self._group(_("Text"))
        text.add(self._font_row(_("Font"), prop("font"), set_prop("font")))
        text.add(self._switch_row(_("Bold"), prop("bold"), set_prop("bold")))
        text.add(self._spin_row(_("Text size (%)"), 50, 200, 5, prop("font_scale"), set_prop("font_scale")))
        text.add(self._combo_row(_("Text style"), [(k, _(v)) for k, v in TEXT_STYLES], prop("text_style"),
                                 set_prop("text_style")))
        align = self._combo_row(_("Alignment"), [("left", _("Left")), ("center", _("Centre")), ("right", _("Right"))],
                                prop("align"), set_prop("align"))
        self._follow(align.set_visible, lambda: widgets.uses_align(self.element))
        text.add(align)
        text.add(self._entry_row(_("Label (empty = automatic)"), prop("label"), set_prop("label"), 24))
        text.add(self._switch_row(_("Show label"), prop("show_label"), set_prop("show_label")))
        text.add(self._switch_row(_("Show icon"), prop("show_icon"), set_prop("show_icon")))
        if widget_type in ("cpu", "gpu", "ram", "swap", "vram"):
            text.add(self._spin_row(_("Decimals"), 0, 2, 1, prop("decimals"), set_prop("decimals")))
        if widget_type in model.UNITS:
            units = model.UNITS[widget_type]
            labels = {"auto_bytes": _("Automatic (KB/s, MB/s)"), "c": _("Celsius"), "f": _("Fahrenheit")}
            text.add(self._combo_row(_("Unit"), [(u, labels.get(u, u)) for u in units],
                                     lambda: self.element["unit"] or units[0], set_prop("unit")))

        panel = self._group(_("Background panel"))
        panel.add(self._color_row(_("Panel colour"), prop("bg"), set_prop("bg")))
        panel.add(self._scale_row(_("Panel opacity"), 0, 100, prop("bg_opacity"), set_prop("bg_opacity")))
        panel.add(self._scale_row(_("Frosted glass (blur behind)"), 0, 20, prop("frost"), set_prop("frost")))
        panel.add(self._spin_row(_("Border"), 0, 8, 1, prop("border"), set_prop("border")))
        panel.add(self._color_row(_("Border colour"), prop("border_color"), set_prop("border_color")))
        panel.add(self._scale_row(_("Corner radius (%)"), 0, 50, prop("radius"), set_prop("radius")))

        opts = model.OPTIONS.get(widget_type, {})
        if opts or widget_type not in model.STATIC_TYPES:
            data_group = self._group(_("Data"))
            for key, spec in opts.items():
                data_group.add(self._option_row(key, spec, lambda k=key: self.element["opts"][k], set_opt(key)))
            if widget_type not in model.STATIC_TYPES:
                data_group.add(self._spin_row(_("Update interval (s)"), 0, 60, 0.5, prop("refresh"),
                                              set_prop("refresh"), digits=1,
                                              subtitle=_("0 = automatic ({s} s)").format(
                                                  s=model.default_refresh(widget_type))))
                data_group.add(self._switch_row(_("Hide when unavailable"), prop("hide_unavailable"),
                                                set_prop("hide_unavailable")))
                data_group.add(self._switch_row(_("Smooth transitions"), prop("smooth"), set_prop("smooth")))
        if model.WIDGET_TYPES[widget_type][5]:
            alerts = self._group(_("Alerts"),
                                 _("Colour changes gradually towards yellow and red. 0 = automatic: the hardware "
                                   "limit when the chip reports one."))
            alerts.add(self._switch_row(_("Alerts"), prop("alerts"), set_prop("alerts")))
            unit = "°C" if model.WIDGET_TYPES[widget_type][5] == "temp" else "%"
            alerts.add(self._spin_row(_("Warning from ({u})").format(u=unit), 0, 200, 1, prop("warn"),
                                      set_prop("warn"), digits=0))
            alerts.add(self._spin_row(_("Critical from ({u})").format(u=unit), 0, 200, 1, prop("crit"),
                                      set_prop("crit"), digits=0))
            alerts.add(self._switch_row(_("Blink when critical"), prop("blink_critical"),
                                        set_prop("blink_critical")))

    def _option_row(self, key, spec, get, callback):
        kind, constraint, _default = spec
        label = _(OPTION_LABELS.get(key, key))
        stats = telemetry.snapshot()
        if key == "index":
            options = [(-1, _("Automatic (dedicated card)"))]
            options += [(i, f"{i}: {g.get('name', 'GPU')}") for i, g in enumerate(stats.get("gpus") or [])
                        if g.get("path")]
            return self._combo_row(label, options, get, callback)
        if key == "mount":
            mounts = sorted({p.mountpoint for p in psutil.disk_partitions(all=False)
                             if not p.mountpoint.startswith(("/boot", "/snap", "/run", "/var/lib/docker"))})
            mounts = mounts or ["/"]
            if get() not in mounts:
                mounts.append(get())
            return self._combo_row(label, [(m, m) for m in mounts], get, callback)
        if key == "iface":
            names = sorted(psutil.net_if_addrs())
            options = [("auto", _("All interfaces"))] + [(n, n) for n in names if n != "lo"]
            return self._combo_row(label, options, get, callback)
        if key == "fan":
            fans = telemetry.find_fans()
            options = [("auto", _("First spinning fan"))] + [(f["id"], f["id"]) for f in fans]
            if get() not in [o[0] for o in options]:
                options.append((get(), get()))
            return self._combo_row(label, options, get, callback)
        if key == "temp_sensor":
            options = [("auto", _("Automatic (CPU package)"))]
            try:
                for chip, entries in psutil.sensors_temperatures().items():
                    for entry in entries:
                        sensor = f"{chip}/{entry.label or chip}"
                        if model.FONT_FAMILY.match(sensor.replace("/", "_")) and len(sensor) <= 64:
                            options.append((sensor, f"{sensor} — {entry.current:.0f}°C"))
            except Exception:  # noqa: BLE001
                pass
            return self._combo_row(label, options, get, callback)
        if kind == "bool":
            return self._switch_row(label, get, callback)
        if kind == "int":
            return self._spin_row(label, constraint[0], constraint[1], 1, get, callback)
        if kind == "choice":
            return self._combo_row(label, [(c, _(CHOICE_LABELS.get(c, c))) for c in constraint], get, callback)
        return self._entry_row(label, get, callback, constraint)

    def _geometry_edit(self, index, value):
        box = list(self.state.box(self.element))
        box[index] = max(4, value) if index >= 2 else value
        self.state.snapshot((self.element["id"], "geometry"))
        self.state.set_boxes({self.element["id"]: tuple(box)}, snapshot=False)

    # -- layers tab
    def _layers_list(self):
        self._start("layers")
        self.layers = self._group(_("Layers"), _("Top of the list is drawn on top. Click to select."))
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6)
        for icon, tip, how in (("go-top-symbolic", _("Bring to front"), "top"),
                               ("go-up-symbolic", _("Bring forward"), "up"),
                               ("go-down-symbolic", _("Send backward"), "down"),
                               ("go-bottom-symbolic", _("Send to back"), "bottom")):
            button = Gtk.Button(icon_name=icon, tooltip_text=tip)
            button.update_property([Gtk.AccessibleProperty.LABEL], [tip])
            button.connect("clicked", lambda _b, h=how: self._act("restack", h))
            buttons.append(button)
        self.layers.add(buttons)

    def _show_layers(self):
        layers = self.state.widgets()
        order = [(w["id"], w["type"], w.get("group")) for w in reversed(layers)]
        if order != self._layer_order:
            for row in self._layer_rows.values():
                self.layers.remove(row)
            self._layer_rows = {w["id"]: LayerRow(self.state, w) for w in reversed(layers)}
            for row in self._layer_rows.values():
                self.layers.add(row)
            self._layer_order = order
        for widget in layers:
            self._layer_rows[widget["id"]].show_state(widget, widget["id"] in self.state.selection)

    # -- background tab
    def _refresh_background(self):
        self._syncing = True
        try:
            self._start("background")
            def wp(key):
                return lambda: self.state.config["wallpaper"][key]

            def setw(key):
                return lambda value: self.state.set_section("wallpaper", key, value)

            gallery = self._group(_("Wallpaper"),
                                  _("Built-in art, your own images, a colour or a gradient."))
            self.gallery = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3,
                                       min_children_per_line=2, row_spacing=6, column_spacing=6, homogeneous=True)
            for name in model.BUILTIN_WALLPAPERS:
                self.gallery.append(self._wallpaper_tile(f"builtin:{name}", _(WALLPAPER_LABELS.get(name, name))))
            for image_id, _path, _mtime in store.list_wallpapers():
                self.gallery.append(self._wallpaper_tile(f"user:{image_id}", _("Imported"), deletable=True))
            gallery.add(self.gallery)
            buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6)
            importer = Gtk.Button(label=_("Import image…"), css_classes=["suggested-action"])
            importer.connect("clicked", lambda *_: self._import_wallpaper())
            buttons.append(importer)
            gallery.add(buttons)
            solid = self._group(_("Colour or gradient"))
            solid.add(self._combo_row(_("Use"), [("image", _("The image above")), ("color", _("Solid colour")),
                                                 ("gradient", _("Gradient"))],
                                      self._wallpaper_kind,
                                      self._solid_mode))
            solid.add(self._color_row(_("Colour"), wp("color"), setw("color")))
            solid.add(self._color_row(_("Second colour"), wp("color2"), setw("color2")))
            solid.add(self._spin_row(_("Gradient angle"), 0, 359, 15, wp("angle"), setw("angle")))
            fit = self._group(_("Fit and position"))
            fit.add(self._combo_row(_("Fit"), [("cover", _("Fill the screen (crop)")),
                                               ("contain", _("Fit whole image")),
                                               ("stretch", _("Stretch")), ("center", _("Centre")),
                                               ("tile", _("Tile")), ("original", _("Original size"))],
                                    wp("fit"), setw("fit")))
            fit.add(self._scale_row(_("Zoom (%)"), 100, 400, wp("zoom"), setw("zoom")))
            fit.add(self._scale_row(_("Horizontal offset"), -100, 100, wp("offset_x"), setw("offset_x")))
            fit.add(self._scale_row(_("Vertical offset"), -100, 100, wp("offset_y"), setw("offset_y")))
            fit.add(self._combo_row(_("Rotation"), [(0, "0°"), (90, "90°"), (180, "180°"), (270, "270°")],
                                    wp("rotation"), setw("rotation")))
            fit.add(self._switch_row(_("Mirror"), wp("mirror"), setw("mirror")))
            fit.add(self._switch_row(_("Flip vertically"), wp("flip"), setw("flip")))
            adjust = self._group(_("Adjustments"))
            for key, label, low, high in (("brightness", _("Brightness"), 0, 200), ("contrast", _("Contrast"), 0, 200),
                                          ("saturation", _("Saturation"), 0, 200), ("gamma", _("Gamma"), 50, 200),
                                          ("blur", _("Blur"), 0, 20), ("darken", _("Darken"), 0, 90),
                                          ("vignette", _("Vignette"), 0, 100)):
                adjust.add(self._scale_row(label, low, high, wp(key), setw(key)))
            adjust.add(self._color_row(_("Tint colour"), wp("tint"), setw("tint")))
            adjust.add(self._scale_row(_("Tint strength"), 0, 100, wp("tint_strength"), setw("tint_strength")))
            adjust.add(self._scale_row(_("Text protection gradient"), 0, 100, wp("protect"), setw("protect")))
            adjust.add(self._combo_row(_("Gradient side"), [("bottom", _("Bottom")), ("top", _("Top")),
                                                            ("left", _("Left")), ("right", _("Right")),
                                                            ("both", _("Top and bottom"))],
                                       wp("protect_side"), setw("protect_side")))
            reset = Gtk.Button(label=_("Reset adjustments"), halign=Gtk.Align.END, margin_top=6)
            reset.connect("clicked", lambda *_: self._reset_adjustments())
            adjust.add(reset)
        finally:
            self._syncing = False

    def _wallpaper_kind(self):
        source = self.state.config["wallpaper"]["source"]
        return source if source in ("color", "gradient") else "image"

    def _wallpaper_tile(self, source, label, deletable=False):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, height_request=64)
        picture.add_css_class("card")
        picture.set_alternative_text(label)
        self._tile_pictures = getattr(self, "_tile_pictures", {})
        self._tile_pictures[source] = picture
        cached = getattr(self, "_thumbs", {}).get(source)
        if cached is not None:
            picture.set_paintable(cached)
        else:
            threading.Thread(target=self._tile_thumbnail, args=(source,), daemon=True).start()
        button = Gtk.Button(child=picture, css_classes=["flat"], tooltip_text=label)
        self._highlight(button, lambda: self.state.config["wallpaper"]["source"] == source)
        button.connect("clicked", lambda *_: self.state.set_section("wallpaper", "source", source))
        box.append(button)
        row = Gtk.Box(spacing=2)
        row.append(Gtk.Label(label=label, css_classes=["caption"], hexpand=True, xalign=0, ellipsize=3))
        if deletable:
            delete = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["flat"],
                                tooltip_text=_("Remove this wallpaper"))
            delete.update_property([Gtk.AccessibleProperty.LABEL], [_("Remove this wallpaper")])
            delete.connect("clicked", lambda *_: self._confirm_delete_wallpaper(source[5:]))
            row.append(delete)
        box.append(row)
        return box

    def _tile_thumbnail(self, source):
        try:
            texture = _texture(wallpaper.thumbnail(source, (150, 90)))
        except Exception:  # noqa: BLE001
            return
        self._thumbs = getattr(self, "_thumbs", {})
        self._thumbs[source] = texture

        def apply():
            picture = self._tile_pictures.get(source)
            if picture is not None:
                picture.set_paintable(texture)
            return False
        GLib.idle_add(apply)

    def _solid_mode(self, mode):
        wp = self.state.config["wallpaper"]
        if mode == "image":
            source = wp["source"] if wp["source"] not in ("color", "gradient") else "builtin:cyberpunk"
        else:
            source = mode
        self.state.set_section("wallpaper", "source", source)

    def _reset_adjustments(self):
        self.state.snapshot()
        for key, spec in model.WALLPAPER.items():
            if key not in ("source", "color", "color2", "angle"):
                self.state.config["wallpaper"][key] = spec[2]
        self.state.on_change("edit")

    def _import_wallpaper(self):
        dialog = Gtk.FileDialog(title=_("Choose a wallpaper"))
        image_filter = Gtk.FileFilter(name=_("Images"))
        for mime in ("image/png", "image/jpeg", "image/webp", "image/bmp", "image/gif", "image/svg+xml", "image/tiff"):
            image_filter.add_mime_type(mime)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(image_filter)
        dialog.set_filters(filters)
        dialog.open(self.window, None, self._import_chosen)

    def _import_chosen(self, dialog, result):
        path = chosen_path(self.window, dialog.open_finish, result)
        if path is None:
            return
        self.window.toast(_("Importing the image…"))
        self.window.run_busy(lambda: import_image(self.run_helper, lambda: store.normalize_image(path)), self._imported)

    def _imported(self, image_id, error):
        if error or not image_id or not model.WALLPAPER_ID.match(image_id):
            self.window._error(_("The image could not be imported"), error or _("Unknown error"))
            return
        wallpaper.clear_cache()
        self.state.set_section("wallpaper", "source", f"user:{image_id}")
        self._refresh_background()
        self.window.toast(_("Wallpaper imported. Your original file was not changed."))

    def _image_users(self, image_id):
        """Names of the layouts and logos that use an image, as edited here or as saved."""
        labels = {display_id: name for display_id, name, _size in self._panels()}
        users = []
        for values in (self.window.values, self.window.saved):
            for display_id, entry in [(None, values), *(values.get("displays") or {}).items()]:
                label = _("All displays") if display_id is None else \
                    labels.get(display_id) or entry.get("name") or display_id
                layout = entry.get("kojiro") if isinstance(entry.get("kojiro"), dict) else {}
                if label not in users and (layout.get("wallpaper", {}).get("source") == f"user:{image_id}" or
                                           entry.get("bmp_logo_custom") == image_id):
                    users.append(label)
        return users

    def _confirm_delete_wallpaper(self, image_id):
        body = _("Only the copy kept by this program is deleted; this cannot be undone.")
        users = self._image_users(image_id)
        if users:
            body += "\n\n" + _("In use by: {names}. An image that came with the program takes its place.").format(
                names=", ".join(users))
        dialog = Adw.AlertDialog(heading=_("Remove this wallpaper?"), body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, response: response == "remove" and self._delete_wallpaper(image_id))
        dialog.present(self.window)

    def _delete_wallpaper(self, image_id):
        def work():
            if not _store_writable():
                return self.run_helper(["remove-wallpaper", image_id])
            try:
                store.delete_wallpaper(image_id)
            except (store.StoreError, OSError) as error:
                return False, str(error)
            return True, ""

        def done(ok, message):
            if not ok:
                self.window._error(_("The wallpaper could not be removed"), message)
                return
            source = f"user:{image_id}"
            displays = self.window.values.get("displays") or {}
            for entry in (self.window.values, *displays.values()):
                config = entry.get("kojiro")
                if isinstance(config, dict) and config["wallpaper"]["source"] == source:
                    entry["kojiro"] = copy.deepcopy(config)
                    entry["kojiro"]["wallpaper"]["source"] = model.WALLPAPER["source"][2]
            wallpaper.clear_cache()
            self.state.forget_wallpaper(source)
            self._refresh_background()
        self.window.run_busy(work, done)

    # -- appearance tab
    def _refresh_appearance(self):
        self._syncing = True
        try:
            self._start("appearance")
            def theme(key):
                return lambda: self.state.config["theme"][key]

            def sett(key):
                return lambda value: self.state.set_section("theme", key, value)

            gallery = self._group(_("Presets"),
                                  _("Replaces the widgets with a ready-made composition (Ctrl+Z undoes it). "
                                    "An imported wallpaper is kept."))
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=2, min_children_per_line=2,
                               row_spacing=6, column_spacing=6, homogeneous=True)
            self._preset_pictures = {}
            for name in presets.names():
                title, description = presets.PRESETS[name]
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, height_request=86)
                picture.add_css_class("card")
                picture.set_alternative_text(_(title))
                thumb = getattr(self, "_preset_thumbs", {}).get(name)
                if thumb is not None:
                    picture.set_paintable(thumb)
                self._preset_pictures[name] = picture
                button = Gtk.Button(child=picture, css_classes=["flat"], tooltip_text=_(description))
                self._highlight(button, lambda n=name: self.state.config.get("preset") == n)
                button.connect("clicked", lambda _b, n=name: self._apply_preset(n))
                box.append(button)
                box.append(Gtk.Label(label=_(title).replace("Kojiro ", ""), css_classes=["caption"]))
                flow.append(box)
            gallery.add(flow)
            palette = self._group(_("Colour palette"),
                                  _("Recolours every widget with a palette."))
            pal_box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, row_spacing=6,
                                  column_spacing=6)
            for label, colors in PALETTES:
                button = Gtk.Button(label=_(label))
                button.connect("clicked", lambda _b, c=colors: self.state.recolor(list(c)))
                pal_box.append(button)
            palette.add(pal_box)
            text = self._group(_("Text and background effect"))
            text.add(self._font_row(_("Font for all widgets"), theme("font"), sett("font")))
            text.add(self._combo_row(_("Background effect"), [("none", _("None")), ("scanlines", _("Scanlines")),
                                                              ("grid", _("Grid")), ("dots", _("Dots"))],
                                     theme("bg_effect"), sett("bg_effect")))
            text.add(self._scale_row(_("Effect strength"), 0, 100, theme("bg_effect_strength"),
                                     sett("bg_effect_strength")))
            text.add(self._color_row(_("Effect colour"), theme("bg_effect_color"), sett("bg_effect_color")))
            text.add(self._combo_row(_("Readability panels"), [("auto", _("Automatic (bright or busy areas)")),
                                                               ("always", _("Always")), ("off", _("Never"))],
                                     theme("contrast_assist"), sett("contrast_assist"),
                                     _("Adds a dark translucent panel behind widgets that would be hard to read.")))
            anim = self._group(_("Animations and alerts"))
            anim.add(self._switch_row(_("Animations"), theme("animations"), sett("animations"),
                                      _("Fan spin, smooth values and pulses.")))
            anim.add(self._switch_row(_("Reduce motion"), theme("reduce_motion"), sett("reduce_motion")))
            anim.add(self._scale_row(_("Animation speed (%)"), 25, 300, theme("speed"), sett("speed")))
            anim.add(self._switch_row(_("Pulse on critical values"), theme("pulse"), sett("pulse")))
            anim.add(self._switch_row(_("Alerts"), theme("alerts"), sett("alerts"),
                                      _("Turns every visual alert off when disabled.")))
            anim.add(self._spin_row(_("Hysteresis"), 0, 20, 1, theme("hysteresis"), sett("hysteresis"), digits=1,
                                    subtitle=_("How far a value must drop before an alert ends.")))
            anim.add(self._spin_row(_("Cooldown (s)"), 0, 120, 1, theme("cooldown"), sett("cooldown"), digits=0,
                                    subtitle=_("Minimum time before an alert can calm down.")))
        finally:
            self._syncing = False

    def _apply_preset(self, name):
        self.state.apply_preset(name)
        self.window.toast(_("Preset applied. Ctrl+Z restores the previous layout."), (_("Undo"), self._undo))

    def _build_thumbnails(self):
        theme = KojiroTheme(REGISTRY["kojiro"])
        thumbs = {}

        class Ctx:
            demo = True
            target_fps = 8.0
        for name in presets.names():
            try:
                image = theme.render(400, 240, {"kojiro": presets.build(name)}, Ctx())
                thumbs[name] = _texture(image)
            except Exception:  # noqa: BLE001
                continue
        self._preset_thumbs = thumbs

        def apply():
            for name, picture in getattr(self, "_preset_pictures", {}).items():
                if name in thumbs:
                    picture.set_paintable(thumbs[name])
            return False
        GLib.idle_add(apply)

    # -- general tab
    def _refresh_general(self):
        self._syncing = True
        try:
            self._start("general")
            mine = self._group(_("My presets"),
                               _("Saved on this computer for your user."))
            saved, damaged = store.read_user_presets()
            for name, path in saved:
                row = ui.plain_row(name)
                use = Gtk.Button(label=_("Use"), valign=Gtk.Align.CENTER)
                use.connect("clicked", lambda _b, p=path: self._load_preset(p))
                delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                                    tooltip_text=_("Delete preset"))
                delete.update_property([Gtk.AccessibleProperty.LABEL], [_("Delete preset")])
                delete.connect("clicked", lambda _b, p=path: self._delete_preset(p))
                row.add_suffix(use)
                row.add_suffix(delete)
                mine.add(row)
            if damaged:
                mine.add(ui.plain_row(_("Files that could not be read"), ", ".join(damaged)))
            save = Gtk.Button(label=_("Save current layout as preset…"), halign=Gtk.Align.END, margin_top=6)
            save.connect("clicked", lambda *_: self._save_preset())
            mine.add(save)
            share = self._group(_("Import and export"),
                                _("Share layouts as a .json file, or as a package that can include the wallpaper."))
            for label, handler in ((_("Export layout (.json)…"), lambda: self._export(False)),
                                   (_("Export package (.kojiro.zip)…"), lambda: self._export(True)),
                                   (_("Import layout or package…"), self._import)):
                row = Adw.ActionRow(title=label, activatable=True)
                row.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
                row.connect("activated", lambda _r, h=handler: h())
                share.add(row)
            restore = Adw.ActionRow(title=_("Restore the default layout"), activatable=True)
            restore.add_suffix(Gtk.Image.new_from_icon_name("edit-undo-symbolic"))
            restore.connect("activated", lambda *_: self._apply_preset("cyberpunk"))
            share.add(restore)
            lay = self._group(_("Layout"),
                              _("Positions are stored relative to a reference resolution; anchors keep widgets in "
                                "place on other screens."))
            ref = Adw.ActionRow(title=_("Reference resolution"))
            self._follow(ref.set_subtitle, lambda: "{}×{}".format(*self.state.ref()))
            lay.add(ref)
            rebase = Adw.ActionRow(title=_("Use the preview resolution as reference"),
                                   subtitle=_("Keeps every widget where it is now"), activatable=True)
            rebase.connect("activated", lambda *_: self.state.rebase())
            lay.add(rebase)
            portrait = Adw.ActionRow(title=_("Portrait layout"))
            reset = Gtk.Button(label=_("Back to automatic"), valign=Gtk.Align.CENTER)
            reset.connect("clicked", lambda *_: self.state.reset_portrait())
            portrait.add_suffix(reset)

            def show_portrait(automatic):
                portrait.set_subtitle(_("Automatic (rearranged from the landscape layout)") if automatic
                                      else _("Customised"))
                reset.set_visible(not automatic)
            self._follow(show_portrait, self.state.portrait_is_auto)
            lay.add(portrait)
            common = Adw.ActionRow(title=_("Use the common layout"),
                                   subtitle=_("Removes the layout this display has of its own"), activatable=True)
            common.add_suffix(Gtk.Image.new_from_icon_name("edit-undo-symbolic"))
            common.connect("activated", lambda *_: self._use_common_layout())
            self._follow(common.set_visible, lambda: self.target_id is not None)
            lay.add(common)
            lay.add(self._spin_row(_("Grid size (px)"), 4, 64, 2, lambda: self.canvas.grid,
                                   lambda v: self._canvas_flag("grid", v)))
            lay.add(self._spin_row(_("Safe margin (px)"), 0, 64, 1, lambda: self.canvas.margin,
                                   lambda v: self._canvas_flag("margin", v)))
            lay.add(self._switch_row(_("Show overlaps of the selection"), lambda: self.canvas.show_overlaps,
                                     lambda v: self._canvas_flag("show_overlaps", v)))
            keys = self._group(_("Keyboard"))
            for combo, action in (("← ↑ → ↓", _("Move 1 px (Shift: 10 px)")), ("Del", _("Delete")),
                                  ("Ctrl+Z / Ctrl+Shift+Z", _("Undo / redo")), ("Ctrl+D", _("Duplicate")),
                                  ("Ctrl+A", _("Select all")), ("Ctrl+G", _("Group (Shift: ungroup)")),
                                  ("Ctrl+Shift+C / V", _("Copy / paste style")),
                                  ("Page Up / Down", _("Layer order (Ctrl: to front/back)")),
                                  ("Ctrl+S", _("Apply to the display")), ("Esc", _("Clear selection"))):
                keys.add(Adw.ActionRow(title=action, subtitle=combo))
        finally:
            self._syncing = False

    def _save_preset(self):
        dialog = Adw.AlertDialog(heading=_("Save preset"), body=_("Name of the preset:"))
        entry = Gtk.Entry(text=_("My layout"), max_length=40, activates_default=True)
        dialog.set_extra_child(entry)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("save", _("Save"))
        dialog.set_default_response("save")
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def done(_d, response):
            name = entry.get_text().strip()
            if response != "save" or not name:
                return
            if store.find_user_preset(name):
                self._confirm_replace_preset(name)
            else:
                self._write_preset(name)
        dialog.connect("response", done)
        dialog.present(self.window)

    def _confirm_replace_preset(self, name):
        dialog = Adw.AlertDialog(heading=_("Replace this preset?"),
                                 body=_("There is already a preset called “{name}”.").format(name=name))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("replace", _("Replace"))
        dialog.set_response_appearance("replace", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, response: response == "replace" and self._write_preset(name))
        dialog.present(self.window)

    def _write_preset(self, name):
        try:
            store.save_user_preset(name, self.state.config)
            self.window.toast(_("Preset saved."))
        except OSError as error:
            self.window._error(_("Could not save the preset"), str(error))
        self._refresh_general()

    def _load_preset(self, path):
        try:
            _name, config, problems = store.load_preset_file(path)
        except store.StoreError as error:
            self.window._error(_("Could not load the preset"), str(error))
            return
        self.state.replace(config)
        self._after_replace(problems)

    def _delete_preset(self, path):
        try:
            with open(path, "rb") as handle:
                content = handle.read()
            store.delete_user_preset(path)
        except (store.StoreError, OSError) as error:
            self.window._error(_("Could not delete the preset"), str(error))
        else:
            self.window.toast(_("Preset deleted."), (_("Undo"), lambda: self._restore_preset(path, content)))
        self._refresh_general()

    def _restore_preset(self, path, content):
        try:
            settings.atomic_write(path, content, 0o600)
        except OSError as error:
            self.window._error(_("Could not save the preset"), str(error))
        self._refresh_general()

    def _after_replace(self, problems):
        if problems:
            self.window.toast(ngettext("Loaded; {n} invalid value was replaced by its default.",
                                       "Loaded; {n} invalid values were replaced by defaults.", len(problems)).format(
                n=len(problems)))
        else:
            self.window.toast(_("Layout loaded."))

    def _export(self, package):
        dialog = Gtk.FileDialog(title=_("Export Kojiro layout"),
                                initial_name="kojiro-layout.kojiro.zip" if package else "kojiro-layout.json")
        dialog.save(self.window, None, lambda d, r: self._export_to(d, r, package))

    def _export_to(self, dialog, result, package):
        path = chosen_path(self.window, dialog.save_finish, result)
        if path is None:
            return
        name = self.state.config.get("preset") or "Kojiro"
        if not package:
            try:
                store.export_json(self.state.config, path, name)
            except OSError as error:
                self.window._error(_("Could not export"), str(error))
            else:
                self.window.toast(_("Layout exported."))
            return
        wallpaper_id = model.uses_user_wallpaper(self.state.config)

        def write(include):
            def worker():
                try:
                    theme = KojiroTheme(REGISTRY["kojiro"])

                    class Ctx:
                        demo = True
                        target_fps = 8.0
                    import io
                    thumb = theme.render(400, 240, {"kojiro": self.state.config}, Ctx())
                    buffer = io.BytesIO()
                    thumb.save(buffer, format="PNG")
                    store.export_package(self.state.config, path, name, buffer.getvalue(), include)
                    GLib.idle_add(self.window.toast, _("Package exported."))
                except (OSError, store.StoreError) as error:
                    GLib.idle_add(self.window._error, _("Could not export"), str(error))
            threading.Thread(target=worker, daemon=True).start()
        if not wallpaper_id:
            write(False)
            return
        ask = Adw.AlertDialog(heading=_("Include your wallpaper?"),
                              body=_("The layout uses an image you imported. Include it only if you have the right "
                                     "to share it; otherwise the package uses a built-in wallpaper."))
        ask.add_response("no", _("Do not include"))
        ask.add_response("yes", _("Include the image"))
        ask.connect("response", lambda _d, r: write(r == "yes"))
        ask.present(self.window)

    def _import(self):
        dialog = Gtk.FileDialog(title=_("Import Kojiro layout"))
        layouts = Gtk.FileFilter(name=_("Kojiro layouts"))
        layouts.add_pattern("*.json")
        layouts.add_pattern("*.zip")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(layouts)
        dialog.set_filters(filters)
        dialog.open(self.window, None, self._import_chosen_layout)

    def _import_chosen_layout(self, dialog, result):
        path = chosen_path(self.window, dialog.open_finish, result)
        if path is None:
            return

        def worker():
            try:
                if path.endswith(".zip"):
                    package = store.read_package(path)
                    config, problems = package["config"], package["problems"]
                    if package["wallpaper"]:
                        image_id, error = import_image(self.run_helper, lambda: package["wallpaper"])
                        if error:
                            raise store.StoreError(error)
                        config["wallpaper"]["source"] = f"user:{image_id}"
                else:
                    _name, config, problems = store.load_preset_file(path)
                GLib.idle_add(self._imported_layout, config, problems, None)
            except (store.StoreError, OSError) as error:
                GLib.idle_add(self._imported_layout, None, [], str(error))
        threading.Thread(target=worker, daemon=True).start()

    def _imported_layout(self, config, problems, error):
        if error:
            self.window._error(_("Could not import"), error)
            return False
        wallpaper.clear_cache()
        self.state.replace(config)
        self._refresh_background()          # the package may have brought an image
        self._after_replace(problems)
        return False

    # -- advanced tab
    def _refresh_advanced(self):
        if self.inspector.get_visible_child_name() != "advanced":
            return
        self._start("advanced")
        stats = telemetry.snapshot()
        sensors = self._group(_("Sensors on this computer"),
                              _("What the widgets can show. Optional sensors are read only while a visible widget "
                                "uses them."))
        cpu_temp = stats.get("cpu_temp_value")
        crit = stats.get("cpu_temp_crit")
        sensors.add(ui.plain_row(_("CPU"), f"{stats.get('cpu_model') or '?'} · "
                                 f"{kdata.temperature_text(cpu_temp)}"
                                 + (f" · {_('limit')} {crit:.0f}°C" if crit
                                    else f" · {_('no hardware limit reported')}")))
        for index, gpu in enumerate(stats.get("gpus") or []):
            if not gpu.get("path"):
                continue
            parts = [telemetry.gpu_percent_text(gpu), kdata.temperature_text(gpu.get("temp_value"))]
            if gpu.get("mem_total_mb"):
                parts.append(f"VRAM {kdata.size_text(gpu['mem_total_mb'])}")
            parts.append(_("video encode/decode: {v}").format(v=gpu.get("video_engine") or _("not reported")))
            sensors.add(ui.plain_row(f"GPU {index}: {gpu.get('name')}", " · ".join(parts)))
        fans = telemetry.find_fans()
        sensors.add(ui.plain_row(_("Fans"), ", ".join(f["id"] for f in fans) or _("none reported")))
        disks = stats.get("disks") or {}
        for mount, entry in disks.items():
            if entry.get("available"):
                sensors.add(ui.plain_row(_("Disk {m}").format(m=mount), (
                    f"{entry.get('device') or '?'} · {entry['percent']:.0f}% · "
                    + (kdata.temperature_text(entry.get("temp")) if entry.get("temp") is not None
                       else _("no temperature sensor")))))
        perf = self._group(_("Rendering"))
        perf.add(Adw.ActionRow(title=_("Last preview frame"), subtitle=f"{self.worker.render_ms:.1f} ms"))
        perf.add(Adw.ActionRow(title=_("Cached widget layers"), subtitle=str(len(self.worker.theme.layers))))
        needs = kdata.needs(self.state.widgets())
        wanted = [name for name, on in (("fans", needs["fans"]), ("processes", needs["processes"]),
                                        ("sensors", needs["sensors"]), ("addresses", needs["addrs"])) if on]
        wanted += [f"disk {m}" for m in sorted(needs["disks"])]
        perf.add(Adw.ActionRow(title=_("Optional collectors used"), subtitle=", ".join(wanted) or _("none")))
        size_kb = len(json.dumps(self.state.config)) / 1024
        perf.add(Adw.ActionRow(title=_("Settings size"), subtitle=f"{size_kb:.1f} KB"))
        refresh = Gtk.Button(label=_("Refresh"), halign=Gtk.Align.END, margin_top=6)
        refresh.connect("clicked", lambda *_: self._refresh_advanced())
        perf.add(refresh)

    def close(self):
        self.worker.stop()
