"""What the picture on the SmartMonitor is drawn for: the video card it shows, the values
this computer does not measure and the sizes printed as fixed text.

A change in any of them is another picture, which stops the panel for about a minute and
wears its flash, so the picture follows the telemetry only once a change has lasted.
"""

from . import fields

# Seconds for a change, less those against it, before the picture has it. A card that wakes
# for less than the first is not worth the two minutes both pictures stop the panel for.
MEASURED_SETTLE = 300.0
MISSING_SETTLE = 600.0
CARD = "card"


def _identity(card):
    return card.get("pci_slot") or card["path"]


class Settled:
    def __init__(self, state=None):
        """``state``: what :meth:`state` returned for the picture on the panel."""
        state = state or {}
        missing, totals = state.get("missing"), state.get("totals")
        self.missing = sorted(set(missing) & set(fields.UNMEASURED)) if isinstance(missing, list) else None
        self.totals = totals if isinstance(totals, dict) else {}
        self.card = state.get(CARD)
        self._since = {}              # name -> seconds it is the other way, less those it was not
        self._at = None

    def state(self):
        return {"missing": self.missing, "totals": self.totals, CARD: self.card}

    def view(self, stats, now, card=None):
        """``stats`` as the picture shows them, at ``now`` seconds. ``card``: index of the
        video card the theme's settings name."""
        elapsed, self._at = 0.0 if self._at is None else now - self._at, now
        stats, another = self._one_card(stats, elapsed, card)
        absent = set(fields.missing(stats))
        if self.missing is None:
            if stats.get("cpu_power_status") == "warming":
                return stats          # power is a difference between two samples
            self.missing = sorted(absent)
        missing = set(self.missing)
        for name in fields.UNMEASURED:
            if another and name.startswith("gpu_"):
                gone = name in absent
            else:
                gone = self._settle(name, name in absent, name in missing, elapsed)
            (missing.add if gone else missing.discard)(name)
        self.missing = sorted(missing)
        gpus = list(stats.get("gpus") or [])
        index = stats.get("active_gpu_idx", 0)
        if index < len(gpus):
            gpus[index] = dict(gpus[index], mem_total_mb=self._total("gpu_mem", gpus[index].get("mem_total_mb")))
        return dict(stats, gpus=gpus, swap_total_mb=self._total("swap_used", stats.get("swap_total_mb")),
                    disk_total_gb=self._total("disk_used", stats.get("disk_total_gb")))

    def _one_card(self, stats, elapsed, wanted):
        """``stats`` with only the card of the picture, and whether it is another one."""
        gpus = stats.get("gpus") or []
        cards = [gpu for gpu in gpus if gpu.get("path")]
        if not cards:
            return stats, False
        shown = next((gpu for gpu in cards if _identity(gpu) == self.card), None)
        if wanted is not None and wanted < len(gpus) and gpus[wanted].get("path"):
            best = gpus[wanted]
            another = best is not shown
        else:
            best = max(cards, key=lambda gpu: (bool(gpu.get("usage_known")), gpu.get("mem_total_mb") or 0))
            another = shown is None or self._settle(
                CARD, bool(best.get("usage_known") and not shown.get("usage_known")), False, elapsed)
        if another:
            shown, self.card = best, _identity(best)
            self.totals = {name: total for name, total in self.totals.items() if name != "gpu_mem"}
            self._since = {name: seconds for name, seconds in self._since.items()
                           if name != CARD and not name.startswith("gpu_")}
        return dict(stats, active_gpu_idx=gpus.index(shown),
                    gpus=[gpu if gpu is shown else dict(gpu, path=None) for gpu in gpus]), another

    def _settle(self, name, absent, gone, elapsed):
        """Whether ``name`` counts as missing, ``gone`` being the answer until now."""
        seconds = max(0.0, self._since.get(name, 0.0) + (elapsed if absent != gone else -elapsed))
        if seconds >= (MEASURED_SETTLE if gone else MISSING_SETTLE):
            seconds, gone = 0.0, absent
        self._since[name] = seconds
        return gone

    def _total(self, name, total):
        """The size the picture prints: the last one read while its value is only away for a while."""
        if name in self.missing:
            return 0
        if total:
            self.totals = {**self.totals, name: total}
        return total or self.totals.get(name, total)
