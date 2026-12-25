"""Android phones and tablets in "My Displays".

* group below the gallery: switches for network and USB connections, pairing
  requests waiting for an answer (code shown on both screens), paired devices
  (remove) and "Add Android…";
* "Add Android" dialog: a QR code the phone's camera opens in the app (the
  computer's certificate fingerprint and a single-use secret valid for a few
  minutes; no permanent credential), plus the manual way;
* rows on an Android display's own page (picture quality, drawing size,
  rotation, screen options, touch, media controls, remove pairing).

The pairing secret is generated here and reaches the service only through
the root-owned command spool (bsm-helper display-command); it is never
written to the world-readable status file.
"""

import secrets
import time
import urllib.parse
import weakref

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk, Pango  # noqa: E402

from bsmd.displays.android import aoa, protocol as bsdp  # noqa: E402
from bsmd.displays.base import DisplayError  # noqa: E402
from bsmd.i18n import N_, _, ngettext  # noqa: E402
from gui import components as ui  # noqa: E402

PAIR_SECONDS = 300
# Always the newest app: android.yml publishes this fixed name on every v* release.
APP_URL = "https://github.com/ruscher/big-screen-monitor-display/releases/latest/download/big-screen-monitor-display.apk"
TRANSPORTS = {"wifi": N_("Wi-Fi"), "ethernet": N_("Ethernet"), "usb-accessory": N_("USB cable"),
              "usb-tether": N_("USB (tethering)"), "usb-adb": N_("USB (debugging)"), "vpn": N_("VPN"),
              "network": N_("Network"),
              "other": N_("Network")}
QUALITY = (("auto", N_("Automatic (lossless over USB)")), ("lossless", N_("Lossless (sharpest)")),
           ("balanced", N_("Balanced")), ("economy", N_("Economy (least traffic)")))
RESOLUTION = (("auto", N_("Automatic (by performance)")), ("native", N_("Native resolution")),
              ("1920", N_("Up to 1920 px")), ("1280", N_("Up to 1280 px")), ("960", N_("Up to 960 px")),
              ("640", N_("Up to 640 px")))


def pairing_url(android_status, ticket, secret):
    """The text of the QR code. Names and addresses are public; the secret is single use."""
    # Six: the home network first, then the VPN (Tailscale) address for use away from home.
    addresses = [entry["address"] for entry in (android_status.get("addresses") or [])][:6]
    query = {"v": "1", "id": android_status.get("server_id") or "", "n": (android_status.get("name") or "")[:40],
             "fp": android_status.get("fingerprint") or "", "p": str(android_status.get("port") or 7717),
             "a": ",".join(addresses), "t": ticket, "s": secret}
    return "bsmd://pair?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)


def qr_texture(text, scale=8):
    """A QR code as a texture; None without python-qrcode (the manual way still works)."""
    try:
        import qrcode
    except ImportError:
        return None
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=scale, border=3)
    code.add_data(text)
    code.make(fit=True)
    image = code.make_image(fill_color="black", back_color="white")
    image = image.get_image() if hasattr(image, "get_image") else image
    return ui.texture_from_image(image.convert("RGB"))


def transport_label(transport):
    return _(TRANSPORTS.get(transport, transport or "—"))


def ago(timestamp):
    if not timestamp:
        return "—"
    seconds = max(0, time.time() - timestamp)
    if seconds < 90:
        return _("just now")
    if seconds < 5400:
        return _("{minutes} min ago").format(minutes=int(seconds // 60))
    if seconds < 129600:
        return _("{hours} h ago").format(hours=int(seconds // 3600))
    days = int(seconds // 86400)
    return ngettext("{days} day ago", "{days} days ago", days).format(days=days)


def request_text(request):
    return "\n".join((
        _("Code {code} · {model} · {transport} {address}").format(
            code=f"{request['code'][:3]} {request['code'][3:]}", model=request.get("model") or "",
            transport=transport_label(request.get("transport")), address=request.get("address") or ""),
        # The code leaves this window as soon as it is allowed.
        _("If the phone shows the same code, confirm it there first, then allow it here.")))


class RequestRows:
    """The phones that ask to connect, in ``group``: a row each, with Refuse and Allow."""

    def __init__(self, page, group):
        self.page = page
        self.group = group
        self.rows = {}

    def update(self, requests):
        """Rows stay while their request waits, so that the focus on a button does too."""
        waiting = {request["request"]: request for request in requests}
        for request_id in [key for key in self.rows if key not in waiting]:
            self.group.remove(self.rows.pop(request_id))
        added = [request for key, request in waiting.items() if key not in self.rows]
        for request in added:
            row = self._row(request)
            self.rows[request["request"]] = row
            self.group.add(row)
        return added

    def focus(self):
        for row in self.rows.values():
            row.refuse.grab_focus()         # never on Allow: Enter must not accept a phone unread
            return

    def _row(self, request):
        row = Adw.ActionRow(use_markup=False, title=_("{name} wants to connect").format(name=request["name"]),
                            subtitle=request_text(request))
        row.add_prefix(Gtk.Image.new_from_icon_name("phone-symbolic"))
        row.add_css_class("android-request")
        row.refuse = Gtk.Button(label=_("Refuse"), valign=Gtk.Align.CENTER)
        row.allow = Gtk.Button(label=_("Allow"), valign=Gtk.Align.CENTER)
        row.allow.add_css_class("suggested-action")
        row.allow.set_tooltip_text(_("Only if the phone shows the same code"))
        this = weakref.proxy(self)      # the rows are kept here: they must not keep this in turn
        for button, approved in ((row.refuse, False), (row.allow, True)):
            button.connect("clicked", lambda b, a=approved: this._decide(b, request["request"], a))
            row.add_suffix(button)
        return row

    def _decide(self, button, request_id, approved):
        row = self.rows[request_id]
        other = row.refuse if approved else row.allow
        other.set_sensitive(False)

        def answered(ok, message):
            other.set_sensitive(not ok)
            button.set_sensitive(not ok)
            if not ok:
                self.page.window._error(_("The answer did not reach the phone"), message)
        self.page.command({"action": "android_approve" if approved else "android_deny", "display": "*",
                           "request": request_id}, button, answered)


class AndroidGroup:
    """The "Android phones and tablets" group of My Displays."""

    def __init__(self, page):
        self.page = page
        self.window = page.window
        self.dialog = None
        self.group = Adw.PreferencesGroup(
            title=_("Android phones and tablets"),
            description=_("Install the Big Screen Monitor Display app on the phone and add it here: it becomes one "
                          "more display, with its own theme and settings, and its touchscreen controls the theme."))
        add = Adw.ButtonRow(title=_("Add Android…"), start_icon_name="list-add-symbolic")
        add.add_css_class("suggested-action")
        add.connect("activated", lambda *_: self.open_pairing())
        self.group.add(add)
        window = self.window
        self.network = window._switch("android_network", _("Connect over the network (Wi-Fi or Ethernet)"),
                                      _("The computer accepts paired phones on the local network (encrypted, "
                                        "port 7717). Off: nothing listens on the network."))
        self.usb = window._switch("android_usb", _("Connect over a USB cable"),
                                  _("Phones already paired open the app when plugged in (USB accessory, no "
                                    "debugging needed). USB tethering and USB debugging also work."))
        self.group.add(self.network)
        self.group.add(self.usb)
        self.state_row = ui.info_row(_("Status"))
        self.group.add(self.state_row)
        self.requests = RequestRows(page, self.group)
        self.paired_rows = {}
        self._paired = None
        self._usb_signature = None
        self.usb_rows = []

    # ------------------------------------------------------------ refresh
    def update(self, phones):
        """``phones``: those on a USB cable, from the scan in the worker."""
        status = (self.window.status or {}).get("android")
        self._update_state(status)
        self.requests.update((status or {}).get("requests") or [])
        self._update_paired((status or {}).get("paired") or [],
                            {entry["display_id"]: entry for entry in (status or {}).get("connected") or []})
        self._update_usb(phones, status)
        if self.dialog is not None:
            self.dialog.update(status or {})

    def focus_request(self):
        self.requests.focus()

    def _update_usb(self, phones, status):
        """Offer to use a phone on a USB cable as a display."""
        if not self.window.values.get("android_usb", True):
            phones = []
        known = {entry.get("usb") for entry in (status or {}).get("paired") or [] if entry.get("usb")}
        phones = [(phone, aoa.serial_hash(phone["serial"]) in known) for phone in phones]
        signature = [(phone["path"], phone["serial"], paired) for phone, paired in phones]
        if signature == self._usb_signature:
            return
        self._usb_signature = signature
        for row in self.usb_rows:
            self.group.remove(row)
        self.usb_rows = []
        for phone, paired in phones:
            name = " ".join(part for part in (phone.get("manufacturer"), phone.get("product")) if part) or _("Phone")
            row = Adw.ActionRow(use_markup=False, title=name,
                                subtitle=_("On the USB cable · paired") if paired else _("On the USB cable"))
            row.add_prefix(Gtk.Image.new_from_icon_name("drive-removable-media-symbolic"))
            button = Gtk.Button(label=_("Use as Display"), valign=Gtk.Align.CENTER)
            button.set_tooltip_text(_("Asks the phone to open the Big Screen Monitor Display app (USB accessory, "
                                      "no debugging)"))
            button.connect("clicked", self._use_usb, phone)
            row.add_suffix(button)
            self.group.add(row)
            self.usb_rows.append(row)

    def _use_usb(self, button, phone):
        def work():
            try:
                aoa.switch_to_accessory(phone)
                return _("Confirm on the phone"), \
                    _("Open Big Screen Monitor Display there (tick \"Always\" to make it a permanent display). "
                      "The first time, allow the code shown here.")
            except DisplayError as error:
                reason = _("{error}. On the phone, choose \"File transfer\" for USB and make sure the app is "
                           "installed.").format(error=error)
            except Exception as error:  # noqa: BLE001 - permission (no uaccess) and the like
                reason = _("No access to the phone ({error}). Choose \"File transfer\" for USB on the phone "
                           "and try again.").format(error=error)
            return _("The phone did not switch"), reason
        # A dialog: the row goes away as the phone changes its USB mode.
        self.window.run_busy(work, self.window._error, button)

    def _update_state(self, status):
        if self.window.status is None:
            text = _("The service is not running.")
        elif status is None:
            text = _("This version of the service has no Android support yet; restart it.")
        elif status.get("error"):
            text = status["error"]
        elif status.get("network"):
            addresses = ", ".join(f"{a['address']} ({a['iface']})" if a.get("kind") == "vpn" else a["address"]
                                  for a in status.get("addresses") or []) or "—"
            text = _("Waiting for phones at {addresses} (port {port})").format(
                addresses=addresses, port=status.get("port"))
        elif status.get("listening"):
            text = _("Network off: only phones on a USB cable can connect.")
        else:
            text = _("Off: no phone can connect.")
        self.state_row.set_subtitle(text)

    def _update_paired(self, paired, connected):
        rows = [(device["display_id"], device.get("name"), device["display_id"] in connected) for device in paired]
        if rows != self._paired:
            self._paired = rows
            for row in self.paired_rows.values():
                self.group.remove(row)
            self.paired_rows = {device["display_id"]: self._paired_row(device, device["display_id"] in connected)
                                for device in paired}
        for device in paired:
            live = connected.get(device["display_id"])
            self.paired_rows[device["display_id"]].set_subtitle(" · ".join(part for part in (
                " ".join(p for p in (device.get("manufacturer"), device.get("model")) if p),
                transport_label(live["transport"]) if live else _("not connected"),
                _("last seen {when}").format(when=ago(device.get("last_seen")))) if part))

    def _paired_row(self, device, live):
        row = Adw.ActionRow(use_markup=False, title=device.get("name") or _("Android"))
        row.add_prefix(Gtk.Image.new_from_icon_name("phone-symbolic"))
        if live:
            row.add_prefix(ui.pill(_("Connected"), "success"))
        remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text=_("Remove pairing"))
        remove.add_css_class("flat")
        ui.set_label(remove, _("Remove pairing"))
        remove.connect("clicked", lambda _b: self.confirm_revoke(device["display_id"], device.get("name")))
        row.add_suffix(remove)
        self.group.add(row)
        return row

    # ------------------------------------------------------------ actions
    def confirm_revoke(self, display_id, name):
        dialog = Adw.AlertDialog(
            heading=_("Remove {name}?").format(name=name or _("this phone")),
            body=_("The phone disconnects now and has to be added again to show the themes. Its settings on this "
                   "computer are kept."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.connect("response", lambda _d, answer: answer == "remove" and self.page.command(
            {"action": "android_revoke", "display": display_id}))
        dialog.present(self.window)

    def open_pairing(self):
        if self.window.status is None:
            self.window._error(_("The service is not running"),
                               _("Start the monitoring service, then add the phone."))
            return
        if self.dialog is None:
            self.dialog = PairDialog(self)
            self.dialog.present()


class PairDialog:
    """Adds a phone: the QR code of a single-use ticket, or a code to compare without it.

    A ticket is asked from the service (which may need a password) only when the person
    opens the dialog or presses its button, never by a timer."""

    def __init__(self, group):
        self.group = group
        self.window = group.window
        self.ticket = None              # (id, secret) the service accepted
        self.expires = 0.0
        self.asking = False
        self.error = None
        self.added = None               # name of the phone that was just paired
        self.paired = None              # display ids already seen as paired
        self.status = {}
        self._qr_text = None
        self._timer = None
        this = weakref.proxy(self)      # the widgets are kept here: they must not keep this in turn
        self.dialog = Adw.Dialog(title=_("Add Android"), content_width=560)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        # Outside the scrolled part: a request is seen wherever the person is reading.
        self.requests_group = Adw.PreferencesGroup(margin_start=24, margin_end=24, margin_bottom=12, visible=False)
        self.requests = RequestRows(group.page, self.requests_group)
        toolbar.add_top_bar(self.requests_group)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=12, margin_bottom=24,
                      margin_start=24, margin_end=24)
        self.steps = ui.caption("", dim=False)
        self.steps.set_markup(
            _("1. Install the Big Screen Monitor Display app on the phone ({url}).\n"
              "2. Connect the phone to the same network as this computer.\n"
              "3. Point the phone's camera at this code and open the link, or open the app and tap "
              "\"Scan the code\".").format(url=f'<a href="{APP_URL}">{APP_URL}</a>'))
        # the long download URL must wrap inside the dialog
        self.steps.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.append(self.steps)
        self.stack = Gtk.Stack(vhomogeneous=False)
        self.stack.add_named(Adw.StatusPage(title=_("Waiting for authorization…"),
                                            child=Adw.Spinner(height_request=32)), "asking")
        code = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, height_request=280,
                                   halign=Gtk.Align.CENTER, width_request=280)
        self.picture.update_property([Gtk.AccessibleProperty.LABEL], [_("Pairing QR code")])
        code.append(self.picture)
        self.countdown = ui.caption("", xalign=0.5)
        code.append(self.countdown)
        self.stack.add_named(code, "code")
        self.message = Adw.StatusPage()
        self.message.add_css_class("compact")
        self.button = Gtk.Button(halign=Gtk.Align.CENTER)
        self.button.add_css_class("pill")
        self.button.add_css_class("suggested-action")
        self.button.connect("clicked", lambda _b: this._pressed())
        self.message.set_child(self.button)
        self.stack.add_named(self.message, "message")
        box.append(self.stack)
        self.network_banner = Adw.Banner(title=_("Connections over the network are off."),
                                         button_label=_("Switch on"), revealed=False)
        self.network_banner.connect("button-clicked", lambda _b: this._enable_network())
        box.append(self.network_banner)
        self.manual = Adw.PreferencesGroup(
            title=_("Without the camera"),
            description=_("In the app, choose this computer in the list (or add it by address). This window then "
                          "shows a code: allow it only if the phone shows the same code."))
        self.address_row = ui.info_row(_("Address of this computer"))
        self.manual.add(self.address_row)
        self.fp_row = ui.info_row(_("Certificate fingerprint"))
        self.manual.add(self.fp_row)
        box.append(self.manual)
        toolbar.set_content(Gtk.ScrolledWindow(child=box, propagate_natural_height=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.dialog.set_child(toolbar)
        self.dialog.connect("closed", lambda _d: this._closed())

    def present(self):
        self.update((self.window.status or {}).get("android") or {})
        if self.status.get("network"):
            self._ask()
        self.dialog.present(self.window)

    # ------------------------------------------------------------ the ticket
    def _pressed(self):
        self.added = None
        if self._remaining() > 0:
            self._show()                # another phone can still use the code on screen before
        else:
            self._ask()

    def _ask(self):
        ticket = (secrets.token_hex(8), bsdp.b64e(secrets.token_bytes(18)))
        self.asking, self.error, self.ticket = True, None, None
        self._show()

        def answered(ok, message):
            if self.group.dialog is not self:
                return                  # closed meanwhile: nobody has the secret, and the ticket expires
            self.asking = False
            if ok:
                self.ticket, self.expires = ticket, time.monotonic() + PAIR_SECONDS
            else:
                self.error = message or _("Unknown error")
            self._show()
        self.group.page.command({"action": "android_pair_open", "display": "*", "ticket": ticket[0],
                                 "secret": ticket[1], "seconds": PAIR_SECONDS}, done=answered)

    def _remaining(self):
        return max(0, int(self.expires - time.monotonic())) if self.ticket else 0

    # ------------------------------------------------------------ what is shown
    def update(self, status):
        self.status = status
        for request in self.requests.update(status.get("requests") or []):
            self.dialog.announce(_("{name} wants to connect").format(name=request["name"]) + ". " +
                                 request_text(request), Gtk.AccessibleAnnouncementPriority.HIGH)
        self.requests_group.set_visible(bool(self.requests.rows))
        paired = {device["display_id"]: device for device in status.get("paired") or []}
        new = [device for key, device in paired.items() if self.paired is not None and key not in self.paired]
        self.paired = set(paired)
        if new:
            self.added = new[0].get("name") or _("Phone")
            if not status.get("pairing_open"):
                self.ticket = None      # that phone used it
        addresses = [entry["address"] for entry in status.get("addresses") or []]
        port = status.get("port") or 7717
        self.address_row.set_subtitle(", ".join(f"{a}:{port}" for a in addresses) or
                                      _("Not on a network (switch the network connection on)"))
        fingerprint = status.get("fingerprint") or ""
        self.fp_row.set_subtitle(" ".join(fingerprint[i:i + 4] for i in range(0, min(len(fingerprint), 24), 4))
                                 or "—")
        self._show()

    def _show(self):
        network = bool(self.status.get("network"))
        self.network_banner.set_revealed(not network and not self.added)
        self.steps.set_visible(not self.added)
        self.manual.set_visible(not self.added)
        self.stack.set_visible(network or self.added is not None)
        if self.added:
            self._say("object-select-symbolic", _("{name} added").format(name=self.added),
                      _("It now appears in My Displays."), _("Add Another"))
        elif self.asking:
            self.stack.set_visible_child_name("asking")
        elif self.error:
            self._say("dialog-error-symbolic", _("The pairing code could not be created"), self.error,
                      _("Try Again"))
        elif self._remaining():
            self._draw_code()
        elif self.ticket:
            self._say("dialog-information-symbolic", _("This code expired"), "", _("Show a New Code"))
        else:
            self._say("phone-symbolic", _("Pair with a QR code"), "", _("Show the Code"))

    def _say(self, icon, title, description, action):
        self.message.set_icon_name(icon)
        self.message.set_title(GLib.markup_escape_text(title))
        self.message.set_description(GLib.markup_escape_text(description))
        self.button.set_label(action)
        self.stack.set_visible_child_name("message")

    def _draw_code(self):
        self.stack.set_visible_child_name("code")
        text = pairing_url(self.status, *self.ticket)
        if text != self._qr_text:
            self._qr_text = text
            texture = qr_texture(text)
            self.picture.set_paintable(texture)
            self.picture.set_visible(texture is not None)
        if not self.picture.get_visible():
            self.countdown.set_label(_("Install python-qrcode to see the QR code; the manual way below works "
                                       "without it."))
            return
        self._count_down()
        if self._timer is None:
            self._timer = GLib.timeout_add_seconds(1, self._tick)

    def _count_down(self):
        remaining = self._remaining()
        self.countdown.set_label(_("This code expires in {minutes}:{seconds:02d}").format(
            minutes=remaining // 60, seconds=remaining % 60))

    def _tick(self):
        if self._remaining() and self.stack.get_visible_child_name() == "code":
            self._count_down()
            return GLib.SOURCE_CONTINUE
        self._timer = None
        self._show()
        return GLib.SOURCE_REMOVE

    # ------------------------------------------------------------ end
    def _enable_network(self):
        self.window._set("android_network", True)
        self.dialog.close()
        self.window.toast(_("Press Apply to let phones connect over the network, then add the phone again."))

    def _closed(self):
        if self._timer is not None:
            GLib.source_remove(self._timer)
        if self._remaining():
            # If this one is refused the ticket still ends by itself, in minutes.
            self.group.page.command({"action": "android_pair_close", "display": "*"}, done=lambda *_: None)
        self.group.dialog = None


def detail_rows(page, group, display_id, own):
    """Rows of an Android display's own page."""
    group.add(page._combo(_("Picture quality"), [(k, _(v)) for k, v in QUALITY], own.get("android_quality", "auto"),
                          lambda value: page.edit(display_id, "android_quality", None if value == "auto" else value),
                          _("Charts and text are always sent without loss; this affects photos and wallpapers.")))
    group.add(page._combo(_("Drawing size"), [(k, _(v)) for k, v in RESOLUTION],
                          own.get("android_resolution", "auto"),
                          lambda value: page.edit(display_id, "android_resolution",
                                                  None if value == "auto" else value),
                          _("Themes are drawn at this size and scaled to the screen: smaller is lighter for the "
                            "computer and the network.")))
    for key, title, subtitle, default in (
            ("android_auto_rotate", _("Rotate with the phone"),
             _("Follow the phone's sensor instead of the orientation chosen above."), False),
            ("android_keep_screen_on", _("Keep the screen on"),
             _("While the theme is shown (permanent display)."), True),
            ("android_burn_in", _("Burn-in protection"),
             _("Moves the picture by a few pixels from time to time (OLED screens)."), True),
            ("touch_enabled", _("Touchscreen"),
             _("Swipe to change theme, hold for the menu; nothing reaches the computer's mouse or keyboard."), True),
            ("touch_media", _("Media controls on the touchscreen"),
             _("Big Media Player: play, pause, next and volume on the phone (only what the player offers)."), True)):
        row = Adw.SwitchRow(title=title, subtitle=subtitle, active=own.get(key, default))
        row.connect("notify::active", lambda r, _p, k=key, d=default: page.edit(
            display_id, k, None if r.get_active() == d else r.get_active()))
        group.add(row)
    remove = Adw.ActionRow(title=_("Remove pairing"), subtitle=_("The phone has to be added again"),
                           activatable=True)
    remove.add_prefix(Gtk.Image.new_from_icon_name("user-trash-symbolic"))
    remove.connect("activated", lambda *_: page.android.confirm_revoke(display_id, own.get("name")))
    group.add(remove)


def describe(status):
    """(connection, protocol, details) lines for an Android display's page."""
    device = status.get("device") or {}
    details = device.get("details") or {}
    connection = " · ".join(part for part in (transport_label(details.get("transport")), details.get("address"))
                            if part) or "—"
    protocol = _("BSDP {version} · {security}").format(
        version=bsdp.VERSION, security=_("TLS, paired device") if details.get("tls") else _("USB cable, paired device"))
    lines = []
    if details.get("android"):
        lines.append(_("Android {version} · app {app}").format(version=details["android"], app=details.get("app")))
    if details.get("screen"):
        lines.append(_("Screen {screen} · {dpi} dpi").format(screen=details["screen"], dpi=details.get("density_dpi")))
    return connection, protocol, lines
