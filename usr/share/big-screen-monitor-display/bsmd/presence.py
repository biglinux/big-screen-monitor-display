"""Tells the display service since when nobody uses the computer (session agent side).

The desktop is asked to announce when its input has been still for the shortest delay any
display waits for, and when it comes back: ``ext-idle-notify-v1`` on Wayland, the idle
counter of the server on X11, the idle monitor of GNOME. Nothing is polled and no input is
read: the only thing ever known, and sent, is the moment of the last use. Longer delays
need no announcement of their own, because that moment stays true until the return.
"""

import ctypes
import ctypes.util
import logging
import os
import socket
import struct
import time

from gi.repository import Gio, GLib

from .media import ipc, model

log = logging.getLogger("bsmd.presence")

BUS_NAME = "br.com.biglinux.BigScreenMonitor.Presence"     # one watcher per session bus
HEARTBEAT = 15                # seconds between two messages while idle: a hung agent must not hold the rest
RETRY = 30                    # seconds before a source that closed is asked for again
HANDSHAKE = 3.0


class Unavailable(Exception):
    """This desktop does not announce the use of the computer. ``reason`` is one of model.PRESENCE_REASONS."""

    def __init__(self, reason, detail=""):
        super().__init__(detail or reason)
        self.reason = reason


def shortest_delay(values):
    """Seconds of the first rest among the displays; None when none rests."""
    entries = [entry for entry in (values.get("displays") or {}).values() if entry.get("enabled", True)]
    delays = [chosen["rest_after"] for chosen in ({**values, **entry} for entry in [{}, *entries])
              if chosen["rest_enabled"]]
    return min(delays) * 60 if delays else None


# ---------------------------------------------------------------- Wayland

class WaylandIdle:
    """``ext-idle-notify-v1`` over the socket of the compositor.

    Five requests and two events of a stable wire format: no client library is needed."""

    NAME = "ext-idle-notify"
    DISPLAY, REGISTRY, SYNC, SEAT, NOTIFIER, NOTIFICATION = range(1, 7)      # object ids

    def __init__(self, seconds, changed, lost):
        self.changed, self.lost, self.seconds = changed, lost, seconds
        self.buffer = b""
        self.watch = None
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            self.sock.settimeout(HANDSHAKE)
            self.sock.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""),
                                           os.environ.get("WAYLAND_DISPLAY") or "wayland-0"))
            self._bind(self._globals())
        except (OSError, ValueError, struct.error) as error:
            self.sock.close()
            raise Unavailable("no_display", str(error)) from error
        except Unavailable:
            self.sock.close()
            raise
        self.sock.setblocking(False)
        self.watch = GLib.io_add_watch(self.sock.fileno(), GLib.PRIORITY_DEFAULT,
                                       GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR, self._ready)

    def _send(self, target, opcode, payload=b""):
        self.sock.sendall(struct.pack("=II", target, (8 + len(payload)) << 16 | opcode) + payload)

    def _messages(self):
        """The complete messages received: (object, opcode, payload)."""
        data = self.sock.recv(65536)
        if not data:
            raise ConnectionError("the compositor closed the connection")
        self.buffer += data
        while len(self.buffer) >= 8:
            target, header = struct.unpack_from("=II", self.buffer)
            size = header >> 16
            if size < 8:
                raise ValueError("bad message from the compositor")
            if len(self.buffer) < size:
                return
            payload, self.buffer = self.buffer[8:size], self.buffer[size:]
            yield target, header & 0xFFFF, payload

    def _globals(self):
        """interface -> (name, version) of the first object of each kind."""
        self._send(self.DISPLAY, 1, struct.pack("=I", self.REGISTRY))
        self._send(self.DISPLAY, 0, struct.pack("=I", self.SYNC))
        found = {}
        while True:
            for target, opcode, payload in self._messages():
                if target == self.SYNC:
                    return found
                if target == self.REGISTRY and opcode == 0:
                    name, length = struct.unpack_from("=II", payload)
                    interface = payload[8:8 + length - 1].decode("ascii", "replace")
                    version, = struct.unpack_from("=I", payload, 8 + (length + 3 & ~3))
                    found.setdefault(interface, (name, version))

    def _bind(self, found):
        if "ext_idle_notifier_v1" not in found or "wl_seat" not in found:
            raise Unavailable("no_protocol", "the compositor has no ext-idle-notify-v1")
        version = min(2, found["ext_idle_notifier_v1"][1])
        for interface, chosen, target in (("wl_seat", 1, self.SEAT), ("ext_idle_notifier_v1", version, self.NOTIFIER)):
            text = interface.encode() + b"\0"
            self._send(self.REGISTRY, 0, struct.pack("=II", found[interface][0], len(text)) +
                       text.ljust(len(text) + 3 & ~3, b"\0") + struct.pack("=II", chosen, target))
        # From version 2 on only the input counts; before, a video in full screen also holds the rest.
        self._send(self.NOTIFIER, 2 if version >= 2 else 1,
                   struct.pack("=III", self.NOTIFICATION, self.seconds * 1000, self.SEAT))

    def _ready(self, _fd, _condition):
        try:
            for target, opcode, payload in self._messages():
                if target == self.DISPLAY and opcode == 0:
                    raise ValueError(f"protocol error {payload[8:].decode('utf-8', 'replace').strip(chr(0))!r}")
                if target == self.NOTIFICATION:
                    self.changed(self.seconds if opcode == 0 else None)
        except BlockingIOError:
            return True
        except (OSError, ValueError, struct.error) as error:
            self.watch = None
            self.lost(str(error))
            return False
        return True

    def close(self):
        if self.watch is not None:
            GLib.source_remove(self.watch)
            self.watch = None
        self.sock.close()


# ---------------------------------------------------------------- X11

class _Value(ctypes.Structure):               # XSyncValue
    _fields_ = [("hi", ctypes.c_int), ("lo", ctypes.c_uint)]

    @classmethod
    def of(cls, number):
        return cls(number >> 32, number & 0xFFFFFFFF)

    def __int__(self):
        return (self.hi << 32) + self.lo


class _Counter(ctypes.Structure):             # XSyncSystemCounter
    _fields_ = [("name", ctypes.c_char_p), ("counter", ctypes.c_ulong), ("resolution", _Value)]


class _Alarm(ctypes.Structure):               # XSyncAlarmAttributes, its XSyncTrigger in line
    _fields_ = [("counter", ctypes.c_ulong), ("value_type", ctypes.c_int), ("wait_value", _Value),
                ("test_type", ctypes.c_int), ("delta", _Value), ("events", ctypes.c_int), ("state", ctypes.c_int)]


class _AlarmEvent(ctypes.Structure):          # XSyncAlarmNotifyEvent
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("alarm", ctypes.c_ulong), ("counter_value", _Value),
                ("alarm_value", _Value), ("time", ctypes.c_ulong), ("state", ctypes.c_int)]


class _Event(ctypes.Union):                   # XEvent: 24 longs
    _fields_ = [("type", ctypes.c_int), ("alarm", _AlarmEvent), ("pad", ctypes.c_long * 24)]


class X11Idle:
    """The IDLETIME counter of the X server, with one alarm: past the delay, then back under it."""

    NAME = "xsync"
    NEGATIVE_TRANSITION, POSITIVE_COMPARISON = 1, 2
    ATTRIBUTES = 0b111111                     # every XSyncCA* bit

    def __init__(self, seconds, changed, lost, fresh=False):
        self.changed, self.limit = changed, seconds * 1000
        self.watch = self.display = None
        try:
            self.x11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            self.xext = ctypes.CDLL(ctypes.util.find_library("Xext") or "libXext.so.6")
        except OSError as error:
            raise Unavailable("no_protocol", str(error)) from error
        self._declare()
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise Unavailable("no_display", "the X server did not answer")
        self.events, number = ctypes.c_int(), ctypes.c_int()
        major, minor = ctypes.c_int(), ctypes.c_int()
        self.counter = None
        if self.xext.XSyncQueryExtension(self.display, ctypes.byref(self.events), ctypes.byref(number)) and \
                self.xext.XSyncInitialize(self.display, ctypes.byref(major), ctypes.byref(minor)):
            self.counter = self._idle_counter()
        if self.counter is None:
            self.close()
            raise Unavailable("no_protocol", "the X server has no IDLETIME counter")
        self.alarm = None
        # After a sleep the time without input counts from the wake-up, not from before it.
        # Asking also refreshes the value the server compares a new alarm with.
        idle = self._value()
        self._arm(self.POSITIVE_COMPARISON, self.limit + (idle if fresh else 0))
        self.watch = GLib.io_add_watch(self.x11.XConnectionNumber(self.display), GLib.PRIORITY_DEFAULT,
                                       GLib.IOCondition.IN | GLib.IOCondition.HUP, self._ready)
        self._ready()

    def _declare(self):
        x11, xext, pointer = self.x11, self.xext, ctypes.c_void_p
        x11.XOpenDisplay.restype, x11.XOpenDisplay.argtypes = pointer, [ctypes.c_char_p]
        for name in ("XCloseDisplay", "XConnectionNumber", "XPending", "XFlush"):
            getattr(x11, name).argtypes = [pointer]
        x11.XNextEvent.argtypes = [pointer, ctypes.POINTER(_Event)]
        integers = ctypes.POINTER(ctypes.c_int)
        xext.XSyncQueryExtension.argtypes = xext.XSyncInitialize.argtypes = [pointer, integers, integers]
        xext.XSyncListSystemCounters.restype = ctypes.POINTER(_Counter)
        xext.XSyncListSystemCounters.argtypes = [pointer, integers]
        xext.XSyncFreeSystemCounterList.argtypes = [ctypes.POINTER(_Counter)]
        xext.XSyncFreeSystemCounterList.restype = None
        xext.XSyncQueryCounter.argtypes = [pointer, ctypes.c_ulong, ctypes.POINTER(_Value)]
        xext.XSyncCreateAlarm.restype = ctypes.c_ulong
        xext.XSyncCreateAlarm.argtypes = [pointer, ctypes.c_ulong, ctypes.POINTER(_Alarm)]
        xext.XSyncDestroyAlarm.argtypes = [pointer, ctypes.c_ulong]

    def _idle_counter(self):
        count = ctypes.c_int()
        counters = self.xext.XSyncListSystemCounters(self.display, ctypes.byref(count))
        if not counters:
            return None
        found = next((counters[i].counter for i in range(count.value) if counters[i].name == b"IDLETIME"), None)
        self.xext.XSyncFreeSystemCounterList(counters)
        return found

    def _value(self):
        value = _Value()
        self.xext.XSyncQueryCounter(self.display, self.counter, ctypes.byref(value))
        return int(value)

    def _arm(self, test, milliseconds):
        if self.alarm is not None:
            self.xext.XSyncDestroyAlarm(self.display, self.alarm)
        self.test = test
        wanted = _Alarm(self.counter, 0, _Value.of(milliseconds), test, _Value.of(0), 1, 0)
        self.alarm = self.xext.XSyncCreateAlarm(self.display, self.ATTRIBUTES, ctypes.byref(wanted))
        self.x11.XFlush(self.display)

    def _ready(self, *_):
        event = _Event()
        while self.x11.XPending(self.display):
            self.x11.XNextEvent(self.display, ctypes.byref(event))
            if event.type != self.events.value + 1 or event.alarm.alarm != self.alarm:
                continue
            if self.test == self.POSITIVE_COMPARISON:
                idle = int(event.alarm.counter_value)
                self._arm(self.NEGATIVE_TRANSITION, idle - 1)
                self.changed(idle / 1000)
            else:
                self._arm(self.POSITIVE_COMPARISON, self.limit)
                self.changed(None)
        return True

    def close(self):
        if self.watch is not None:
            GLib.source_remove(self.watch)
            self.watch = None
        if self.display:
            self.x11.XCloseDisplay(self.display)
            self.display = None


# ---------------------------------------------------------------- GNOME

class MutterIdle:
    """The idle monitor of GNOME, whose compositor has no ext-idle-notify."""

    NAME = "mutter"
    SERVICE, PATH = "org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core"

    def __init__(self, conn, seconds, changed):
        self.conn, self.changed, self.seconds = conn, changed, seconds
        self.back = None                      # the watch for the return, while idle
        self.signal = conn.signal_subscribe(self.SERVICE, self.SERVICE, "WatchFired", self.PATH, None,
                                            Gio.DBusSignalFlags.NONE, self._fired)
        try:
            self.idle = self._call("AddIdleWatch", GLib.Variant("(t)", (seconds * 1000,)))
        except GLib.Error as error:
            conn.signal_unsubscribe(self.signal)
            raise Unavailable("no_protocol", error.message) from error

    def _call(self, method, arguments=None):
        return self.conn.call_sync(self.SERVICE, self.PATH, self.SERVICE, method, arguments, GLib.VariantType("(u)"),
                                   Gio.DBusCallFlags.NO_AUTO_START, 3000, None).unpack()[0]

    def _fired(self, _conn, _sender, _path, _iface, _signal, params):
        watch = params.unpack()[0]
        if watch == self.idle:
            try:
                self.back = self._call("AddUserActiveWatch")
            except GLib.Error as error:
                log.warning("presence: the return cannot be watched: %s", error.message)
                return
            self.changed(self.seconds)
        elif watch == self.back:
            self.back = None
            self.changed(None)

    def close(self):
        self.conn.signal_unsubscribe(self.signal)
        for watch in (self.idle, self.back):
            if watch is not None:
                self.conn.call(self.SERVICE, self.PATH, self.SERVICE, "RemoveWatch", GLib.Variant("(u)", (watch,)),
                               None, Gio.DBusCallFlags.NO_AUTO_START, 1000, None, None)


# ---------------------------------------------------------------- the watcher of the session

def open_source(conn, seconds, changed, lost, fresh=False):
    """The source of this desktop. X11 is never used under Wayland: XWayland only sees the
    input of its own windows."""
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("XDG_SESSION_TYPE") == "wayland":
        try:
            return WaylandIdle(seconds, changed, lost)
        except Unavailable:
            try:
                return MutterIdle(conn, seconds, changed)
            except Unavailable:
                log.debug("presence: no GNOME idle monitor either")
            raise
    if os.environ.get("DISPLAY"):
        return X11Idle(seconds, changed, lost, fresh)
    raise Unavailable("no_display", "no graphical session")


def session_id(sessions_dir="/run/systemd/sessions"):
    """The logind session of this process, "" when the environment does not name a living one."""
    name = os.environ.get("XDG_SESSION_ID", "")
    if not name.isalnum():
        return ""
    try:
        with open(os.path.join(sessions_dir, name), encoding="utf-8") as handle:
            return name if f"UID={os.getuid()}" in handle.read().split("\n") else ""
    except OSError:
        return ""


class Watcher:
    """Owns the source while some display rests, and keeps the service informed."""

    def __init__(self, conn, publisher=ipc.Publisher):
        self.conn, self.new_publisher = conn, publisher
        self.seconds = None           # delay asked for, None: no display rests
        self.owner = 0                # id of the request for BUS_NAME
        self.publisher = self.source = None
        self.since = None             # last use of the computer while idle, in monotonic time
        self.reason = ""
        self.timer = None             # heartbeat while idle, or the next attempt after a loss
        self.sleep = None             # (system bus, subscription)

    def apply(self, values):
        """Follow the settings: one watch, for the shortest delay."""
        seconds = shortest_delay(values)
        if seconds == self.seconds:
            return
        self.seconds = seconds
        if seconds is None:
            self.stop()
        elif not self.owner:
            self.owner = Gio.bus_own_name_on_connection(self.conn, BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                                                        lambda *_: self._start(), lambda *_: self._end())
        elif self.publisher is not None:
            self._open()

    def stop(self):
        if self.owner:
            Gio.bus_unown_name(self.owner)
            self.owner = 0
        self._end()

    # ------------------------------------------------------------ while this process owns the name
    def _start(self):
        self.publisher = self.new_publisher()
        self.publisher.on_connect = lambda _path: GLib.idle_add(self._publish)
        self.publisher.start()
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            self.sleep = bus, bus.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager",
                                                   "PrepareForSleep", "/org/freedesktop/login1", None,
                                                   Gio.DBusSignalFlags.NONE, self._on_sleep)
        except GLib.Error as error:
            log.debug("presence: no logind signals: %s", error.message)
        self._open()

    def _end(self):
        self._close()
        if self.sleep is not None:
            self.sleep[0].signal_unsubscribe(self.sleep[1])
            self.sleep = None
        if self.publisher is not None:
            self.publisher.stop()
            self.publisher = None

    def _close(self):
        self._tick_every(None)
        if self.source is not None:
            self.source.close()
            self.source = None
        self.since = None

    def _open(self, fresh=False):
        self._close()
        try:
            self.source = open_source(self.conn, self.seconds, self._changed, self._lost, fresh)
            self.reason = ""
            log.info("presence: %s, after %d s", self.source.NAME, self.seconds)
        except Unavailable as error:
            if error.reason != self.reason:
                log.warning("presence: the use of the computer is not known: %s", error)
            self.reason = error.reason
            if error.reason == "no_display":
                self._tick_every(RETRY, self._retry)
        self._publish()

    def _retry(self):
        self.timer = None
        self._open()
        return False

    def _lost(self, detail):
        log.warning("presence: the source ended: %s", detail)
        self._close()
        self.reason = "lost"
        self._publish()
        self._tick_every(RETRY, self._retry)

    def _on_sleep(self, *arguments):
        if not arguments[-1].unpack()[0]:             # awake again
            self._open(fresh=True)

    def _changed(self, idle_for):
        self.since = None if idle_for is None else time.monotonic() - idle_for
        self._tick_every(HEARTBEAT if self.since is not None else None, self._beat)
        self._publish()

    def _tick_every(self, seconds, callback=None):
        if self.timer is not None:
            GLib.source_remove(self.timer)
        self.timer = None if seconds is None else GLib.timeout_add_seconds(seconds, callback)

    def _publish(self):
        if self.publisher is not None:
            self.publisher.publish({"type": "presence", "v": model.PROTOCOL,
                                    "source": self.source.NAME if self.source is not None else "none",
                                    "reason": self.reason, "since": self.since, "sent": time.monotonic(),
                                    "session": session_id()}, "presence")

    def _beat(self):
        self._publish()
        return True
