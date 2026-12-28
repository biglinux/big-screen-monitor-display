"""Big Media session agent (``main.py --media-agent``).

Runs as the logged-in user (XDG autostart), never as root:

    MediaCore     MPRIS watcher + ActivePlayerManager + system volume + art
                  loader + optional spectrum; builds wire snapshots and runs
                  commands. The configuration window embeds the same class
                  for its live preview and controls.
    Publisher     pushes snapshots/art/spectrum to the display service socket.
    Control API   ``br.com.biglinux.BigScreenMonitor.Media`` on the session bus
                  (single instance, commands from the window, keyboard
                  shortcuts through ``main.py --media ACTION``).

The media part goes dormant when no display shows the media (Big Media Player, or
GKrellM with its Media module): no MPRIS, no socket, no D-Bus name, only a
settings check every few seconds. It wakes up by itself when such a theme is applied.
Apart from it, :mod:`bsmd.presence` tells the displays that rest whether the computer
is being used. The agent exits when the session bus goes away (logout).
"""

import collections
import json
import logging
import math
import os
import time

import gi
from gi.repository import Gio, GLib


from .. import __version__, presence, settings as settings_mod
from . import artwork, ipc, model, mpris, selection, volume


log = logging.getLogger("bsmd.media")


def register_object(conn, path, interface, method_call, *, get_property=None, set_property=None):
    """``register_object_with_closures2`` (GLib >= 2.84; the old call is deprecated
    there), else the classic ``register_object``. Same callback signatures."""
    register = getattr(conn, "register_object_with_closures2", None) or conn.register_object
    return register(path, interface, method_call, get_property, set_property)


def unix_signal_add(signum, callback):
    """``GLibUnix.signal_add`` (GLib >= 2.80), else ``GLib.unix_signal_add``."""
    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        return GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signum, callback)
    except (ImportError, ValueError, AttributeError):
        return GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, callback)


BUS_NAME = "br.com.biglinux.BigScreenMonitor.Media"
OBJECT_PATH = "/br/com/biglinux/BigScreenMonitor/Media"
INTERFACE = "br.com.biglinux.BigScreenMonitor.Media1"
INTROSPECTION = f"""
<node>
  <interface name="{INTERFACE}">
    <method name="Command">
      <arg type="s" name="action" direction="in"/>
      <arg type="s" name="bus" direction="in"/>
      <arg type="d" name="value" direction="in"/>
      <arg type="b" name="ok" direction="out"/>
      <arg type="s" name="message" direction="out"/>
    </method>
    <method name="GetState">
      <arg type="s" name="json" direction="out"/>
    </method>
    <signal name="Changed"/>
  </interface>
</node>
"""
HEARTBEAT = 5
PUBLISH_DEBOUNCE_MS = 80
SETTINGS_EVERY = 3
IDLE_EXIT_AFTER = 60.0
ACTIONS = ("play_pause", "play", "pause", "next", "previous", "stop", "seek_to", "seek_by", "shuffle", "loop",
           "volume_set", "volume_up", "volume_down", "mute", "player_volume", "select", "retry_art")


def theme_in_use(values):
    """A theme that shows the media is chosen for every display or for one of them."""
    return settings_mod.shows_media(values) or any(
        isinstance(entry, dict) and entry.get("enabled", True) and settings_mod.shows_media({**values, **entry})
        for entry in (values.get("displays") or {}).values())


def needed(values):
    """Whether the session has something to tell the service: what is playing, or since when
    the computer is not used."""
    return theme_in_use(values) or presence.shortest_delay(values) is not None


def wants_spectrum(values):
    if values.get("bmp_visualizer") == "spectrum":
        return True
    return any(isinstance(entry, dict) and entry.get("bmp_visualizer") == "spectrum"
               for entry in (values.get("displays") or {}).values())


class MediaCore:
    def __init__(self, connection, values, sink=None, on_state=None, clock=time.monotonic):
        self.conn = connection
        self.values = dict(values)
        self.sink = sink or (lambda message, coalesce=None: None)
        self.on_state = on_state or (lambda: None)
        self.clock = clock
        self.errors = collections.deque(maxlen=12)
        self.manager = selection.ActivePlayerManager.from_settings(self.values)
        self.manual = None            # player chosen at runtime from the window ("follow this one")
        self.art = {}                 # bus -> (url, id, state)
        self.images = {}              # art id -> PIL image (latest per player)
        self.sent_art = set()         # covers of the last snapshot, which the service keeps while it names them
        self._publish_source = None
        self._takeover_source = None
        self.dbus_state = "connected"
        self.watcher = mpris.MprisWatcher(connection, self._on_player, self._error, clock)
        self.volume = volume.SystemVolume(self._on_volume, self.values.get("bmp_volume_sink", ""),
                                          self.values.get("bmp_volume_max", 100))
        self.loader = artwork.ArtLoader(self._on_art)
        self.spectrum = None          # created on first use: NumPy is only loaded for the real spectrum
        self._heartbeat = None
        self._stopped = False         # answers and covers still on their way change nothing any more
        self._closed_handler = connection.connect("closed", self._on_closed)

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self.watcher.start()
        self._heartbeat = GLib.timeout_add_seconds(HEARTBEAT, self._tick)
        self.schedule_publish()

    def stop(self):
        self._stopped = True
        self.watcher.stop()
        self.volume.stop()
        if self.spectrum is not None:
            self.spectrum.stop()
        for attr in ("_heartbeat", "_publish_source", "_takeover_source"):
            source = getattr(self, attr)
            if source:
                GLib.source_remove(source)
                setattr(self, attr, None)

    def close(self):
        """Stop for good: also forget the connection (cores are recreated, not restarted)."""
        self.stop()
        if self._closed_handler:
            self.conn.disconnect(self._closed_handler)
            self._closed_handler = None

    def apply_settings(self, values):
        self.values = dict(values)
        self.manager.apply_settings(self.values)
        self.volume.max_percent = self.values.get("bmp_volume_max", 100)
        self.volume.set_wanted(self.values.get("bmp_volume_sink", ""))
        if self.spectrum is not None:
            self.spectrum.sensitivity = self.values.get("bmp_vis_sensitivity", 100) / 100
        self._update_spectrum()
        self.schedule_publish()

    def _on_closed(self, _conn, _remote_vanished, _error):
        self.dbus_state = "session bus closed"
        self._error("session D-Bus connection closed")
        self.schedule_publish()

    # ------------------------------------------------------------ events
    def _error(self, message):
        log.info("media: %s", message)
        self.errors.append(f"{time.strftime('%H:%M:%S')} {message}")

    def _on_player(self, bus, areas):
        player = self.watcher.players.get(bus)
        if "removed" in areas:
            self.art.pop(bus, None)
            if self.manual == bus:
                self.manual = None
        elif player is not None:
            self._update_art(bus, player, "track" in areas)
        self._update_spectrum()
        self.schedule_publish()

    def _on_volume(self):
        self.schedule_publish()

    def _update_art(self, bus, player, new_track=False):
        url = player.meta["art_url"]
        old_url, _old_id, state = self.art.get(bus, (None, None, "none"))
        if url == old_url:
            # The same address may hold another picture by the next track, or answer by then.
            if url and new_track and (artwork.is_local(url) or state == "error"):
                self.loader.request(url)
            return
        self.art[bus] = (url, None, "loading" if url else "none")
        self.loader.keep({used for used, _id, _state in self.art.values()})
        if url:
            self.loader.request(url)

    def _on_art(self, url, identifier, image, error):
        for bus, (art_url, _id, _state) in list(self.art.items()):
            if art_url == url:
                self.art[bus] = (url, identifier, "ok" if image is not None else "error")
        used = {art_id for _url, art_id, _state in self.art.values()}
        if image is not None and identifier in used:
            self.images[identifier] = image
        for stale in self.images.keys() - used:
            del self.images[stale]
        if error:
            self._error(f"album art: {error}")
        self.schedule_publish()

    def _send_covers(self, snapshot):
        named = {player["art"] for player in snapshot["players"][:model.MAX_PLAYERS]} & self.images.keys()
        for identifier in named - self.sent_art:
            self.sink(artwork.to_message(identifier, self.images[identifier]))
        self.sent_art = named

    def resend_all(self):
        """A service (re)connected: it has nothing yet."""
        self.sent_art = set()
        self.schedule_publish()

    def _on_bands(self, bands, mono):
        self.sink({"type": "spectrum", "bands": bands, "mono": mono}, coalesce="spectrum")

    def _update_spectrum(self):
        active = self.active_player()
        need = wants_spectrum(self.values) and active is not None and active.status == "Playing"
        if need and self.spectrum is None:
            from .spectrum import SpectrumCapture
            self.spectrum = SpectrumCapture(self._on_bands, self.values.get("bmp_vis_sensitivity", 100) / 100)
        if self.spectrum is None:
            return
        if need and not self.spectrum.running:
            self.spectrum.start()
        elif not need and self.spectrum.running:
            self.spectrum.stop()

    def _tick(self):
        self._update_spectrum()
        self.publish()
        return True

    # ------------------------------------------------------------ snapshot
    def active_player(self):
        if self.manual in self.watcher.players:
            return self.watcher.players[self.manual]
        wire = [model.clean_player(p.to_wire()) for p in self.watcher.players.values() if p.ready]
        bus = self.manager.choose([p for p in wire if p], self.clock())
        return self.watcher.players.get(bus)

    def snapshot(self):
        players = []
        for bus, player in self.watcher.players.items():
            if not player.ready:
                continue
            _url, art_id, art_state = self.art.get(bus, ("", None, "none"))
            players.append(player.to_wire(art_id if art_state == "ok" else None, art_state))
        active = self.active_player()
        return {"type": "snapshot", "v": model.PROTOCOL, "players": players,
                "active": active.bus if active else None, "volume": self.volume.snapshot(),
                "agent": {"version": __version__, "dbus": self.dbus_state,
                          "spectrum": self.spectrum.state if self.spectrum else "off",
                          "errors": list(self.errors)[-8:]},
                "sent_mono": self.clock()}

    def schedule_publish(self):
        if self._publish_source is None and not self._stopped:
            self._publish_source = GLib.timeout_add(PUBLISH_DEBOUNCE_MS, self._debounced)

    def _debounced(self):
        self._publish_source = None
        self.publish()
        return False

    def publish(self):
        snapshot = self.snapshot()
        self._send_covers(snapshot)
        self.sink(snapshot, coalesce="snapshot")
        self.on_state()
        self._schedule_takeover(snapshot)

    def _schedule_takeover(self, snapshot):
        """Re-evaluate exactly when a waiting player becomes eligible to take over
        (instead of waiting for the next heartbeat)."""
        active = next((p for p in snapshot["players"] if p["bus"] == snapshot["active"]), None)
        if active is not None and active["status"] == "Playing":
            return
        now = self.clock()
        waits = [p["playing_since_mono"] + selection.STEAL_AFTER - now for p in snapshot["players"]
                 if p["status"] == "Playing" and p["bus"] != snapshot["active"] and p.get("playing_since_mono")]
        waits = [w for w in waits if w > 0]
        if waits and self._takeover_source is None:
            def fire():
                self._takeover_source = None
                self.schedule_publish()
                return False
            self._takeover_source = GLib.timeout_add(int(min(waits) * 1000) + 50, fire)

    # ------------------------------------------------------------ commands
    def command(self, action, bus="", value=0.0, reply=None):
        """Run ``action`` on ``bus`` (empty = the active player). ``reply(ok, message)``."""
        reply = reply or (lambda ok, message: None)
        if action not in ACTIONS:
            reply(False, f"unknown action {action}")
            return
        if not math.isfinite(value):
            reply(False, "not a number")
            return
        if action in ("volume_set", "volume_up", "volume_down", "mute"):
            step = int(self.values.get("bmp_volume_step", 5))
            if action == "volume_set":
                self.volume.set_percent(value, reply)
            elif action == "volume_up":
                self.volume.change(step, reply)
            elif action == "volume_down":
                self.volume.change(-step, reply)
            else:
                self.volume.set_mute(None, reply)
            return
        if action == "retry_art":
            self.loader.retry_failed()
            for key in list(self.art):
                self.art.pop(key)
            for name, player in self.watcher.players.items():
                self._update_art(name, player)
            reply(True, "")
            return
        if action == "select":
            if bus and bus in self.watcher.players:
                self.manual = bus
            else:
                self.manual = None
            self.schedule_publish()
            reply(True, "")
            return
        player = self.watcher.players.get(bus) if bus else self.active_player()
        if player is None:
            reply(False, "no media player")
            return
        name = player.bus
        if action in mpris.COMMANDS:
            self.watcher.command(name, action, reply)
        elif action == "seek_to":
            self.watcher.seek_to(name, value, reply)
        elif action == "seek_by":
            self.watcher.seek_by(name, value, reply)
        elif action == "shuffle":
            if player.shuffle is None:
                reply(False, "shuffle is not supported by this player")
                return
            self.watcher.set_property(name, "Shuffle", GLib.Variant("b", not player.shuffle), reply)
        elif action == "loop":
            if player.loop is None:
                reply(False, "repeat is not supported by this player")
                return
            following = {"None": "Playlist", "Playlist": "Track", "Track": "None"}[player.loop]
            self.watcher.set_property(name, "LoopStatus", GLib.Variant("s", following), reply)
        elif action == "player_volume":
            if player.volume is None:
                reply(False, "this player has no own volume")
                return
            self.watcher.set_property(name, "Volume", GLib.Variant("d", max(0.0, min(1.0, value))), reply)

    def state_json(self, extra=None):
        snapshot = self.snapshot()
        snapshot["outputs"] = self.volume.outputs
        snapshot["manual"] = self.manual
        snapshot.update(extra or {})
        return json.dumps(snapshot, ensure_ascii=False)


# ---------------------------------------------------------------- agent process

class Agent:
    """One per session. *Active* while a display shows the media: owns the D-Bus
    name, watches MPRIS and feeds the service. *Dormant* otherwise: no D-Bus
    name, no MPRIS, no socket, only a cheap settings check every few seconds,
    so the display gets the music again as soon as the theme is applied, from
    the window or any other way: nothing would start it again before the next login."""

    def __init__(self, keep=False):
        self.keep = keep
        self.loop = GLib.MainLoop()
        self.store = settings_mod.SettingsStore()
        self.publisher = None
        self.core = None
        self.conn = None
        self.registration = None
        self.presence = None
        self.unused_since = None
        self.exit_code = 0

    @property
    def active(self):
        return self.core is not None

    def run(self):
        try:
            self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as error:
            log.error("no session bus: %s", error.message)
            return 1
        values = self.store.get()
        # The agent that watches the use of the computer follows the media too. One from
        # before the screen rest does not watch it: this one does, beside it.
        rests = presence.shortest_delay(values) is not None
        if agent_running(self.conn, presence.BUS_NAME if rests else BUS_NAME):
            log.info("media agent already running")
            return 0
        if self.keep or theme_in_use(values):
            if not self._activate() and not rests:
                log.info("media agent already running")
                return 0
        else:
            log.info("media agent %s dormant: no theme shows the media", __version__)
        self._watch_presence()
        self.conn.connect("closed", lambda *_: self.loop.quit())
        GLib.timeout_add_seconds(SETTINGS_EVERY, self._check_settings)
        for signum in (2, 15):
            unix_signal_add(signum, self._quit)
        self.loop.run()
        self.presence.stop()
        self._deactivate()
        return self.exit_code

    def _watch_presence(self):
        if self.presence is None:
            self.presence = presence.Watcher(self.conn)
        self.presence.apply(self.store.get())

    def _activate(self):
        """Take the D-Bus name and start feeding the display. False when another
        agent is already active (this process is then not needed)."""
        # Export the object first, then take the name: a client never sees the name without it.
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION)
        registration = register_object(self.conn, OBJECT_PATH, node.interfaces[0], self._on_call)
        try:
            reply = self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                        "RequestName", GLib.Variant("(su)", (BUS_NAME, 4)),     # DO_NOT_QUEUE
                                        GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 3000, None)
            owned = reply.unpack()[0] in (1, 4)      # PRIMARY_OWNER / ALREADY_OWNER
        except GLib.Error as error:
            log.warning("media agent: RequestName failed: %s", error.message)
            owned = False
        if not owned:
            self.conn.unregister_object(registration)
            return False
        publisher = ipc.Publisher()
        core = MediaCore(self.conn, self.store.get(), sink=publisher.publish, on_state=self._emit_changed)
        publisher.on_connect = lambda path: GLib.idle_add(self._resend)
        publisher.on_command = lambda action: GLib.idle_add(self._remote_command, action)
        self.core, self.publisher, self.registration = core, publisher, registration
        self.unused_since = None
        publisher.start()
        core.start()
        log.info("media agent %s running (sockets: %s)", __version__, ", ".join(publisher.paths))
        return True

    def _deactivate(self):
        if self.core is not None:
            self.core.close()
            self.core = None
        if self.publisher is not None:
            self.publisher.stop()
            self.publisher = None
        if self.registration is not None:
            self.conn.unregister_object(self.registration)
            self.registration = None
            try:
                self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                    "ReleaseName", GLib.Variant("(s)", (BUS_NAME,)), GLib.VariantType("(u)"),
                                    Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass

    def _remote_command(self, action):
        """A Big Media Player control touched on a display; ``Publisher`` lets only those pass."""
        if self.core is not None:
            log.info("media agent: %s from a touch display", action)
            self.core.command(action)
        return False

    def _resend(self):
        if self.core is not None:
            self.core.resend_all()
        return False

    def _quit(self):
        self.loop.quit()
        return False

    def _check_settings(self):
        changed = self.store.refresh()
        values = self.store.get()
        if changed:
            self._watch_presence()
        in_use = self.keep or theme_in_use(values)
        if not self.active:
            if in_use and not self._activate() and not self.presence.watching:
                # Another agent took over (started by the window): one is enough.
                log.info("another media agent is active; this one exits")
                self.loop.quit()
                return False
            return True
        if changed:
            self.core.apply_settings(values)
        if in_use:
            self.unused_since = None
            return True
        now = time.monotonic()
        self.unused_since = self.unused_since or now
        if now - self.unused_since > IDLE_EXIT_AFTER:
            log.info("no theme shows the media any more; media agent dormant")
            self._deactivate()
            self.unused_since = None
        return True

    def _emit_changed(self):
        try:
            self.conn.emit_signal(None, OBJECT_PATH, INTERFACE, "Changed", None)
        except GLib.Error:
            pass

    def _on_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        core = self.core
        if core is None:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.ServiceUnknown", "media agent is dormant")
            return
        if method == "GetState":
            extra = {"sockets": sorted(self.publisher.connected) if self.publisher else [], "pid": os.getpid()}
            invocation.return_value(GLib.Variant("(s)", (core.state_json(extra),)))
            return
        if method == "Command":
            action, bus, value = params.unpack()

            def reply(ok, message):
                invocation.return_value(GLib.Variant("(bs)", (bool(ok), str(message or ""))))
            core.command(action, bus, value, reply)
            return
        invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)


def run_agent(keep=False):
    return Agent(keep).run()


# ---------------------------------------------------------------- one-shot commands (keyboard shortcuts)

def agent_running(conn, name=BUS_NAME):
    try:
        reply = conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                               "NameHasOwner", GLib.Variant("(s)", (name,)), GLib.VariantType("(b)"),
                               Gio.DBusCallFlags.NONE, 2000, None)
        return reply.unpack()[0]
    except GLib.Error:
        return False


def call_agent(conn, action, bus="", value=0.0, timeout_ms=4000):
    reply = conn.call_sync(BUS_NAME, OBJECT_PATH, INTERFACE, "Command", GLib.Variant("(ssd)", (action, bus, value)),
                           GLib.VariantType("(bs)"), Gio.DBusCallFlags.NONE, timeout_ms, None)
    return reply.unpack()


def agent_state(conn, timeout_ms=2000):
    reply = conn.call_sync(BUS_NAME, OBJECT_PATH, INTERFACE, "GetState", None, GLib.VariantType("(s)"),
                           Gio.DBusCallFlags.NONE, timeout_ms, None)
    return json.loads(reply.unpack()[0])


def run_command(action, value=0.0):
    """``main.py --media ACTION [VALUE]``: through the agent, or a short-lived core."""
    if action not in ACTIONS:
        print(f"unknown action; use one of: {', '.join(ACTIONS)}")
        return 2
    conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    if agent_running(conn):
        ok, message = call_agent(conn, action, "", value)
    else:
        loop = GLib.MainLoop()
        core = MediaCore(conn, settings_mod.load())
        core.start()
        result = {}

        def go():
            core.command(action, "", value, lambda ok, message: (result.update(ok=ok, message=message), loop.quit()))
            return False
        GLib.timeout_add(700, go)              # let discovery and the volume backend answer
        GLib.timeout_add_seconds(6, loop.quit)
        loop.run()
        core.stop()
        ok, message = result.get("ok", False), result.get("message", "timeout")
    if not ok:
        print(message)
    return 0 if ok else 1
