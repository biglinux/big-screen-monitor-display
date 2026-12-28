"""Local IPC between the session media agent and the display service.

Transport: one AF_UNIX stream socket owned by the service
(``/run/big-screen-monitor-display/media.sock``; ``$XDG_RUNTIME_DIR/...``
for manual runs). Frames are a 4-byte big-endian length followed by a UTF-8
JSON object (see :mod:`bsmd.media.model`). Data flows agent -> service, with
one exception: a Big Media Player control touched on a touch display (FOSTON,
Android) goes back as ``{"type": "command", "action": ...}``, where
``action`` is one of :data:`REMOTE_ACTIONS` (play/pause, next, previous,
volume and mute - nothing that opens, launches or reads anything). The agent
checks the list again and runs it on the active MPRIS player as if the
user had pressed the same button in the window.

Authentication: the kernel reports the peer's uid (SO_PEERCRED). Only the
user of the active session on seat0 is rendered (``/run/systemd/seats``),
so on a shared computer one user's agent cannot paint over another user's
session; without logind the service's own uid and regular users are accepted.
Limits: frame size, number of connections, frames and bytes per second. A client
over one of them, or one that sends anything else than JSON objects, is closed.
"""

import collections
import errno
import json
import logging
import os
import selectors
import socket
import struct
import threading
import time

log = logging.getLogger("bsmd.media")

SOCKET_NAME = "media.sock"
SYSTEM_SOCKET = "/run/big-screen-monitor-display/media.sock"
MAX_FRAME = 2 * 1024 * 1024
MAX_CLIENTS = 8
LISTEN_QUEUE = 128          # room for the agent beside a program that connects without end
REFUSED_RUN = 64            # connections refused in a row before a pause
REFUSED_PAUSE = 0.05
MAX_FRAMES_PER_SECOND = 60
MAX_BYTES_PER_SECOND = 4 * MAX_FRAME
HEADER = struct.Struct(">I")
REMOTE_ACTIONS = ("play_pause", "next", "previous", "volume_up", "volume_down", "mute")
REMOTE_PER_SECOND = 10
SEATS_DIR = "/run/systemd/seats"
NOBODY = -1          # logind runs and no session is in front of the computer


def encode(message):
    data = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_FRAME:
        raise ValueError("frame too large")
    return HEADER.pack(len(data)) + data


class FrameDecoder:
    """Incremental decoder; raises ValueError on a malformed or oversized frame."""

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data):
        self.buffer += data
        messages = []
        while len(self.buffer) >= HEADER.size:
            (length,) = HEADER.unpack_from(self.buffer)
            if length > MAX_FRAME:
                raise ValueError("frame too large")
            if len(self.buffer) < HEADER.size + length:
                break
            payload = bytes(self.buffer[HEADER.size:HEADER.size + length])
            del self.buffer[:HEADER.size + length]
            try:
                message = json.loads(payload.decode("utf-8"))
            except (ValueError, RecursionError) as error:
                raise ValueError(f"bad frame: {error}") from None
            if not isinstance(message, dict):
                raise ValueError("bad frame: not an object")
            messages.append(message)
        return messages


def peer_uid(sock):
    try:
        creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
        _pid, uid, _gid = struct.unpack("iII", creds)
        return uid
    except OSError:
        return None


def active_seat_uid(seats_dir=SEATS_DIR, seat="seat0"):
    """uid of the user in front of the computer, NOBODY, or None without logind."""
    return active_seat(seats_dir, seat)[0]


def active_seat(seats_dir=SEATS_DIR, seat="seat0"):
    """(uid, logind session id) in front of the computer; see :func:`active_seat_uid`."""
    try:
        with open(os.path.join(seats_dir, seat), encoding="utf-8") as handle:
            fields = dict(line.strip().partition("=")[::2] for line in handle)
    except OSError:
        return None, ""
    uid = fields.get("ACTIVE_UID", "")
    return int(uid) if uid.isdigit() else NOBODY, fields.get("ACTIVE", "")


def default_authorize(uid, seats_dir=SEATS_DIR):
    if uid is None:
        return False
    active = active_seat_uid(seats_dir)
    if active is not None:
        return uid == active
    return uid == os.getuid() or uid >= 1000


def socket_candidates():
    """Where an agent finds services: the system one and a manual run of this user."""
    paths = [SYSTEM_SOCKET]
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        paths.append(os.path.join(runtime, "big-screen-monitor-display", SOCKET_NAME))
    return paths


# ---------------------------------------------------------------- service side

def _wake_pair():
    """(read end, write end) that ends a wait in select() from another thread."""
    reader, writer = socket.socketpair()
    reader.setblocking(False)
    writer.setblocking(False)
    return reader, writer


def _wake(writer):
    try:
        writer.send(b"\0")
    except OSError:          # full: already awake; closed: nobody waits any more
        pass


class Server:
    """Accepts agents and hands validated messages to ``on_message(uid, message)``;
    ``on_disconnect(uid)`` follows the last connection of a user.

    Runs in its own daemon thread (``start``); nothing here touches the render
    or transport threads, so a misbehaving agent cannot stall a panel.
    """

    def __init__(self, path, on_message, authorize=default_authorize, on_disconnect=None):
        self.path = path
        self.on_message = on_message
        self.on_disconnect = on_disconnect
        self.authorize = authorize
        self.selector = selectors.DefaultSelector()
        self.listener = None
        self.clients = {}
        self.stop_event = threading.Event()
        self.waker = None
        self.thread = None
        self.rejected = 0
        self.refused_run = 0
        self.resume = None                  # when the listener is watched again after a pause
        self.error = None

    @property
    def listening(self):
        return self.thread is not None and self.thread.is_alive()

    def bind(self):
        directory = os.path.dirname(self.path)
        os.makedirs(directory, exist_ok=True)
        try:
            if os.path.exists(self.path) and not os.path.isdir(self.path):
                os.unlink(self.path)
        except OSError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        try:
            listener.bind(self.path)
            # Any local user may connect; the peer uid decides what is used.
            os.chmod(self.path, 0o666)
            listener.listen(LISTEN_QUEUE)
        except OSError:
            listener.close()
            raise
        listener.setblocking(False)
        self.listener = listener
        self.selector.register(listener, selectors.EVENT_READ, "listener")

    def start(self):
        try:
            self.bind()
        except OSError as error:
            self.error = str(error)
            log.warning("media socket unavailable (%s): %s", self.path, error)
            return False
        self.waker = _wake_pair()
        self.selector.register(self.waker[0], selectors.EVENT_READ, "wake")
        self.thread = threading.Thread(target=self._loop, name="media-ipc", daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.stop_event.set()
        if self.thread:
            _wake(self.waker[1])
            self.thread.join(timeout=2.0)
        for sock in list(self.clients):
            self._drop(sock)
        self.selector.close()
        for sock in self.waker or ():
            sock.close()
        if self.listener:
            self.listener.close()
            try:
                os.unlink(self.path)
            except OSError:
                pass

    def _loop(self):
        while not self.stop_event.is_set():
            for key, _mask in self.selector.select(self._until_resume()):
                if key.data == "listener":
                    self._accept()
                elif key.data == "client":
                    self._read(key.fileobj)

    def _pause(self, seconds):
        """Leave new connections in the queue for a while; the clients are still read."""
        self.selector.unregister(self.listener)
        self.resume = time.monotonic() + seconds

    def _until_resume(self):
        if self.resume is None:
            return None
        left = self.resume - time.monotonic()
        if left > 0:
            return left
        self.resume = None
        self.selector.register(self.listener, selectors.EVENT_READ, "listener")
        return None

    def _accept(self):
        try:
            sock, _addr = self.listener.accept()
        except OSError:
            self._pause(0.5)               # out of descriptors: the listener stays readable
            return
        uid = peer_uid(sock)
        allowed = self.authorize(uid)
        if allowed:
            # A session that left the seat must not hold the places of the next one.
            for other, state in list(self.clients.items()):
                if not self.authorize(state["uid"]):
                    self._drop(other)
        if not allowed or len(self.clients) >= MAX_CLIENTS:
            self.rejected += 1
            sock.close()
            self.refused_run += 1
            if self.refused_run == REFUSED_RUN:
                self.refused_run = 0
                self._pause(REFUSED_PAUSE)
            return
        self.refused_run = 0
        sock.setblocking(False)
        self.clients[sock] = {"uid": uid, "decoder": FrameDecoder(), "window": time.monotonic(), "count": 0,
                              "bytes": 0}
        self.selector.register(sock, selectors.EVENT_READ, "client")

    def _read(self, sock):
        state = self.clients.get(sock)
        if state is None:
            return
        try:
            data = sock.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self._drop(sock)
            return
        now = time.monotonic()
        if now - state["window"] >= 1.0:
            state.update(window=now, count=0, bytes=0)
        state["bytes"] += len(data)
        try:
            if state["bytes"] > MAX_BYTES_PER_SECOND:
                raise ValueError("too many bytes per second")
            for message in state["decoder"].feed(data):
                state["count"] += 1
                if state["count"] > MAX_FRAMES_PER_SECOND:
                    raise ValueError("too many frames per second")
                # The seat may have switched users since the connection was made. Closing tells
                # the agent to send everything again when its user is back.
                if not self.authorize(state["uid"]):
                    raise ValueError("no longer the user of the seat")
                self.on_message(state["uid"], message)
        except ValueError as error:
            log.debug("media agent uid %s: %s", state["uid"], error)
            self._drop(sock)
        except Exception:  # noqa: BLE001 - a bad message must never kill the server
            log.exception("media message handler failed")
            self._drop(sock)

    def send(self, uid, message):
        """Send ``message`` to the agents of ``uid``; True when one took it."""
        frame = encode(message)
        sent = False
        for sock, state in list(self.clients.items()):
            if state["uid"] != uid:
                continue
            try:
                sock.send(frame)         # tiny frame on a local socket: never blocks for long
                sent = True
            except (BlockingIOError, OSError):
                continue
        return sent

    def _drop(self, sock):
        state = self.clients.pop(sock, None)
        try:
            self.selector.unregister(sock)
        except (KeyError, ValueError):
            pass
        sock.close()
        last = state and all(other["uid"] != state["uid"] for other in self.clients.values())
        if last and self.on_disconnect:
            try:
                self.on_disconnect(state["uid"])
            except Exception:  # noqa: BLE001 - as in _read
                log.exception("media disconnect handler failed")


# ---------------------------------------------------------------- agent side

class Publisher:
    """Sends the newest snapshot, the covers and the spectrum to every reachable
    service and takes its commands, in one thread that sleeps until a socket, a
    ``publish`` or the next connection attempt wakes it.

    A service that does not take this user closes the connection at once, so
    nothing is sent, and no attempt counts as good, before ``KEPT_AFTER``.
    """

    RETRY = (1.0, 2.0, 5.0, 10.0)
    KEPT_AFTER = 0.5

    def __init__(self, paths=None):
        self.paths = paths or socket_candidates()
        self.lock = threading.Lock()                  # guards pending and latest
        self.pending = collections.deque(maxlen=64)
        self.latest = {}
        self.links = {}                               # path -> {"sock", "decoder", "since", "kept"}
        self.failures = dict.fromkeys(self.paths, 0)
        self.next_try = dict.fromkeys(self.paths, 0.0)
        self.connected = frozenset()                  # paths of the services that kept the connection
        self.on_connect = None
        self.on_command = None                        # callable(action) for commands from the service
        self.command_window = (0.0, 0)
        self.stop_event = threading.Event()
        self.selector = selectors.DefaultSelector()
        self.waker = _wake_pair()
        self.selector.register(self.waker[0], selectors.EVENT_READ, None)
        self.thread = threading.Thread(target=self._loop, name="media-publisher", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        _wake(self.waker[1])
        self.thread.join(timeout=5.0)
        for link in self.links.values():
            link["sock"].close()
        self.selector.close()
        for sock in self.waker:
            sock.close()

    def publish(self, message, coalesce=None):
        """``coalesce`` (e.g. "snapshot") keeps only the newest message of that kind."""
        with self.lock:
            if coalesce:
                self.latest[coalesce] = message
            else:
                self.pending.append(message)
        _wake(self.waker[1])

    def _loop(self):
        while not self.stop_event.is_set():
            self._connect()
            self._settle()
            self._send()
            for key, _mask in self.selector.select(self._until_next()):
                if key.data is None:
                    key.fileobj.recv(4096)
                else:
                    self._receive(key.data)

    def _until_next(self):
        """Seconds to the next connection attempt or trial end; None: only events matter."""
        moments = [self.next_try[path] for path in self.paths if path not in self.links]
        moments += [link["since"] + self.KEPT_AFTER for link in self.links.values() if not link["kept"]]
        return max(0.0, min(moments) - time.monotonic()) if moments else None

    def _connect(self):
        now = time.monotonic()
        for path in self.paths:
            if path in self.links or now < self.next_try[path]:
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
            # Not settimeout: with it a full queue fails at once instead of waiting for a place.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", 2, 0))
            try:
                sock.connect(path)
                sock.settimeout(2.0)
            except OSError as error:
                sock.close()
                self._retry_later(path)
                if error.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                    log.debug("media socket %s: %s", path, error)
                continue
            self.links[path] = {"sock": sock, "decoder": FrameDecoder(), "since": time.monotonic(),
                                "kept": False}
            self.selector.register(sock, selectors.EVENT_READ, path)

    def _settle(self):
        now = time.monotonic()
        for path, link in self.links.items():
            if not link["kept"] and now - link["since"] >= self.KEPT_AFTER:
                link["kept"] = True
                self.failures[path] = 0
                self.connected |= {path}
                if self.on_connect:
                    self.on_connect(path)

    def _send(self):
        kept = [(path, link["sock"]) for path, link in self.links.items() if link["kept"]]
        with self.lock:
            if not kept:
                if not self.links:
                    self.pending.clear()      # everything is sent again at the next connection
                return
            messages = [*self.pending, *self.latest.values()]
            self.pending.clear()
            self.latest.clear()
        frames = []
        for message in messages:
            try:
                frames.append(encode(message))
            except (ValueError, TypeError) as error:
                log.warning("media %s not sent: %s", message.get("type"), error)
        for path, sock in kept:
            try:
                for frame in frames:
                    sock.sendall(frame)
            except OSError:
                self._close(path)

    def _receive(self, path):
        """Commands sent back by the service (touch controls). Only the
        actions of REMOTE_ACTIONS reach ``on_command``."""
        link = self.links[path]
        try:
            data = link["sock"].recv(4096)
            messages = link["decoder"].feed(data)
        except (OSError, ValueError):
            data = b""
        if not data:
            self._close(path)
            return
        for message in messages:
            action = message.get("action")
            if message.get("type") != "command" or action not in REMOTE_ACTIONS:
                continue
            now = time.monotonic()
            start, count = self.command_window
            if now - start >= 1.0:
                start, count = now, 0
            if count >= REMOTE_PER_SECOND:
                continue
            self.command_window = (start, count + 1)
            if self.on_command is not None:
                self.on_command(action)

    def _close(self, path):
        sock = self.links.pop(path)["sock"]
        self.selector.unregister(sock)
        sock.close()
        self.connected -= {path}
        self._retry_later(path)

    def _retry_later(self, path):
        delay = self.RETRY[min(self.failures[path], len(self.RETRY) - 1)]
        self.failures[path] += 1
        self.next_try[path] = time.monotonic() + delay
