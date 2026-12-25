"""Names of the states and connections of a display, the same on every page."""

from bsmd.i18n import N_, _

STATE_TEXT = {"healthy": N_("Working"), "degraded": N_("Transient errors"), "recovering": N_("Reconnecting"),
              "disconnected": N_("Not connected"), "retrying": N_("Retrying"), "failed": N_("Not responding"),
              "starting": N_("Starting"), "stopped": N_("Stopped")}
STATE_KIND = {"healthy": "success", "degraded": "warning", "recovering": "warning", "retrying": "warning",
              "starting": "accent", "failed": "error", "disconnected": "error", "stopped": "error"}
TRANSPORT = {"usb": N_("USB"), "hid": N_("USB HID"), "serial": N_("USB serial"), "memory": N_("Simulated"),
             "android": N_("Android")}


def preview_badge(status):
    """Mark of a preview that is not what the display shows now, or None."""
    state = (status or {}).get("state")
    if not status or state == "disconnected":
        return _("Not connected · preview")
    if status.get("attention") == "replug" or state in ("failed", "retrying"):
        return _("Not responding · preview")
    return None
