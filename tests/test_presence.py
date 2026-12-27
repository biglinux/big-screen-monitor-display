"""Whether somebody uses the computer: the sources of each desktop and the way to the displays."""

import ctypes
import os
import shutil
import socket
import struct
import subprocess
import threading
import time

import pytest

pytest.importorskip("gi")
from bsmd import presence, settings  # noqa: E402
from bsmd.media import hub, ipc, model  # noqa: E402
from test_media_dbus import bus_address, connect, spin  # noqa: E402, F401 (fixture)
from gi.repository import Gio, GLib  # noqa: E402

USER = os.getuid()


@pytest.fixture
def events():
    return []


class Compositor:
    """The few messages of a Wayland compositor that announces the use of its seat."""

    def __init__(self, path, version=2):
        self.version, self.requests = version, []
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(path)
        self.listener.listen(4)
        self.client = None
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                self.client = self.listener.accept()[0]
                self._talk(self.client)
            except OSError:
                return

    def _talk(self, client):
        data = b""
        while True:
            more = client.recv(4096)
            if not more:
                client.close()
                return
            data += more
            while len(data) >= 8:
                target, header = struct.unpack_from("=II", data)
                body, data = data[8:header >> 16], data[header >> 16:]
                self.requests.append((target, header & 0xFFFF, body))
                if (target, header & 0xFFFF) == (1, 1):
                    registry, = struct.unpack("=I", body)
                    self.event(registry, 0, self._global(7, "wl_seat", 9))
                    if self.version:
                        self.event(registry, 0, self._global(12, "ext_idle_notifier_v1", self.version))
                elif (target, header & 0xFFFF) == (1, 0):
                    self.event(struct.unpack("=I", body)[0], 0, b"\0" * 4)

    @staticmethod
    def _global(name, interface, version):
        text = interface.encode() + b"\0"
        return struct.pack("=II", name, len(text)) + text.ljust(len(text) + 3 & ~3, b"\0") + struct.pack("=I", version)

    def event(self, target, opcode, body=b""):
        self.client.sendall(struct.pack("=II", target, 8 + len(body) << 16 | opcode) + body)

    def close(self):
        self.listener.close()
        if self.client is not None:
            self.client.close()


@pytest.fixture
def compositor(tmp_path, monkeypatch):
    made = []
    monkeypatch.setenv("WAYLAND_DISPLAY", str(tmp_path / "wl"))
    monkeypatch.setenv("DISPLAY", ":999")                 # XWayland is there too, and must not be asked

    def start(version=2):
        made.append(Compositor(str(tmp_path / "wl"), version))
        return made[-1]
    yield start
    for one in made:
        one.close()


@pytest.mark.parametrize("version,request_code", [(1, 1), (2, 2), (3, 2)])
def test_wayland_says_when_the_seat_rests(compositor, events, version, request_code):
    """Version 2 asks for the input alone, which a video that keeps the screen on does not hold."""
    server = compositor(version)
    source = presence.open_source(None, 300, events.append, events.append)
    assert spin(lambda: any(target == 5 for target, _code, _body in server.requests))
    target, code, body = server.requests[-1]
    assert code == request_code and struct.unpack("=III", body) == (6, 300_000, 4)
    server.event(6, 0)
    assert spin(lambda: events == [300])
    server.event(6, 1)
    assert spin(lambda: events == [300, None])
    server.client.shutdown(socket.SHUT_RDWR)
    assert spin(lambda: len(events) == 3 and "closed" in events[2])
    source.close()


def test_a_desktop_that_does_not_tell_is_not_guessed(compositor, bus_address, events):         # noqa: F811
    compositor(version=0)
    with pytest.raises(presence.Unavailable) as error:
        presence.open_source(connect(bus_address), 300, events.append, events.append)
    assert error.value.reason == "no_protocol"


class Mutter:
    """org.gnome.Mutter.IdleMonitor as GNOME Shell offers it."""

    XML = """<node><interface name="org.gnome.Mutter.IdleMonitor">
      <method name="AddIdleWatch"><arg type="t" direction="in"/><arg type="u" direction="out"/></method>
      <method name="AddUserActiveWatch"><arg type="u" direction="out"/></method>
      <method name="RemoveWatch"><arg type="u" direction="in"/></method>
      <signal name="WatchFired"><arg type="u"/></signal></interface></node>"""

    def __init__(self, conn):
        self.conn, self.watches, self.next = conn, {}, 1
        conn.register_object(presence.MutterIdle.PATH, Gio.DBusNodeInfo.new_for_xml(self.XML).interfaces[0],
                             self._call, None, None)
        conn.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "RequestName",
                       GLib.Variant("(su)", (presence.MutterIdle.SERVICE, 4)), None, Gio.DBusCallFlags.NONE, -1, None)

    def _call(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method == "RemoveWatch":
            self.watches.pop(params.unpack()[0])
            return invocation.return_value(None)
        self.watches[self.next] = params.unpack()[0] if method == "AddIdleWatch" else None
        self.next += 1
        return invocation.return_value(GLib.Variant("(u)", (self.next - 1,)))

    def fire(self, watch):
        if self.watches[watch] is None:              # a watch for the return serves once
            del self.watches[watch]
        self.conn.emit_signal(None, presence.MutterIdle.PATH, presence.MutterIdle.SERVICE, "WatchFired",
                              GLib.Variant("(u)", (watch,)))


def test_gnome_tells_through_its_idle_monitor(bus_address, events):                            # noqa: F811
    context = GLib.MainContext()
    ready, made, stop = threading.Event(), [], threading.Event()

    def shell():
        context.push_thread_default()
        made.append(Mutter(connect(bus_address)))
        ready.set()
        while not stop.is_set():
            context.iteration(False)
            time.sleep(0.005)
    thread = threading.Thread(target=shell, daemon=True)
    thread.start()
    assert ready.wait(5)
    source = presence.MutterIdle(connect(bus_address), 120, events.append)
    try:
        assert made[0].watches == {1: 120_000}
        made[0].fire(1)
        assert spin(lambda: events == [120])
        made[0].fire(2)
        assert spin(lambda: events == [120, None])
        made[0].fire(1)
        assert spin(lambda: events == [120, None, 120])
        source.close()
        assert spin(lambda: not made[0].watches)
    finally:
        stop.set()
        thread.join(5)


@pytest.mark.skipif(not shutil.which("Xvfb"), reason="Xvfb is not installed")
def test_x11_counts_the_input_of_the_server(monkeypatch, events):
    reader, writer = os.pipe()
    server = subprocess.Popen(["Xvfb", "-displayfd", str(writer), "-screen", "0", "64x64x24", "-noreset"],
                              pass_fds=[writer], stderr=subprocess.DEVNULL)
    os.close(writer)
    source = None

    def ask(**options):
        """Xlib ends the process when its server goes: the connection is closed first."""
        nonlocal source
        if source is not None:
            source.close()
        source = presence.open_source(None, 1, events.append, events.append, **options)
    try:
        with os.fdopen(reader) as handle:
            monkeypatch.setenv("DISPLAY", ":" + handle.readline().strip())
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
        ask()
        assert spin(lambda: len(events) == 1, timeout=4) and 1.0 <= events[0] < 1.5
        try:
            tests = ctypes.CDLL("libXtst.so.6")
        except OSError:
            pytest.skip("libXtst is not installed")
        tests.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p] + [ctypes.c_int] * 3 + [ctypes.c_ulong]
        tests.XTestFakeMotionEvent(source.display, -1, 9, 9, 0)
        source.x11.XFlush(source.display)
        assert spin(lambda: events[1:] == [None])
        # An agent that starts late knows how long nobody has been there, except after a sleep.
        time.sleep(1.2)
        ask()
        assert spin(lambda: len(events) == 3, timeout=0.5) and events[2] > 1.1
        ask(fresh=True)
        assert not spin(lambda: len(events) == 4, timeout=0.5) and spin(lambda: len(events) == 4)
    finally:
        if source is not None:
            source.close()
        server.terminate()
        server.wait(5)


# ------------------------------------------------------------------ the watcher of the session

@pytest.fixture
def display(tmp_path, monkeypatch):
    """The side of the service: a hub listening on a socket of this test."""
    path = str(tmp_path / "m.sock")
    monkeypatch.setattr(ipc, "socket_candidates", lambda: [path])
    monkeypatch.setattr(ipc, "active_seat", lambda *_: (USER, ""))
    monkeypatch.setattr(ipc.Publisher, "KEPT_AFTER", 0.01)
    service = hub.MediaHub(path)
    assert service.start()
    yield service
    service.stop()


def values(**changed):
    return {**settings.defaults(), "rest_enabled": True, **changed}


def test_from_the_desktop_to_the_display(bus_address, compositor, display):                    # noqa: F811
    server = compositor()
    watcher, second = presence.Watcher(connect(bus_address)), presence.Watcher(connect(bus_address))
    try:
        watcher.apply(values())
        assert spin(lambda: display.presence_status()["source"] == "ext-idle-notify")
        assert display.idle_since() is None
        second.apply(values())                                   # another agent of the session waits its turn
        server.event(6, 0)
        assert spin(lambda: display.idle_since() is not None)
        assert abs(time.monotonic() - 300 - display.idle_since()) < 1.0
        server.event(6, 1)
        assert spin(lambda: display.idle_since() is None)
        assert second.publisher is None
        server.event(6, 0)
        assert spin(lambda: display.idle_since() is not None)
        watcher._on_sleep(GLib.Variant("(b)", (False,)))         # awake: what was known is over
        assert spin(lambda: display.idle_since() is None and server.requests[-1][0] == 5)
        server.client.shutdown(socket.SHUT_RDWR)
        assert spin(lambda: display.presence_status()["reason"] == "lost")
        watcher.stop()
        assert spin(lambda: second.publisher is not None)
        assert spin(lambda: display.presence_status()["source"] == "ext-idle-notify")
        second.apply(values(rest_enabled=False))                 # nobody rests: nothing is watched
        assert second.source is None and second.publisher is None
        assert spin(lambda: display.presence_status()["reason"] == "no_agent")
    finally:
        watcher.stop()
        second.stop()


def test_the_shortest_delay_is_the_one_watched():
    displays = {"a": {"rest_after": 3}, "b": {"rest_after": 1, "enabled": False}, "c": {"rest_enabled": False}}
    assert presence.shortest_delay(values(rest_after=10, displays=displays)) == 180
    assert presence.shortest_delay(values(rest_enabled=False, displays=displays)) is None
    assert presence.shortest_delay(values(rest_enabled=False, displays={"a": {"rest_enabled": True}})) == 300


def test_the_session_is_named_only_when_it_lives(tmp_path, monkeypatch):
    (tmp_path / "3").write_text(f"UID={USER}\nACTIVE=1\n")
    (tmp_path / "4").write_text(f"UID={USER + 1}\n")
    named = []
    for name in ("3", "4", "5", "../3", ""):
        monkeypatch.setenv("XDG_SESSION_ID", name)
        named.append(presence.session_id(str(tmp_path)))
    assert named == ["3", "", "", "", ""]


GOOD = {"type": "presence", "source": "xsync", "reason": "", "since": 90.0, "sent": 100.0, "session": "2"}


@pytest.mark.parametrize("wrong", [
    {"source": "guess"}, {"source": None}, {"reason": "<b>x"}, {"since": "90"}, {"since": 101.0}, {"since": True},
    {"since": float("nan")}, {"sent": None}, {"sent": float("nan")}, {"sent": 150.0}, {"session": 2},
    {"session": "x" * 33}, {"source": "none"}])
def test_messages_that_cannot_be_true_are_refused(wrong):
    assert model.clean_presence(GOOD, 100.0) == {key: GOOD[key] for key in GOOD if key != "type"}
    assert model.clean_presence({**GOOD, **wrong}, 100.0) is None
