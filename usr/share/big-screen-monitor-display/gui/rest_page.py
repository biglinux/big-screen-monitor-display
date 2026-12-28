"""Screen Rest section: when the displays rest, how they dim and what the clock looks like.

The same rows (:class:`RestRows`) edit the default of all displays here and the values of
one display on its own page. "Test" runs the rest on one display through the service; the
preview belongs to this window alone.
"""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GObject, Gtk  # noqa: E402

from bsmd import diagnostics, rest, settings  # noqa: E402
from bsmd.i18n import N_, _  # noqa: E402

from . import components as ui  # noqa: E402

KEYS = ("rest_enabled", "rest_after", "rest_dim", "rest_brightness", "rest_ramp", "rest_keep_playing")
SHORTCUTS = (1, 3, 5, 10, 15, 30, 60)
OTHER = 0                         # entry of the delay list that opens the field for any number of minutes
DIMMING = (("keep", N_("Keep the brightness")), ("instant", N_("Reduce at once")),
           ("gradual", N_("Reduce gradually")))
PLAYING = N_("Music or video in a player of this session. A paused one does not count.")


def summary(values):
    """What the display does, in one sentence."""
    if not values["rest_enabled"]:
        return _("Off: the theme stays on the display when nobody uses the computer.")
    delay = _("{count} min").format(count=values["rest_after"])
    if values["rest_dim"] == "keep":
        return _("After {delay}, show SegmentCrew with the same brightness").format(delay=delay)
    if values["rest_dim"] == "instant":
        return _("After {delay}, show SegmentCrew and reduce the brightness to {level}% at once").format(
            delay=delay, level=values["rest_brightness"])
    return _("After {delay}, show SegmentCrew and reduce the brightness to {level}% over {ramp}").format(
        delay=delay, level=values["rest_brightness"], ramp=_("{count} s").format(count=values["rest_ramp"]))


def how_it_dims(state):
    """What the rest can do on a display, from the ``rest`` of its status."""
    if state["dimming"] == "backlight" and state["clock"]:
        return _("Dims the light of the display")
    if state["dimming"] == "backlight":
        return _("Keeps its picture, since another one would restart the display, and dims its light")
    if state["dimming"] == "picture":
        return _("Darkens the picture (simulated): the light of this display has no levels, so this saves no power")
    return _("Shows only numbers: it keeps them while the others rest")


def what_it_does(state):
    """What a display is doing now, or None while it only shows its theme."""
    if state["phase"] not in (rest.ENTERING, rest.RESTING):
        return None
    text = _("Testing") if state["trial"] else _("Dimming") if state["phase"] == rest.ENTERING else _("Resting")
    return f"{text} · {state['brightness']}%"


class RestRows:
    """The controls of ``KEYS``. ``change(key, value)`` is told what the person chose."""

    def __init__(self, change):
        self._change, self._showing = change, False
        self.enabled = Adw.SwitchRow(title=_("Rest when nobody uses the computer"))
        self.enabled.connect("notify::active", lambda r, _p: self._changed("rest_enabled", r.get_active()))
        self._delays = [*SHORTCUTS, OTHER]
        self.after = Adw.ComboRow(title=_("Start after"), subtitle=_("Time without keyboard, mouse or touch"),
                                  model=Gtk.StringList.new([_("{count} min").format(count=n) for n in SHORTCUTS]
                                                           + [_("Other…")]))
        self.after.connect("notify::selected", self._delay_chosen)
        self.minutes, self._minutes = self._number(_("Minutes without use"), "rest_after", 10)
        self.minutes.set_visible(False)
        self.dim = Adw.ComboRow(title=_("Brightness"), model=Gtk.StringList.new([_(text) for _k, text in DIMMING]))
        self.dim.connect("notify::selected",
                         lambda r, _p: self._changed("rest_dim", DIMMING[r.get_selected()][0]))
        self.level = Adw.ActionRow(title=_("Final brightness"),
                                   subtitle=_("Share of the light of the display. A darker display stays as it is."))
        self._level = ui.slider(*settings.SCHEMA["rest_brightness"][1])
        self._level.set_size_request(200, -1)
        self._level.set_valign(Gtk.Align.CENTER)
        self._level.set_draw_value(True)
        self._level.set_value_pos(Gtk.PositionType.RIGHT)
        self._level.set_format_value_func(lambda _scale, value: f"{value:.0f}%")
        ui.set_label(self._level, _("Final brightness"))
        self._level.connect("value-changed", lambda s: self._changed("rest_brightness", int(s.get_value())))
        self.level.add_suffix(self._level)
        self.level.set_activatable_widget(self._level)
        self.ramp, self._ramp = self._number(_("Seconds to get there"), "rest_ramp", 10)
        self.playing = Adw.SwitchRow(title=_("Keep the theme while something is playing"), subtitle=_(PLAYING))
        self.playing.connect("notify::active", lambda r, _p: self._changed("rest_keep_playing", r.get_active()))
        self.when = (self.enabled, self.after, self.minutes, self.playing)
        self.how = (self.dim, self.level, self.ramp)

    def _number(self, title, key, page):
        low, high = settings.SCHEMA[key][1]
        row = Adw.ActionRow(title=title, subtitle=_("{low} to {high}").format(low=low, high=high))
        # Adw.SpinRow is missing from the accessibility tree.
        spin = Gtk.SpinButton.new_with_range(low, high, 1)
        spin.set_increments(1, page)
        spin.set_valign(Gtk.Align.CENTER)
        ui.set_label(spin, title)
        spin.connect("value-changed", lambda s: self._changed(key, s.get_value_as_int()))
        row.add_suffix(spin)
        row.set_activatable_widget(spin)
        return row, spin

    def _changed(self, key, value):
        if not self._showing:
            self._change(key, value)

    def _delay_chosen(self, row, _pspec):
        minutes = self._delays[row.get_selected()]
        self.minutes.set_visible(minutes == OTHER)
        if minutes != OTHER:
            self._changed("rest_after", minutes)

    def show(self, values, used=None):
        """Show ``values``. ``used``: the values of every display that follows them, when a
        control may matter to one of them even if it does not to ``values``."""
        self._showing = True
        try:
            self.enabled.set_active(values["rest_enabled"])
            minutes = values["rest_after"]
            if minutes not in SHORTCUTS:
                self.after.set_selected(self._delays.index(OTHER))
            elif not self.minutes.get_visible():
                self.after.set_selected(self._delays.index(minutes))
            self._minutes.set_value(minutes)
            self.dim.set_selected([key for key, _text in DIMMING].index(values["rest_dim"]))
            self._level.set_value(values["rest_brightness"])
            self._ramp.set_value(values["rest_ramp"])
            self.playing.set_active(values["rest_keep_playing"])
        finally:
            self._showing = False
        resting = [v for v in used or (values,) if v["rest_enabled"]]
        for row in (self.after, self.minutes, self.playing, self.dim):
            row.set_sensitive(bool(resting))
        self.level.set_sensitive(any(v["rest_dim"] != "keep" for v in resting))
        self.ramp.set_sensitive(any(v["rest_dim"] == "gradual" for v in resting))


def clock_group(window, title):
    """Options of the SegmentCrew clock, as a theme and during the rest."""
    group = Adw.PreferencesGroup(title=title)
    group.add(window._combo("sc_hours", _("Time format"), [("24", _("24 hours")),
                                                             ("12", _("12 hours (AM/PM)"))]))
    footer = window._switch("sc_footer", _("Information strip"),
                            _("CPU, memory, temperature and network, as in Big Media Player."))
    group.add(footer)
    more = Adw.ExpanderRow(title=_("More options"))
    clock = window._switch("sc_footer_clock", _("Clock in the information strip"),
                           _("Repeats the time in small digits, where the strip has room."))
    footer.bind_property("active", clock, "sensitive", GObject.BindingFlags.SYNC_CREATE)
    more.add_row(clock)
    more.add_row(window._combo("sc_colon", _("Separator"), [("blink", _("Blinks every second")),
                                                            ("fixed", _("Always on"))]))
    more.add_row(window._switch("sc_reduced_motion", _("Reduce motion"),
                                _("The digits change without the crew. Uses less processing.")))
    more.add_row(window._switch("sc_burn_in", _("Burn-in protection"),
                                _("Moves the picture a pixel or two every few minutes.")))
    group.add(more)
    return group


class RestPage:
    def __init__(self, window):
        self.window = window
        self.rows = RestRows(window._set)
        self.when = Adw.PreferencesGroup(title=_("When to rest"))
        for row in self.rows.when:
            self.when.add(row)
        how = Adw.PreferencesGroup(title=_("Brightness"),
                                   description=_("It returns at once when the computer or the display is used. The "
                                                 "brightness of your monitor and its power settings stay as they "
                                                 "are."))
        for row in self.rows.how:
            how.add(row)

        self.preview = window.live_preview(rest.THEME, _("Preview of the screen rest"), height=300)
        replay = Gtk.Button(label=_("Watch a Minute Change"), halign=Gtk.Align.CENTER,
                            tooltip_text=_("Plays the change from 20:59 to 21:00 in this preview"))
        replay.connect("clicked", lambda _b: window.renderer_of(self.preview).tell(lambda theme: theme.replay()))
        shown = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.START)
        shown.append(self.preview)
        shown.append(replay)

        self.displays = Adw.PreferencesGroup(
            title=_("Displays"),
            description=_("A test lasts just over a minute and uses the settings already applied. Touch the display or "
                          "press Stop to end it before."))
        self.display_rows = {}
        self.detection = ui.info_row(_("Detection of use"), lines=4)
        detection = Adw.PreferencesGroup()
        detection.add(self.detection)
        content = ui.page_layout(ui.adaptive_split(shown, self.when), ui.adaptive_split(
            how, clock_group(window, _("Clock"))), self.displays, detection, maximum=1200)
        self.page = ui.navigation_page(_("Screen Rest"), content, tag="rest")
        self.values_changed()
        self.status_changed()

    def values_changed(self):
        values = self.window.values
        own = [settings.merged(values, display_id) for display_id in values.get("displays") or {}]
        self.rows.show(values, [values, *own])
        self.when.set_description(summary(values))

    # ------------------------------------------------------------ displays
    def status_changed(self):
        status = self.window.status
        self.detection.set_subtitle(diagnostics.describe_presence(status))
        silent = status is not None and self.window.saved["rest_keep_playing"] and \
            not (status.get("media") or {}).get("connected")
        self.rows.playing.set_subtitle(_("Nothing tells what is playing in this session now: the displays rest after "
                                         "the time above.") if silent else _(PLAYING))
        shown = {display["id"]: display for display in (status or {}).get("displays") or []}
        if shown.keys() != self.display_rows.keys():
            for row in self.display_rows.values():
                self.displays.remove(row)
            self.display_rows = {display_id: self._display_row(display_id) for display_id in shown}
            for row in self.display_rows.values():
                self.displays.add(row)
        self.displays.set_visible(bool(shown))
        for display_id, display in shown.items():
            self._show_display(self.display_rows[display_id], display)

    def _display_row(self, display_id):
        row = ui.plain_row("", "")
        row.button = Gtk.Button(valign=Gtk.Align.CENTER)
        row.trial = False
        row.button.connect("clicked", lambda button: self.window.displays_page.command(
            {"action": "rest_test_stop" if row.trial else "rest_test", "display": display_id}, button))
        row.add_suffix(row.button)
        return row

    def _show_display(self, row, display):
        state = display.get("rest")
        name = display.get("name") or (display.get("device") or {}).get("model") or display["id"]
        row.set_title(name)
        ui.set_usable(row.button, state is not None)
        row.button.set_visible(state is None or state["dimming"] is not None)
        if state is None:
            row.set_subtitle(_("Not connected"))
        else:
            now = what_it_does(state)
            row.set_subtitle(f"{now}\n{how_it_dims(state)}" if now else how_it_dims(state))
            row.trial = state["trial"]
        if getattr(row.button, "busy", None) is None:
            text = _("Stop") if row.trial else _("Test")
            if row.button.get_label() != text:
                row.button.set_label(text)
                ui.set_label(row.button, _("Stop the test on {name}").format(name=name) if row.trial else
                             _("Test on {name}").format(name=name))


class OwnRest:
    """Group of a display's page: follow the default or rest in its own way."""

    def __init__(self, owner, display_id):
        self.owner, self.display_id = owner, display_id
        self.group = Adw.PreferencesGroup(title=_("Screen Rest"))
        self.expander = Adw.ExpanderRow(title=_("Customise for this display"), show_enable_switch=True)
        self.rows = RestRows(self._change)
        for row in (*self.rows.when, *self.rows.how):
            self.expander.add_row(row)
        own = owner._entry_settings(display_id)
        self.expander.set_enable_expansion(any(key in own for key in KEYS))
        self.expander.set_expanded(False)
        self.expander.connect("notify::enable-expansion", self._customised)
        self.group.add(self.expander)
        self._show()

    def _customised(self, row, _pspec):
        values = settings.merged(self.owner.window.values, self.display_id)
        for key in KEYS:
            self.owner.edit(self.display_id, key, values[key] if row.get_enable_expansion() else None)
        self._show()

    def _change(self, key, value):
        self.owner.edit(self.display_id, key, value)
        self._show()

    def _show(self):
        values = settings.merged(self.owner.window.values, self.display_id)
        self.rows.show(values)
        text = summary(values)
        self.expander.set_subtitle(text if self.expander.get_enable_expansion() else
                                   _("Default: {value}").format(value=text))

    def update(self, status):
        state = status.get("rest")
        self.group.set_description(how_it_dims(state) if state else "")
