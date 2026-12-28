"""'Diagnose my display' checks, on a fake sysfs tree."""

import json

import pytest

from bsmd import diagnostics, i18n


def usb_device(root, name, vendor, product, hidraw=None):
    path = root / name
    path.mkdir(parents=True)
    for attr, value in (("idVendor", vendor), ("idProduct", product), ("busnum", "1"), ("devnum", "7")):
        (path / attr).write_text(value + "\n")
    if hidraw:
        (path / f"{name}:1.0" / "0003:0483:0065.0001" / "hidraw" / hidraw).mkdir(parents=True)


@pytest.mark.parametrize("vendor,product,hidraw,node", [
    ("0483", "0065", "hidraw3", "/dev/hidraw3"),               # SmartMonitor: only hidraw is granted
    ("3633", "0008", "hidraw4", "/dev/hidraw4"),               # DeepCool cooler over HID
    ("1908", "0102", None, "/dev/bus/usb/001/007"),            # libusb panel
])
def test_permissions_are_checked_on_the_granted_node(tmp_path, monkeypatch, vendor, product, hidraw, node):
    usb_device(tmp_path, "1-2", vendor, product, hidraw)
    devices = diagnostics.find_usb_devices(str(tmp_path))
    monkeypatch.setattr(diagnostics, "find_usb_devices", lambda: devices)
    monkeypatch.setattr(diagnostics, "systemctl_query", lambda *args: "active")
    access = {node: ((0o660, diagnostics.SERVICE_GROUP), None)}
    monkeypatch.setattr(diagnostics, "_node_access", lambda path: access.get(path, ((0o664, "root"), None)))
    checks = {check["id"]: check for check in diagnostics.run_checks(str(tmp_path / "status.json"))["checks"]}
    assert checks["device_permissions"]["ok"], checks["device_permissions"]["detail"]


def test_states_are_told_in_words(tmp_path, monkeypatch):
    status = {"state": "healthy", "device": {"model": "AK620 DIGITAL PRO", "width": 0, "height": 0},
              "displays": []}
    (tmp_path / "status.json").write_text(json.dumps(status))
    monkeypatch.setattr(diagnostics, "find_usb_devices", lambda: [
        {"name": "AK620", "id": "3633:0012", "confidence": "confirmed", "hidraw": None, "tty": None, "node": None}])
    monkeypatch.setattr(diagnostics, "systemctl_query", lambda verb, *_args: {
        "is-active": "inactive", "is-enabled": "not-found"}.get(verb, ""))
    i18n.set_language("en")
    try:
        checks = {c["id"]: c["detail"] for c in diagnostics.run_checks(str(tmp_path / "status.json"))["checks"]}
    finally:
        i18n.set_language("auto")
    assert checks["service_active"] == "State: Stopped" and checks["service_enabled"] == "State: Not installed"
    assert checks["device_present"] == "AK620 (3633:0012, Confirmed)"
    assert checks["status"].endswith("state: Working")
    assert checks["link"] == "Working normally (AK620 DIGITAL PRO)."


@pytest.mark.parametrize("wait,fix", [(1500, "reconnect"), (None, "recover")])
def test_the_fix_ends_the_wait_of_a_picture(tmp_path, monkeypatch, wait, fix):
    monkeypatch.setattr(diagnostics, "find_usb_devices", lambda: [])
    monkeypatch.setattr(diagnostics, "systemctl_query", lambda *args: "active")
    displays = [{"id": "usb-ok", "state": "healthy", "upload_retry_s": None},
                {"id": "usb-waits", "state": "degraded", "upload_retry_s": wait}]
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"state": "degraded", "upload_retry_s": wait, "displays": displays}))
    checks = {check["id"]: check for check in diagnostics.run_checks(str(path))["checks"]}
    assert checks["display:usb-ok"]["fix"] is None
    for name in ("link", "display:usb-waits"):
        assert (checks[name]["fix"], checks[name]["display"]) == (fix, "usb-waits" if wait else None)
