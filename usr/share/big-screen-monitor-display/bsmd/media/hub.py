"""Media state as seen by the renderers.

The service owns one :class:`MediaHub`, fed by :class:`bsmd.media.ipc.Server`;
every display reads the same hub (no D-Bus connection per display or per
frame). The configuration window owns a local hub fed in-process by its own
media core, so the preview shows the real music too.

``view()`` returns a :class:`MediaState`: an immutable-ish snapshot with the
players, the system volume, art lookup and the optional spectrum.
"""

import collections
import os
import threading
import time

from PIL import Image

from . import ipc, model

STALE_AFTER = 20.0          # the agent sends a heartbeat every 5 s
SPECTRUM_STALE = 1.0
PRESENCE_STALE = 45.0       # while the computer is idle the agent says so every 15 s
ART_CACHE = 2 * model.MAX_PLAYERS      # per user: the covers on screen and those of the next snapshot


class MediaState:
    def __init__(self, snapshot=None, arts=None, spectrum=None, connected=False, stale=False, uid=None,
                 demo=False, owner=None):
        self.snapshot = snapshot
        self._arts = arts or {}
        self.spectrum = spectrum
        self.connected = connected          # an agent has sent fresh data
        self.stale = stale                  # it stopped talking (logout, crash)
        self.uid = uid                      # whose snapshot this is
        self.owner = owner                  # whose music may be shown, with or without an agent; None: unknown
        self.demo = demo

    @property
    def players(self):
        return self.snapshot["players"] if self.snapshot and not self.stale else []

    @property
    def volume(self):
        if self.snapshot and not self.stale:
            return self.snapshot["volume"]
        return model.clean_volume({})

    @property
    def agent(self):
        return self.snapshot["agent"] if self.snapshot else model.clean_agent({})

    def art(self, art_id):
        return self._arts.get(art_id) if art_id else None

    def spectrum_bands(self, now=None):
        now = time.monotonic() if now is None else now
        if not self.spectrum or now - self.spectrum["mono"] > SPECTRUM_STALE:
            return None
        return self.spectrum["bands"]


class MediaHub:
    def __init__(self, socket_path=None, on_change=None, clock=time.monotonic, on_presence=None):
        self.socket_path = socket_path
        self.on_change = on_change
        self.on_presence = on_presence
        self.presences = {}             # uid -> model.clean_presence, the last one sent
        self.clock = clock
        self.lock = threading.Lock()
        self.states = {}                # uid -> see _state
        self.server = None
        self.messages = 0
        self.invalid = 0
        self._cmd_window = (clock(), 0)

    # ------------------------------------------------------------ service socket
    def start(self):
        if not self.socket_path:
            return False
        self.server = ipc.Server(self.socket_path, self.on_message, on_disconnect=self._disconnected)
        return self.server.start()

    def stop(self):
        if self.server:
            self.server.stop()
            self.server = None

    # ------------------------------------------------------------ input
    def _state(self, uid):
        """What the agent of ``uid``, who is talking, has sent."""
        state = self.states.setdefault(uid, {"snapshot": None, "received": 0.0, "spectrum": None,
                                             "arts": collections.OrderedDict()})
        state["left"] = False           # the agent closed its last connection
        return state

    def on_message(self, uid, message):
        kind = message.get("type")
        now = self.clock()
        if kind == "snapshot":
            snapshot = model.clean_snapshot(message)
            if snapshot is None:
                self.invalid += 1
                return
            with self.lock:
                state = self._state(uid)
                old = state["snapshot"]
                state["snapshot"] = snapshot
                state["received"] = now
                self.messages += 1
            if self.on_change and _significant(old, snapshot):
                self.on_change()
        elif kind == "art":
            art = model.clean_art(message)
            if art is None:
                self.invalid += 1
                return
            art_id, width, height, raw = art
            image = Image.frombytes("RGB", (width, height), raw)
            with self.lock:
                self._keep_cover(uid, art_id, image)
            if self.on_change:
                self.on_change()
        elif kind == "spectrum":
            spectrum = model.clean_spectrum(message)
            if spectrum is None:
                return
            with self.lock:
                state = self._state(uid)
                state["spectrum"] = spectrum
                state["received"] = max(state["received"], now)
        elif kind == "presence":
            presence = model.clean_presence(message, now)
            with self.lock:
                old = self.presences.get(uid)
                if presence is None or (old is not None and presence["sent"] <= old["sent"]):
                    self.invalid += 1
                    return
                self.presences[uid] = presence
            if self.on_presence:
                self.on_presence()
        else:
            self.invalid += 1

    def _keep_cover(self, uid, art_id, image):
        state = self._state(uid)
        arts = state["arts"]
        arts[art_id] = image
        arts.move_to_end(art_id)
        # The agent sends a cover once while its snapshots name it: that one is never dropped.
        named = {player["art"] for player in state["snapshot"]["players"]} if state["snapshot"] else set()
        for old in [other for other in arts if other not in named][:max(0, len(arts) - ART_CACHE)]:
            del arts[old]
        for other in self.states.values():
            if other["left"]:                # sends everything again when it returns
                other["arts"].clear()

    def _disconnected(self, uid):
        with self.lock:
            state = self.states.get(uid)
            if state:
                state["left"] = True
                state["received"] = min(state["received"], self.clock() - STALE_AFTER - 1)
            told = self.presences.pop(uid, None)
        if told and self.on_presence:
            self.on_presence()
        if self.on_change:
            self.on_change()

    # ------------------------------------------------------------ commands
    def command(self, action, value=0.0):
        """Forward a touch control to the agent of the session being shown."""
        if action not in ipc.REMOTE_ACTIONS or self.server is None:
            return False
        now = self.clock()
        window = self._cmd_window
        if now - window[0] >= 1.0:
            window = (now, 0)
        if window[1] >= ipc.REMOTE_PER_SECOND:
            return False
        self._cmd_window = (window[0], window[1] + 1)
        with self.lock:
            uid = self._owner()
            if uid not in self.states:
                return False
        return self.server.send(uid, {"type": "command", "v": 1, "action": action})

    # ------------------------------------------------------------ output
    def _owner(self):
        """The user to show: whoever is in front of the computer (or ipc.NOBODY), and
        nobody else. The in-process hub holds only its own user, and without logind the
        seat is unknown: there the newest state is used."""
        active = ipc.active_seat_uid()       # a small file on tmpfs, read at every view
        if active in self.states or (active is not None and self.socket_path):
            return active
        return max(self.states, key=lambda uid: self.states[uid]["received"], default=None)

    def view(self):
        with self.lock:
            uid = self._owner()
            state = self.states.get(uid)
            if state is None:
                return MediaState(owner=uid)
            stale = self.clock() - state["received"] > STALE_AFTER
            return MediaState(state["snapshot"], dict(state["arts"]), state["spectrum"], connected=not stale,
                              stale=stale, uid=uid, owner=uid)

    def presence(self):
        """What the agent in front of the computer says of its use; None when nobody does. An
        agent that belongs to another session of the same person does not know."""
        uid, session = ipc.active_seat()
        with self.lock:
            if uid is None:
                uid = max(self.presences, key=lambda one: self.presences[one]["sent"], default=None)
            told = self.presences.get(uid)
        return told if told and (not told["session"] or not session or told["session"] == session) else None

    def idle_since(self):
        """Moment of the last use of the computer; None while it is used or when it is not known."""
        told = self.presence()
        if told is None or told["since"] is None or self.clock() - told["sent"] > PRESENCE_STALE:
            return None
        return told["since"]

    def presence_status(self):
        told = self.presence()
        return {"source": told["source"] if told else "none", "reason": told["reason"] if told else "no_agent",
                "idle": self.idle_since() is not None}

    def status(self):
        view = self.view()
        server = self.server
        return {
            "socket": self.socket_path,
            "listening": bool(server and server.listening),
            "socket_error": server.error if server else None,
            "agents": len(server.clients) if server else 0,
            "rejected": server.rejected if server else 0,
            "connected": view.connected,
            "uid": view.uid,
            "players": [{"bus": p["bus"], "identity": p["identity"], "status": p["status"]} for p in view.players],
            "volume_backend": view.volume.get("backend"),
            "messages": self.messages,
            "invalid": self.invalid,
        }


def _significant(old, new):
    """Changes that deserve an immediate redraw (not the periodic heartbeat)."""
    if old is None:
        return True
    def key(snapshot):
        return ([(p["bus"], p["status"], p["title"], p["artist"], p["art"], p["position_us"] // 1_000_000
                  if p["position_us"] is not None else None, p["length_us"], p["can"]["next"],
                  p["shuffle"], p["loop"]) for p in snapshot["players"]],
                snapshot["active"], snapshot["volume"]["percent"], snapshot["volume"]["muted"],
                snapshot["volume"]["output"])
    return key(old) != key(new)


# ---------------------------------------------------------------- in-process hub (configuration window)

_LOCAL = None


def set_local(hub):
    global _LOCAL
    _LOCAL = hub


def local():
    return _LOCAL


def local_uid():
    return os.getuid()
