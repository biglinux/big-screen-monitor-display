"""What the media socket and the hub refuse, and which user they serve."""

import base64
import errno
import os
import socket
import struct
import subprocess
import sys
import threading
import time

import pytest

from bsmd.media import hub, ipc
from test_media import player, snapshot_message, spin_until

UID_A, UID_B = 1001, 1002


def snapshot(title):
    return snapshot_message([player(title=title)], active="org.mpris.MediaPlayer2.spotify")


def cover(red, identifier="cover"):
    rgb = base64.b64encode(bytes([red, 0, 0]) * 4).decode()
    return {"type": "art", "id": identifier, "w": 2, "h": 2, "rgb": rgb}


def closed(sock):
    """The other end closed the connection (or refused what is still being sent)."""
    sock.settimeout(3)
    try:
        return sock.recv(1) == b""
    except ConnectionError:
        return True


@pytest.fixture
def service(tmp_path):
    """(server, received messages, connect())."""
    received, sockets = [], []
    server = ipc.Server(str(tmp_path / "media.sock"), lambda uid, message: received.append(message),
                        authorize=lambda uid: True)
    assert server.start()

    def connect():
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sockets.append(sock)
        sock.connect(server.path)
        return sock
    yield server, received, connect
    for sock in sockets:
        sock.close()
    server.stop()


# ---------------------------------------------------------------- refusals

@pytest.mark.parametrize("payload", [
    b"[" * 200_000, b'{"a":' * 200_000, b"{x}", b"\xff\xfe{}", b"[]", b"1" * 10_000, b"",
], ids=["deep list", "deep object", "not json", "not utf-8", "not an object", "huge number", "empty"])
def test_bad_frame_ends_only_its_connection(service, payload):
    server, received, connect = service
    good, bad = connect(), connect()
    frame = ipc.HEADER.pack(len(payload)) + payload
    with pytest.raises(ValueError):           # the refusal both ends of the socket handle
        ipc.FrameDecoder().feed(frame)
    bad.sendall(frame)
    assert closed(bad)
    good.sendall(ipc.encode({"type": "snapshot"}))
    assert spin_until(lambda: received == [{"type": "snapshot"}])
    assert server.listening and len(server.clients) == 1


def test_frames_per_second_are_limited(service):
    _server, received, connect = service
    sock = connect()
    sock.sendall(ipc.encode({"type": "spectrum"}) * (ipc.MAX_FRAMES_PER_SECOND + 5))
    assert closed(sock)
    assert len(received) == ipc.MAX_FRAMES_PER_SECOND


def test_bytes_per_second_are_limited(service, monkeypatch):
    monkeypatch.setattr(ipc, "MAX_BYTES_PER_SECOND", 4000)
    _server, received, connect = service
    sock = connect()
    sock.sendall(ipc.encode({"type": "x" * 5000}))
    assert closed(sock) and received == []


def test_frames_over_the_size_are_never_sent():
    with pytest.raises(ValueError):
        ipc.encode({"title": "x" * ipc.MAX_FRAME})


def test_failing_handler_ends_only_its_connection(service):
    server, received, connect = service
    good, bad = connect(), connect()

    def handler(_uid, message):
        if message["type"] == "bad":
            raise KeyError("handler")
        received.append(message)
    server.on_message = handler
    bad.sendall(ipc.encode({"type": "bad"}))
    assert closed(bad)
    good.sendall(ipc.encode({"type": "good"}))
    assert spin_until(lambda: received == [{"type": "good"}])


def test_connections_are_limited_and_freed_by_a_user_switch(service, monkeypatch):
    server, _received, connect = service
    seat = [UID_A]
    uids = iter([UID_A] * (ipc.MAX_CLIENTS + 1) + [UID_B])
    monkeypatch.setattr(ipc, "peer_uid", lambda sock: next(uids))
    server.authorize = lambda uid: uid == seat[0]
    first = [connect() for _ in range(ipc.MAX_CLIENTS)]
    assert spin_until(lambda: len(server.clients) == ipc.MAX_CLIENTS)
    assert closed(connect()) and server.rejected == 1
    seat[0] = UID_B                       # the silent connections of A must not keep B out
    connect()
    assert spin_until(lambda: [state["uid"] for state in server.clients.values()] == [UID_B])
    assert all(closed(sock) for sock in first)


def test_endless_connections_leave_room_for_the_agent(service, monkeypatch):
    server, _received, _connect = service

    def by_process(sock):
        pid, _uid, _gid = struct.unpack("iII", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return UID_A if pid == os.getpid() else UID_B
    monkeypatch.setattr(ipc, "peer_uid", by_process)
    server.authorize = lambda uid: uid == UID_A
    flood = subprocess.Popen([sys.executable, "-c", """
import socket, sys
while True:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(sys.argv[1])
""", server.path], stderr=subprocess.DEVNULL)
    publisher = ipc.Publisher([server.path])
    try:
        assert spin_until(lambda: server.rejected > ipc.REFUSED_RUN)
        start, before = time.monotonic(), server.rejected
        publisher.start()
        assert spin_until(lambda: publisher.connected)
        assert publisher.failures[server.path] == 0 and len(server.clients) == 1
        runs = (time.monotonic() - start) / ipc.REFUSED_PAUSE + 2
        assert server.rejected - before <= ipc.REFUSED_RUN * runs
    finally:
        flood.kill()
        flood.wait()
        publisher.stop()


def test_service_out_of_descriptors_waits_and_still_reads(service):
    server, received, connect = service
    client = connect()
    assert spin_until(lambda: len(server.clients) == 1)
    listener, asked = server.listener, []

    class Full:
        def accept(self):
            asked.append(time.monotonic())
            raise OSError(errno.EMFILE, "too many open files")

        def fileno(self):
            return listener.fileno()
    server.listener = Full()
    try:
        connect()
        assert spin_until(lambda: asked)
        client.sendall(ipc.encode({"type": "snapshot"}))
        assert spin_until(lambda: received, timeout=0.3)
        time.sleep(0.7)
        assert len(asked) <= 3
    finally:
        server.listener = listener
    assert spin_until(lambda: len(server.clients) == 2)


def test_who_is_accepted(tmp_path):
    seats = str(tmp_path)
    assert not ipc.default_authorize(None, seats)
    # No logind: the service's own user and people's accounts, not the system's.
    assert ipc.default_authorize(os.getuid(), seats) and ipc.default_authorize(1000, seats)
    assert not ipc.default_authorize(999, seats)
    # logind runs and nobody is in front of the computer.
    (tmp_path / "seat0").write_text("IS_SEAT0=1\nCAN_TTY=1\n")
    assert not ipc.default_authorize(os.getuid(), seats) and not ipc.default_authorize(1000, seats)


# ---------------------------------------------------------------- separation between users

@pytest.fixture
def shared_computer(tmp_path, monkeypatch):
    """(hub, connect(uid), switch_to(uid)) of a computer with two people logged in."""
    seat, uids, sockets = [UID_A], [], []
    monkeypatch.setattr(ipc, "active_seat_uid", lambda *_args: seat[0])
    monkeypatch.setattr(ipc, "peer_uid", lambda sock: uids.pop(0))
    media = hub.MediaHub(str(tmp_path / "media.sock"))
    assert media.start()

    def connect(uid):
        uids.append(uid)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sockets.append(sock)
        sock.connect(media.socket_path)
        assert spin_until(lambda: not uids)
        return sock

    def switch_to(uid):
        seat[0] = uid
    yield media, connect, switch_to
    for sock in sockets:
        sock.close()
    media.stop()


def titles(media):
    return [p["title"] for p in media.view().players]


def test_user_switch_hides_the_other_users_music(shared_computer):
    media, connect, switch_to = shared_computer
    sock_a = connect(UID_A)
    sock_a.sendall(ipc.encode(snapshot("Song of A")) + ipc.encode(cover(200)))
    assert spin_until(lambda: titles(media) == ["Song of A"] and media.view().art("cover"))

    switch_to(UID_B)                      # B has no agent yet: an empty display, no controls
    view = media.view()
    assert view.players == [] and view.art("cover") is None and not view.connected
    assert media.status()["players"] == [] and media.status()["uid"] is None
    assert media.command("next") is False

    # The connection of A is still open: what it says now is dropped with it.
    sock_a.sendall(ipc.encode(snapshot("Private song of A")))
    assert closed(sock_a)
    assert media.states[UID_A]["snapshot"]["players"][0]["title"] == "Song of A"
    assert titles(media) == []


def test_covers_and_commands_stay_with_their_user(shared_computer):
    media, connect, switch_to = shared_computer
    sock_a = connect(UID_A)
    sock_a.sendall(ipc.encode(snapshot("Song of A")) + ipc.encode(cover(200)) + ipc.encode(cover(90, "onlya")))
    assert spin_until(lambda: media.view().art("onlya"))
    media.server.authorize = lambda uid: True          # A stays connected, as between two of its messages
    switch_to(UID_B)
    sock_b = connect(UID_B)
    sock_b.sendall(ipc.encode(snapshot("Song of B")) + ipc.encode(cover(10)))
    assert spin_until(lambda: titles(media) == ["Song of B"] and media.view().art("cover"))
    assert media.view().art("cover").getpixel((0, 0)) == (10, 0, 0)
    assert media.view().art("onlya") is None
    assert media.command("next") is True
    sock_b.settimeout(3)
    assert ipc.FrameDecoder().feed(sock_b.recv(4096)) == [{"type": "command", "v": 1, "action": "next"}]
    sock_a.settimeout(0.2)
    with pytest.raises(TimeoutError):
        sock_a.recv(1)
    switch_to(UID_A)
    assert titles(media) == ["Song of A"] and media.view().art("cover").getpixel((0, 0)) == (200, 0, 0)


def test_newest_user_is_shown_without_logind(tmp_path, monkeypatch):
    monkeypatch.setattr(ipc, "active_seat_uid", lambda *_args: None)
    clock = [100.0]
    media = hub.MediaHub(str(tmp_path / "media.sock"), clock=lambda: clock[0])
    media.on_message(UID_A, snapshot("First"))
    clock[0] += 1
    media.on_message(UID_B, snapshot("Second"))
    assert titles(media) == ["Second"]


# ---------------------------------------------------------------- hub limits

def test_touch_commands_are_limited(shared_computer):
    media, connect, _switch_to = shared_computer
    connect(UID_A).sendall(ipc.encode(snapshot("Song")))
    assert spin_until(lambda: titles(media))
    media.clock = lambda: 1000.0
    assert [media.command("next") for _ in range(ipc.REMOTE_PER_SECOND + 2)] == \
        [True] * ipc.REMOTE_PER_SECOND + [False] * 2


def test_covers_kept_are_limited_and_damaged_ones_dropped():
    media = hub.MediaHub()
    media.on_message(UID_A, snapshot("Song"))
    for index in range(hub.ART_CACHE + 4):
        media.on_message(UID_A, cover(index, f"id{index}"))
    assert sum(media.view().art(f"id{index}") is not None for index in range(hub.ART_CACHE + 4)) == hub.ART_CACHE
    media.on_message(UID_A, dict(cover(1, "damaged"), rgb="AAAA"))
    media.on_message(UID_A, dict(cover(1, "damaged"), rgb="not base64"))
    assert media.invalid == 2 and media.view().art("damaged") is None


def test_covers_of_a_user_who_left_make_room(shared_computer):
    media, connect, switch_to = shared_computer
    sock_a = connect(UID_A)
    sock_a.sendall(ipc.encode(snapshot("Song of A")) + ipc.encode(cover(200)))
    assert spin_until(lambda: media.view().art("cover"))
    sock_a.close()
    assert spin_until(lambda: media.view().stale)
    assert media.view().art("cover")              # its last cover, until somebody else needs the memory
    switch_to(UID_B)
    connect(UID_B).sendall(ipc.encode(cover(10)))
    assert spin_until(lambda: media.view().art("cover"))
    switch_to(UID_A)
    assert media.view().art("cover") is None


def test_disconnected_agent_is_stale(shared_computer):
    media, connect, _switch_to = shared_computer
    sock = connect(UID_A)
    sock.sendall(ipc.encode(snapshot("Song")))
    assert spin_until(lambda: titles(media))
    sock.close()
    assert spin_until(lambda: media.view().stale)
    assert titles(media) == []


def test_user_leaves_with_the_last_connection(shared_computer):
    media, connect, _switch_to = shared_computer
    first, second = connect(UID_A), connect(UID_A)
    first.sendall(ipc.encode(snapshot("Song")))
    assert spin_until(lambda: titles(media) and len(media.server.clients) == 2)
    second.close()
    assert spin_until(lambda: len(media.server.clients) == 1)
    time.sleep(0.05)
    assert titles(media) == ["Song"]
    first.close()
    assert spin_until(lambda: media.view().stale)


# ---------------------------------------------------------------- agent side

def test_refused_agent_backs_off_and_sends_nothing(tmp_path, monkeypatch):
    path = str(tmp_path / "media.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(8)
    attempts, received = [], []

    def refuse():
        while True:
            try:
                sock, _address = listener.accept()
            except OSError:
                return
            attempts.append(time.monotonic())
            sock.shutdown(socket.SHUT_WR)          # what a closed service does, but the bytes stay readable
            sock.settimeout(1)
            received.append(sock.recv(65536))
            sock.close()
    threading.Thread(target=refuse, daemon=True).start()
    monkeypatch.setattr(ipc.Publisher, "RETRY", (0.1, 0.2, 0.4, 30.0))
    publisher = ipc.Publisher([path])
    welcomed = []
    publisher.on_connect = welcomed.append
    publisher.publish(cover(1))
    publisher.start()
    try:
        assert spin_until(lambda: len(attempts) == 4, timeout=6)
        time.sleep(1.0)
        assert len(attempts) == 4 and attempts[3] - attempts[2] > attempts[1] - attempts[0]
        assert received == [b""] * 4 and welcomed == [] and not publisher.connected
    finally:
        publisher.stop()
        listener.shutdown(socket.SHUT_RDWR)
        listener.close()


def test_agent_limits_commands_and_ignores_the_rest(tmp_path):
    path = str(tmp_path / "media.sock")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(1)
    publisher = ipc.Publisher([path])
    commands = []
    publisher.on_command = commands.append
    publisher.start()
    service_end, _address = listener.accept()
    try:
        for message in ({"type": "command", "action": "launch"}, {"type": "command", "action": ["next"]},
                        {"type": "other", "action": "next"}, {"action": "next"}):
            service_end.sendall(ipc.encode(message))
        service_end.sendall(ipc.encode({"type": "command", "action": "previous"}))
        assert spin_until(lambda: commands) and commands == ["previous"]
        service_end.sendall(ipc.encode({"type": "command", "action": "next"}) * (ipc.REMOTE_PER_SECOND + 5))
        assert spin_until(lambda: len(commands) == ipc.REMOTE_PER_SECOND)
        time.sleep(0.2)
        assert commands == ["previous"] + ["next"] * (ipc.REMOTE_PER_SECOND - 1)
        service_end.sendall(struct.pack(">I", ipc.MAX_FRAME + 1))
        service_end.settimeout(3)
        while service_end.recv(4096):          # the agent leaves a service that talks nonsense
            pass
    finally:
        publisher.stop()
        service_end.close()
        listener.close()


def test_idle_connection_wakes_nobody(service):
    """Guards: timing: both ends sleep until something is sent."""
    server, _received, _connect = service
    publisher = ipc.Publisher([server.path])
    publisher.start()

    def wakeups():
        total = 0
        for thread in threading.enumerate():
            if thread.name.startswith("media-"):
                with open(f"/proc/self/task/{thread.native_id}/status", encoding="ascii") as handle:
                    total += sum(int(line.split()[1]) for line in handle if line.startswith("voluntary"))
        return total
    try:
        assert spin_until(lambda: publisher.connected)
        time.sleep(0.2)
        before = wakeups()
        time.sleep(1.5)
        assert wakeups() == before
    finally:
        publisher.stop()
