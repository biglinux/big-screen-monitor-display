"""Small choices of the person using the programs (window style, last display of a
tray), one JSON object per file in ``$XDG_CONFIG_HOME/big-screen-monitor-display``."""

import json
import logging
import os

from .settings import atomic_write_json

log = logging.getLogger("bsmd.userstate")


def path(name):
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "big-screen-monitor-display", name)


def load(name):
    """The object saved in ``name``; empty when there is none or it cannot be used."""
    try:
        with open(path(name), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        log.warning("could not read %s: %s", path(name), error)
        return {}
    return data if isinstance(data, dict) else {}


def save(name, data):
    """Replace ``name``; the error of a failed save, or None."""
    try:
        atomic_write_json(path(name), data)
    except OSError as error:
        log.warning("could not save %s: %s", path(name), error)
        return error
    return None
