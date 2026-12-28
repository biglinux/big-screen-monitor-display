"""bsm-usb-guard: SmartMonitor panels parked before sleep (fake sysfs)."""

import fcntl
import importlib.machinery
import importlib.util
import os
import signal
import subprocess
import sys
import threading
import time
import tty
import types

import pytest

from bsmd.displays.smartmonitor import protocol

GUARD = os.path.join(os.path.dirname(__file__), "..", "usr", "lib", "big-screen-monitor-display", "bsm-usb-guard")


@pytest.fixture
def guard(tmp_path, monkeypatch):
    loader = importlib.machinery.SourceFileLoader("bsm_usb_guard", GUARD)
    spec = importlib.util.spec_from_loader("bsm_usb_guard", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "SYSFS", str(tmp_path))
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    handlers = {number: signal.getsignal(number) for number in (signal.SIGALRM, signal.SIGTERM)}
    yield module
    for number, handler in handlers.items():
        signal.signal(number, handler)


def device(root, name, vendor, product, authorized="1"):
    path = root / name
    path.mkdir()
    for attr, value in (("idVendor", vendor), ("idProduct", product), ("authorized", authorized),
                        ("busnum", "1"), ("devnum", "7")):
        (path / attr).write_text(value + "\n")
    return path


def test_only_smartmonitor_panels_are_considered(guard, tmp_path):
    device(tmp_path, "1-2", "0483", "0065")
    device(tmp_path, "1-3", "0483", "5750")          # another STMicro device
    device(tmp_path, "5-1.1", "320f", "5000")
    (tmp_path / "1-2:1.0").mkdir()                    # interfaces and root hubs are not devices
    device(tmp_path, "usb1", "1d6b", "0002")
    assert guard.panels() == ["1-2"]


def test_unpark_authorizes_parked_panels_only(guard, tmp_path):
    parked = device(tmp_path, "1-2", "0483", "0065", authorized="0")
    other = device(tmp_path, "1-3", "046d", "0825", authorized="0")
    assert guard.main(["unpark"]) == 0
    assert (parked / "authorized").read_text() == "1"
    assert (other / "authorized").read_text().strip() == "0"     # never another device


def test_restarts_are_not_handled_here(guard):
    assert guard.main(["stop"]) == 2 and guard.main(["start"]) == 2       # only sleep / wake


def test_sleep_without_a_panel_touches_nothing(guard, tmp_path, monkeypatch):
    device(tmp_path, "5-1.1", "320f", "5000")
    monkeypatch.setattr(guard.subprocess, "run", lambda *a, **k: pytest.fail("no service stop without a panel"))
    monkeypatch.setattr(guard, "park_all", lambda: pytest.fail("nothing to park"))
    assert guard.main(["sleep"]) == 0


def test_a_panel_already_parked_is_left_alone(guard, tmp_path):
    device(tmp_path, "1-2", "0483", "0065", authorized="0")
    assert guard.park("1-2", protocol=None) is True


def test_unknown_verbs_and_non_root_are_refused(guard, monkeypatch):
    assert guard.main(["rm", "-rf"]) == 2
    monkeypatch.setattr(guard.os, "geteuid", lambda: 1000)
    assert guard.main(["park"]) == 2


class Firmware:
    """A panel on a pseudo-terminal: acknowledges the upload mode and restarts after the empty block."""

    def __init__(self, path, hub, acknowledges=True, restarts=True):
        self.path, self.hub, self.acknowledges, self.restarts = path, hub, acknowledges, restarts
        self.master, slave = os.openpty()
        tty.setraw(slave)
        self.node, self.slave = os.ttyname(slave), slave
        self.default_during_restart = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        buffer = b""
        try:
            while True:
                buffer += os.read(self.master, 4096)
                while len(buffer) >= 65:
                    report, buffer = buffer[:65], buffer[65:]
                    if report[1:].startswith(b"ymodem\0") and self.acknowledges:
                        os.write(self.master, b"\x06\x43")
                    elif report[1:4] == b"\x01\x00\xff":             # SOH, block 0: the upload ends
                        self.default_during_restart = self.hub.read_text().strip()
                        if not self.restarts:
                            continue
                        (self.path / "authorized").write_text(self.default_during_restart)
                        (self.path / "devnum").write_text("8\n")
        except OSError:
            return

    def close(self):
        os.close(self.slave)
        os.close(self.master)


@pytest.fixture
def panel(guard, tmp_path, monkeypatch):
    made = []

    def plug(**options):
        path = device(tmp_path, "1-2", "0483", "0065")
        root = tmp_path / "usb1"
        root.mkdir()
        (root / "authorized_default").write_text("1\n")
        firmware = Firmware(path, root / "authorized_default", **options)
        monkeypatch.setattr(guard, "hidraw", lambda usb_path: firmware.node)
        made.append(firmware)
        return firmware

    yield plug
    for firmware in made:
        firmware.close()


def test_parked_panel_comes_back_unconfigured(guard, panel):
    firmware = panel()
    assert guard.park("1-2", protocol) is True
    assert firmware.default_during_restart == "0"
    assert firmware.hub.read_text().strip() == "1"        # other devices are configured again


def test_panel_that_refuses_the_upload_mode_is_left_alone(guard, panel):
    firmware = panel(acknowledges=False)
    assert guard.park("1-2", protocol) is False
    assert (firmware.path / "authorized").read_text().strip() == "1"
    assert firmware.hub.read_text().strip() == "1"


def test_panel_in_use_is_not_touched(guard, panel):
    firmware = panel()
    with open(firmware.node, "rb", buffering=0) as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        assert guard.park("1-2", protocol) is False
    assert firmware.default_during_restart is None


def test_wake_starts_the_service_only_when_sleep_stopped_it(guard, tmp_path, monkeypatch):
    device(tmp_path, "1-2", "0483", "0065")
    calls = []
    monkeypatch.setattr(guard, "RESTART_MARK", str(tmp_path / "mark"))
    monkeypatch.setattr(guard, "service_active", lambda: True)
    monkeypatch.setattr(guard, "park_all", lambda: None)
    monkeypatch.setattr(guard.subprocess, "run", lambda argv, **_kw: calls.append(argv[1]))
    assert guard.main(["wake"]) == 0 and calls == []
    guard.main(["sleep"])
    guard.main(["wake"])
    guard.main(["wake"])                                  # systemd may run it again: nothing left to do
    assert calls == ["stop", "start"]


def test_slow_panel_does_not_use_up_the_time_of_the_unit(guard, panel, monkeypatch):
    """Past the unit's limit systemd would run "wake" before the computer sleeps, and nothing after it."""
    firmware = panel(restarts=False)
    monkeypatch.setattr(guard, "SLEEP_LIMIT", 2.5)
    monkeypatch.setattr(guard, "APP_DIR", os.path.join(os.path.dirname(GUARD), "..", "..", "share",
                                                       "big-screen-monitor-display"))
    monkeypatch.setattr(guard, "service_active", lambda: False)
    started = time.monotonic()
    assert guard.main(["sleep"]) == 0
    assert time.monotonic() - started < 6
    assert firmware.default_during_restart == "0" and firmware.hub.read_text().strip() == "1"


@pytest.mark.parametrize("number", [signal.SIGALRM, signal.SIGTERM])
def test_signal_at_any_line_of_park_restores_the_bus(guard, tmp_path, monkeypatch, number):
    """Guards: recovery: with authorized_default left at 0 the computer accepts no USB device until a restart."""
    path = device(tmp_path, "1-2", "0483", "0065")
    hub = tmp_path / "usb1" / "authorized_default"
    hub.parent.mkdir()
    monkeypatch.setattr(guard, "acks", lambda _fd, _timeout: [b"\x06\x43"])

    def restarted(_seconds):
        if hub.read_text() == "0":
            (path / "devnum").write_text("8")
            (path / "authorized").write_text("0")

    monkeypatch.setattr(guard, "time", types.SimpleNamespace(sleep=restarted, monotonic=time.monotonic))
    restart_reached = False

    def park(interrupted_line):
        """True when the signal was sent, before the given line run inside the guard."""
        lines = 0

        def trace(frame, event, _arg):
            nonlocal lines, restart_reached
            if frame.f_code.co_filename != guard.__file__ or frame.f_code.co_name in ("read", "write"):
                return None                    # interrupted between open and with, a file would stay open
            if event == "line":
                lines += 1
                if lines == interrupted_line:
                    restart_reached = restart_reached or hub.read_text() == "0"
                    signal.raise_signal(number)
            return trace

        signal.signal(number, guard.end_once(guard.OutOfTime("now")))
        hub.write_text("1")
        node = tmp_path / f"node-{interrupted_line}"      # its own: an interrupted run may leave one locked
        node.write_text("")
        monkeypatch.setattr(guard, "hidraw", lambda _path: str(node))
        (path / "devnum").write_text("7")
        (path / "authorized").write_text("1")
        previous = sys.gettrace()
        sys.settrace(trace)
        try:
            guard.park("1-2", protocol)
        except guard.OutOfTime:
            pass
        finally:
            sys.settrace(previous)
        return lines >= interrupted_line

    line = 1
    while park(line):
        assert hub.read_text() == "1", line
        line += 1
    assert restart_reached
    assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == set()


def test_failed_preparation_still_lets_wake_run_after_the_sleep(guard, tmp_path, monkeypatch):
    device(tmp_path, "1-2", "0483", "0065")
    calls = []

    def systemctl(argv, **_kwargs):
        calls.append(argv[1])
        if argv[1] == "stop":
            raise subprocess.TimeoutExpired(argv, 30)

    monkeypatch.setattr(guard, "RESTART_MARK", str(tmp_path / "mark"))
    monkeypatch.setattr(guard, "service_active", lambda: True)
    monkeypatch.setattr(guard.subprocess, "run", systemctl)
    assert guard.main(["sleep"]) == 0
    assert guard.main(["wake"]) == 0
    assert calls == ["stop", "start"]


def test_sleep_ends_before_the_unit_gives_up(guard):
    with open(os.path.join(os.path.dirname(GUARD), "..", "systemd", "system",
                           "big-screen-monitor-display-sleep.service"), encoding="utf-8") as handle:
        limit = next(int(line.partition("=")[2]) for line in handle if line.startswith("TimeoutSec="))
    assert guard.SLEEP_LIMIT <= limit - 5


def test_interrupted_park_restores_the_bus(tmp_path):
    """systemd's timeout is a SIGTERM: the bus must not stay refusing new devices."""
    hub = tmp_path / "authorized_default"
    hub.write_text("1")
    code = (
        "import os, runpy, time\n"
        f"hub = {str(hub)!r}\n"
        "os.geteuid = lambda: 1000\n"          # the module's own main stops at once
        "try:\n"
        f"    runpy.run_path({GUARD!r}, run_name='__main__')\n"
        "except SystemExit:\n"
        "    pass\n"
        "try:\n"
        "    open(hub, 'w').write('0'); print('parking', flush=True); time.sleep(20)\n"
        "finally:\n"
        "    open(hub, 'w').write('1')\n")
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                             stderr=subprocess.DEVNULL)
    assert child.stdout.readline() == "parking\n"
    child.terminate()
    assert child.wait(10) == 1
    child.stdout.close()
    assert hub.read_text() == "1"


def test_unit_wakes_the_panel_even_after_a_failed_start():
    """Guards: recovery. ExecStop would be skipped when ExecStart failed, and the panel would stay parked."""
    unit = os.path.join(os.path.dirname(GUARD), "..", "systemd", "system")
    with open(os.path.join(unit, "big-screen-monitor-display-sleep.service"), encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    guard_path = "/usr/lib/big-screen-monitor-display/bsm-usb-guard"
    assert f"ExecStart={guard_path} sleep" in lines and f"ExecStopPost={guard_path} wake" in lines
