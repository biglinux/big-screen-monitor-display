"""The computer the picture on the SmartMonitor is drawn for: its video card, its names
and sizes, printed as fixed text, and the values it lacks, drawn as dashes.

Another picture stops the panel for about a minute and wears its flash. The picture is
drawn from what :class:`Settled` holds and not from the telemetry, so what the telemetry
does reaches it in one place, :meth:`Settled.view`, at most once in ``EVERY`` seconds
(``UNDRAWN`` after a change that left the picture as it was).
"""

import time

from ... import telemetry
from . import fields

SETTLE = 300.0                  # seconds for a change, less those against it, before the picture has it
EVERY = 24 * 3600.0
UNDRAWN = 3600.0                # each change costs a capture, a few seconds of processor
AHEAD = 3600.0                  # seconds a clock that starts in the past has to be corrected by the network
FIXED = ("hostname", "kernel", "cpu_model", "cpu_cores", "ram_total_mb", "swap_total_mb", "disk_total_gb")
CARD = ("name", "mem_total_mb", "video_engine")       # of the card, beside its id


def _identity(card):
    return card.get("pci_slot") or card["path"]


def _readable(held, theme):
    """Whether ``held``, out of the state file, is for ``theme`` and has all that is read from it."""
    if not isinstance(held, dict) or held.get("theme") != theme:
        return False
    card = held.get("card") or {"id": "", **dict.fromkeys(CARD)}
    return isinstance(card, dict) and held.keys() >= {"named", "missing", "card", "left", *FIXED} and \
        card.keys() >= {"id", *CARD}


class Settled:
    def __init__(self, state, theme):
        """``state``: what :meth:`state` returned for the picture on the panel. Another
        ``theme`` is a new start: only then a value can be found missing again."""
        held, changed = state.get("held"), state.get("changed")
        self.theme = theme
        self.held = held if _readable(held, theme) else None
        self.changed = changed if isinstance(changed, (int, float)) else 0.0
        self._target = None           # the card the picture should show
        self._seen = set()            # values it had since the last picture
        self._stood = 0.0
        self._at = None
        self._ahead_since = None      # since when ``changed`` is ahead of the clock

    def state(self):
        return {"held": self.held, "changed": self.changed}

    def view(self, stats, named, now):
        """``stats`` as the picture shows them, at ``now`` seconds. ``named``: index of the
        video card the theme's settings name."""
        elapsed, self._at = 0.0 if self._at is None else now - self._at, now
        held = self.held
        gpus = stats.get("gpus") or []
        card = self._card(gpus, named)
        found = self._found(stats, card, named)
        if held is None or held["named"] != named:           # the person's change, uploaded anyway
            self.held = found
            return self._drawn(stats, found, card)
        target = found["card"] and found["card"]["id"]
        if target != self._target:
            self._target, self._seen = target, set()
        self._seen |= fields.UNMEASURED.keys() - set(found["missing"])
        changed = (target != (held["card"] and held["card"]["id"]) or found["missing"] != held["missing"] or
                   fields.hardware(self._drawn(stats, found, card)) != fields.hardware(self._drawn(stats, held, None)))
        self._stood = min(SETTLE, max(0.0, self._stood + (elapsed if changed else -elapsed)))
        wall = time.time()
        if self.changed <= wall:
            self._ahead_since = None
        elif self._ahead_since is None:
            self._ahead_since = now
        elif now - self._ahead_since >= AHEAD:            # the clock was wrong then: EVERY from here
            self.changed, self._ahead_since = wall, None
        if changed and self._stood >= SETTLE and wall - self.changed >= EVERY:
            self.held = dict(found, missing=sorted(set(found["missing"]) - self._seen))
            self.changed, self._stood, self._seen = wall, 0.0, set()
        shown = self.held["card"] and self.held["card"]["id"]
        return self._drawn(stats, self.held,
                           next((gpu for gpu in gpus if gpu.get("path") and _identity(gpu) == shown), None))

    def undrawn(self):
        """The last change left the picture as it was: nothing was sent for it."""
        self.changed -= EVERY - UNDRAWN

    def _card(self, gpus, named):
        """The card the picture should show, of ``gpus``: the one it shows while that one
        answers. None when it is gone and no other takes its place."""
        if named is not None and named < len(gpus) and gpus[named].get("path"):
            return gpus[named]
        held = self.held or {"card": None, "left": ()}
        cards = {_identity(gpu): gpu for gpu in gpus if gpu.get("path")}
        shown = cards.pop(held["card"] and held["card"]["id"], None)
        left = held["left"] if shown else ()                 # without the shown one there are no turns to take
        best = max((gpu for name, gpu in cards.items() if name not in left), default=None,
                   key=lambda gpu: (bool(gpu.get("usage_known")), gpu.get("mem_total_mb") or 0))
        if best is None or (shown and (shown.get("usage_known") or not best.get("usage_known"))):
            return shown
        return best

    def _found(self, stats, card, named):
        """What a picture drawn now would hold. A value the held one has stays, and so does
        a size or a name the telemetry lost."""
        held = self.held or {"card": None, "left": [], "missing": sorted(fields.UNMEASURED)}
        old = held["card"]
        other = card is not None and (old is None or _identity(card) != old["id"])
        absent = set(fields.missing(dict(stats, gpus=[card or telemetry._empty_gpu()], active_gpu_idx=0)))
        missing = {name for name in absent if name in held["missing"] or (other and name.startswith("gpu_"))}
        found = {"theme": self.theme, "named": named, "missing": sorted(missing), "card": old, "left": held["left"],
                 **{name: stats.get(name) or held.get(name) for name in FIXED}}
        if card is not None:
            found["card"] = {"id": _identity(card), "name": card.get("name", ""),
                             "mem_total_mb": card.get("mem_total_mb") or (0 if other else old["mem_total_mb"]),
                             "video_engine": card.get("video_engine") or (None if other else old["video_engine"])}
            found["left"] = [name for name in held["left"] if name != _identity(card)]
        if other and named is None and any(gpu.get("path") and old and _identity(gpu) == old["id"]
                                           for gpu in stats.get("gpus") or []):
            found["left"] = [*found["left"], old["id"]]       # it slept: not taken again, or the two take turns
        return found

    @staticmethod
    def _drawn(stats, held, card):
        """``stats`` with what ``held`` has: only its card, where the settings name it.
        ``card``: that card in the telemetry, None when it is gone."""
        shown = telemetry._empty_gpu()
        if held["card"]:
            shown = {**shown, "path": held["card"]["id"], **(card or {}),
                     **{name: held["card"][name] for name in CARD}}
        index = held["named"] or 0
        return dict(stats, **{name: held[name] for name in FIXED}, active_gpu_idx=index,
                    gpus=[telemetry._empty_gpu() for _ in range(index)] + [shown])
