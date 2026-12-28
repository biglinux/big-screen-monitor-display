"""The SmartMonitor HID panel in the configuration window.

The panel shows a flashed adaptation of the selected theme (see
bsmd.displays.smartmonitor.capture), so its card and live preview show that
adaptation, decoded from the same compiled picture the service sends, with
the service's last values when it is running.
"""

from bsmd.displays.smartmonitor import layout

PROFILE = "smartmonitor_hid"
PREVIEW_SIZE = layout.SIZE


def is_panel(status=None, own=None, candidate=None):
    ids = [((status or {}).get("source") or {}).get("profile"), (own or {}).get("profile")]
    if candidate is not None and getattr(candidate, "best", None):
        ids.append(candidate.best.profile.id)
    return PROFILE in ids


def metrics_of(status):
    status = status or {}
    if status.get("state") not in ("healthy", "degraded"):
        return {}
    return status.get("metrics") or {}


def face_renderer(window, display_id):
    """Preview callable for a SmartMonitor display, or None for other displays."""
    status = window.display_status(display_id)
    if not is_panel(status):
        return None

    def draw():
        current = window.display_status(display_id) or status
        return layout.preview(window.shown_values(display_id), metrics_of(current))
    return draw


def thumbnail_work(effective, status):
    snapshot, metrics = dict(effective), metrics_of(status)
    return lambda: layout.preview(snapshot, metrics)
