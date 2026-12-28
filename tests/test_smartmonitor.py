"""SmartMonitor 3.5" HID panel (0483:0065): wire format, theme compiler,
dashboard layout and the driver's flash + live-values flow against a fake panel
that answers YMODEM like the firmware."""

import contextlib
import copy
import datetime
import itertools
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import smartmonitor_readouts
from PIL import ImageChops
from bsmd import runtime, settings, telemetry
from bsmd.displays import discovery, registry
from bsmd.displays.base import DISCONNECTED, TELEMETRY, DisplayError
from bsmd.displays.smartmonitor import driver as sm_driver
from bsmd.displays.smartmonitor import capture, fields, imgdat, layout, protocol, settled
from bsmd.kojiro import data as kojiro_data
from bsmd.kojiro import model as kojiro_model

# ---------------------------------------------------------------- protocol

def test_reports_are_report_id_plus_64_bytes():
    packet = protocol.report(b"\x02\x01")
    assert len(packet) == 65 and packet[0] == 0 and packet[1:3] == b"\x02\x01"
    with pytest.raises(ValueError):
        protocol.report(bytes(65))


def test_sensor_reports_split_at_20_pairs_and_clamp():
    values = {channel: channel * 10 for channel in range(1, 23)}
    values[5] = -3
    values[6] = 70000
    reports = protocol.sensor_reports(values)
    assert len(reports) == 2
    first = reports[0][1:]
    assert first[0] == protocol.SENSOR and first[1] == 20
    assert first[2:5] == bytes([1]) + (10).to_bytes(2, "big")
    pairs = {first[2 + 3 * i]: int.from_bytes(first[3 + 3 * i:5 + 3 * i], "big") for i in range(20)}
    assert pairs[5] == 0 and pairs[6] == 0xFFFF
    assert reports[1][1:3] == bytes([protocol.SENSOR, 2])
    # Channels are one byte, and 0 is not one.
    assert protocol.sensor_reports({0: 1, 256: 1, 257: 1}) == []


def test_datetime_report_carries_the_backlight():
    when = datetime.datetime(2026, 11, 8, 14, 5, 9)
    packet = protocol.datetime_report(when, brightness=0)[1:]
    assert list(packet[:11]) == [3, 1, 0x15, 26, 11, 8, 14, 5, 9, 0, 1]      # brightness floor is 1
    assert protocol.datetime_report(when, brightness=250)[11] == 100


def test_ymodem_blocks():
    assert protocol.crc16_xmodem(b"123456789") == 0x31C3          # CRC-16/XMODEM check value
    reports = protocol.ymodem_block(protocol.STX, 1, b"abc", 1024)
    block = b"".join(r[1:] for r in reports)
    assert len(reports) == 17 and block[:3] == bytes([2, 1, 0xFE])
    assert block[3:6] == b"abc" and block[6] == 0x1A
    body = block[3:3 + 1024]
    assert int.from_bytes(block[1027:1029], "big") == protocol.crc16_xmodem(body)
    meta = b"".join(r[1:] for r in protocol.metadata_block("img.dat", 4096))
    assert meta[3:3 + 13] == b"img.dat\x004096\x00"
    blocks = list(protocol.data_blocks(bytes(2500)))
    assert [want for _r, want in blocks] == [protocol.ACK_MORE, protocol.ACK_MORE, protocol.ACK_DONE]


# ---------------------------------------------------------------- theme

@pytest.fixture(scope="module")
def stats():
    collector = telemetry.Collector()
    collector.prime()
    collector.sample_once()
    return dict(telemetry.snapshot(), cpu_power_status="ok")          # one sample: power still warms up


def test_dashboard_fits_the_firmware_budget_and_round_trips(stats):
    for gpu in (True, False):
        snap = dict(stats, gpus=[{"path": "/x", "name": "GPU", "percent": 40.0, "temp_value": 61.0,
                                  "mem_used_mb": 2048, "mem_total_mb": 8192}] if gpu else [])
        spec = layout.dashboard_spec(dict(settings.defaults(), name="Second"), snap)
        theme = layout.build(spec)
        assert theme.check() == []
        assert len(theme.numbers) <= imgdat.MAX_NUMBERS
        assert len(theme.numbers) + len(theme.bars) <= imgdat.MAX_WIDGETS
        _key, data = layout.dashboard_compiled(spec)
        assert protocol.THEME_MIN <= len(data) <= protocol.THEME_MAX
        assert int.from_bytes(data[:4], "little") == imgdat.HEADER_SLOT_COUNT
        records = imgdat.parse(data)
        assert records[0]["type"] == imgdat.BACKGROUND and records[0]["box"] == (0, 0, 480, 320)
        channels = {r["channel"] for r in records if r["type"] in (imgdat.NUMBER, imgdat.PROGRESS)}
        assert len(channels) <= imgdat.MAX_CHANNELS
        values = layout.dashboard_values(spec, snap, datetime.datetime(2026, 11, 8, 9, 5))
        assert set(values) == channels
        assert [values[c] for c in layout.CLOCK] == [0, 9, 0, 5]          # leading zeros kept
        # The preview is decoded back out of the compiled bytes.
        assert imgdat.render(data, values).size == (480, 320)


def test_word_atlas_and_number_cells():
    atlas = layout.word_atlas(layout.UNITS, 12)
    assert len(set(atlas.widths)) == 1 and len(atlas.data) == sum(atlas.widths) * atlas.height
    digits = layout.digit_atlas(20)
    assert len(set(digits.widths)) == 1            # monospaced: values never shift


def test_theme_check_refuses_what_the_panel_cannot_serve():
    from PIL import Image
    atlas = layout.digit_atlas(12)
    numbers = [imgdat.Number(c, (0, 0, 10, 10), (255, 255, 255), atlas) for c in range(1, 30)]
    theme = imgdat.Theme((480, 320), Image.new("RGB", (480, 320)), numbers)
    assert any("number widgets" in p for p in theme.check())
    with pytest.raises(ValueError):
        imgdat.compile_theme(theme)


@pytest.mark.parametrize("widths,height,size", [((1,) * 11, 2, 22), ((1,) * 12, 2, 23)])
def test_atlas_that_would_read_past_its_cells_is_refused(widths, height, size):
    with pytest.raises(ValueError):
        imgdat.Atlas(widths, height, bytes(size))


def test_layout_key_follows_the_look_not_the_values(stats):
    base = dict(settings.defaults())
    spec = layout.spec(base, stats)
    assert spec["kind"] == "capture" and spec["theme"] == "standard"
    assert layout.key(spec) == layout.key(layout.spec(base, dict(stats, cpu_percent=99)))
    assert layout.key(spec) != layout.key(layout.spec(dict(base, std_scheme="nord"), stats))
    assert layout.key(spec) == layout.key(layout.spec(dict(base, gk_columns="2"), stats))   # another theme's option
    assert layout.spec(dict(base, orientation="horizontal_flipped"), stats)["rotation"] == 180
    # Time-of-day scenes are captured again when the period changes.
    ba = dict(base, theme="brother_away")
    morning = layout.spec(ba, stats, datetime.datetime(2026, 11, 8, 8, 0))
    night = layout.spec(ba, stats, datetime.datetime(2026, 11, 8, 22, 0))
    assert morning["hour"] != night["hour"] and layout.key(morning) != layout.key(night)
    dash = layout.dashboard_spec(dict(base, orientation="horizontal_flipped"), stats)
    _key, data = layout.dashboard_compiled(dash)
    assert any(r["type"] == imgdat.ROTATE and r["rotation"] == 2 for r in imgdat.parse(data))


def test_rates_switch_units():
    assert layout._rate(0.8) == (100, 0)                       # 0.8 Mbit/s = 100 KB/s
    assert layout._rate(800) == (100, 1)                       # 800 Mbit/s = 100 MB/s


# ---------------------------------------------------------------- driver vs a fake panel

class FakePanel:
    """Answers like the firmware: ACK 06 43 / 06 00, optional NAK and restart on reset."""

    def __init__(self, nak_block=None, restart_on_reset=False):
        self.path = "/dev/hidraw-fake"
        self.fd = None
        self.inbox = []
        self.writes = []
        self.buffer = b""
        self.received = bytearray()
        self.expected = None
        self.nak_block = nak_block
        self.restart_on_reset = restart_on_reset
        self.restarts = 0
        self.state = "theme"
        self.opens = 0

    # Hidraw interface
    def open(self):
        self.fd = 3
        self.opens += 1

    def close(self):
        self.fd = None

    def alive(self):
        return self.fd is not None

    def drain(self):
        self.inbox.clear()

    def read(self, _timeout):
        return self.inbox.pop(0) if self.inbox else b""

    def write(self, data):
        if self.fd is None:
            raise DisplayError("disconnected", "closed")
        assert len(data) == 65 and data[0] == 0
        payload = data[1:]
        self.writes.append(payload)
        self._handle(payload)
        return len(data)

    def _ack(self, value):
        self.inbox.append(bytes([protocol.ACK, value]) + bytes(62))

    def _handle(self, payload):
        if self.state != "ymodem":
            if payload.startswith(protocol.RESET):
                if self.restart_on_reset:
                    self.restarts += 1
                    self.fd = None          # the next write fails: re-enumerated
                return
            if payload.startswith(protocol.YMODEM):
                self.state = "ymodem"
                self._ack(protocol.ACK_MORE)
            return
        if not self.buffer and payload[0] == protocol.EOT:
            self._ack(protocol.ACK_MORE)
            return
        if not self.buffer:
            self.expected = 128 if payload[0] == protocol.SOH else 1024
        self.buffer += payload
        size = 3 + self.expected + 2
        if len(self.buffer) >= size:
            block, self.buffer = self.buffer[:size], b""
            kind, seq = block[0], block[1]
            body = block[3:3 + self.expected]
            assert block[2] == (~seq) & 0xFF
            assert int.from_bytes(block[3 + self.expected:size], "big") == protocol.crc16_xmodem(body)
            if kind == protocol.STX and seq == self.nak_block:
                self.nak_block = None
                self.inbox.append(bytes([protocol.NAK]) + bytes(63))
                return
            if kind == protocol.SOH and seq == 0:
                name, _, rest = body.partition(b"\x00")
                if name:
                    self.size = int(rest.split(b"\x00")[0])
                    self.received.clear()
                    self._ack(protocol.ACK_MORE)
                else:
                    self.state = "theme"
                    self._ack(protocol.ACK_DONE)
                return
            self.received += body
            done = len(self.received) >= self.size
            self._ack(protocol.ACK_DONE if done else protocol.ACK_MORE)


class DyingPanel(FakePanel):
    """Takes every block and drops off USB before the last acknowledgement."""

    def __init__(self):
        super().__init__()
        self.uploads = 0

    def _handle(self, payload):
        super()._handle(payload)
        if self.state == "ymodem" and self.received and len(self.received) >= self.size and self.inbox:
            self.inbox.clear()
            self.state, self.fd = "theme", None
            self.received.clear()
            self.uploads += 1


@pytest.fixture
def make_driver(tmp_path, monkeypatch):
    monkeypatch.setattr(sm_driver, "_FAILED_UPLOADS", {})
    monkeypatch.setattr(sm_driver, "_SHOWN", {})
    monkeypatch.setattr(sm_driver, "find_hidraw", lambda _path, sysfs=None: "/dev/hidraw-fake")
    monkeypatch.setattr(sm_driver.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sm_driver, "RESTART_VANISH", 0.0)
    monkeypatch.setattr(sm_driver.os.path, "exists", lambda _p: True)

    def dashboard(theme_spec, settings_, stats_, progress=None):
        dash = layout.dashboard_spec(settings_, stats_, theme_spec["missing"])
        _key, data = layout.dashboard_compiled(dash)
        return layout.Compiled(layout.key(theme_spec), data, None, dash)
    monkeypatch.setattr(layout, "compiled", dashboard)

    def make(panel):
        drv = sm_driver.SmartMonitorHid("/dev/hidraw-fake", "1-1", state_path=str(tmp_path / "state.json"))
        drv.hid = panel
        drv.open()
        drv.background_capture = False
        return drv
    return make


def test_a_block_always_refused_ends_the_upload(make_driver, stats):
    class Refusing(FakePanel):
        refused = 0

        def _handle(self, payload):
            super()._handle(payload)
            if self.received:
                self.received.clear()
                self.refused += 1
                self.inbox[:] = [bytes([protocol.NAK]) + bytes(63)]
    panel = Refusing()
    drv = make_driver(panel)
    with pytest.raises(DisplayError, match="refused 5 times"):
        drv._upload(layout.dashboard_compiled(layout.dashboard_spec(settings.defaults(), stats))[1])
    assert panel.refused == sm_driver.BLOCK_RETRIES


def test_driver_flashes_once_then_pushes_values(make_driver, stats):
    panel = FakePanel(nak_block=3)
    drv = make_driver(panel)
    assert drv.capabilities.output == TELEMETRY and drv.capabilities.brightness
    steps = []
    drv.on_progress = lambda what: steps.append(what) and False
    frame = drv.build_frame(dict(settings.defaults(), brightness=40), stats)
    drv.present(frame)
    data = drv.picture.data
    assert bytes(panel.received[:len(data)]) == data                 # NAKed block 3 was resent
    assert any(s.startswith("block ") for s in steps)
    with open(drv.state_path, encoding="utf-8") as handle:
        saved = json.load(handle)
    assert saved["layout"] == drv.picture.look
    sensors = [w for w in panel.writes if w[0] == protocol.SENSOR]
    stamp = [w for w in panel.writes if w[0] == protocol.DATETIME][-1]
    assert sensors and stamp[10] == 40
    # Same look: no second flash, only values.
    count = len(panel.writes)
    drv.present(drv.build_frame(dict(settings.defaults(), brightness=40), dict(stats, cpu_percent=77)))
    new = panel.writes[count:]
    assert all(w[0] in (protocol.SENSOR, protocol.DATETIME) for w in new)
    # A new driver (service restart) trusts the remembered layout.
    again = make_driver(FakePanel())
    assert again.flashed == drv.picture.look


@pytest.mark.parametrize("size", [protocol.THEME_MIN - 1, protocol.THEME_MAX + 1])
def test_picture_of_an_impossible_size_never_reaches_the_panel(make_driver, size):
    panel = FakePanel()
    drv = make_driver(panel)
    writes = len(panel.writes)
    with pytest.raises(DisplayError, match="out of range"):
        drv.flash(layout.Compiled("k", bytes(size), None, {}))
    assert len(panel.writes) == writes


class OddAnswers(FakePanel):
    """Answers the last block, or the end of the file, with something else."""

    def __init__(self, at_end):
        super().__init__()
        self.at_end = at_end

    def _handle(self, payload):
        end = self.state == "ymodem" and not self.buffer and payload[0] == protocol.EOT
        super()._handle(payload)
        if end and self.at_end:
            self.inbox[:] = [bytes([protocol.NAK]) + bytes(63)]

    def _ack(self, value):
        super()._ack(0x55 if value == protocol.ACK_DONE and not self.at_end else value)


@pytest.mark.parametrize("at_end,what", [(False, "acknowledgement 85"), (True, "end of file refused")])
def test_upload_with_an_unexpected_answer_is_not_taken_as_done(make_driver, stats, monkeypatch, at_end, what):
    monkeypatch.setattr(sm_driver, "UPLOAD_ATTEMPTS", 1)
    drv = make_driver(OddAnswers(at_end))
    with pytest.raises(DisplayError, match=what):
        drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert drv.flashed is None


def test_driver_follows_a_panel_that_restarts_on_reset(make_driver, stats):
    panel = FakePanel(restart_on_reset=True)
    drv = make_driver(panel)
    drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert panel.restarts == 1 and panel.opens >= 3                  # reopened after reset and after the flash
    assert drv.uploads == 1


class StuckPanel(FakePanel):
    """A panel whose previous upload was cut (measured on hardware): still inside the
    YMODEM transfer, it answers "ymodem" with 06 43 but NAKs block 0, and only
    leaves on EOT + empty block 0 (then restarts)."""

    def __init__(self):
        super().__init__()
        self.stuck = True
        self.unstuck = 0

    def _handle(self, payload):
        if not self.stuck:
            return super()._handle(payload)
        if payload[0] == protocol.EOT:
            self._ack(protocol.ACK_MORE)
        elif payload[:3] == bytes([protocol.SOH, 0, 0xFF]) and not any(payload[3:64]):
            self.stuck = False
            self.unstuck += 1
            self.state = "theme"
            self.fd = None                       # restarts
        elif payload.startswith(protocol.YMODEM):
            self._ack(protocol.ACK_MORE)
        elif payload[0] == protocol.SOH:
            self.inbox.append(bytes([protocol.NAK]) + bytes(63))


def test_driver_recovers_a_panel_left_inside_an_upload(make_driver, stats, monkeypatch):
    monkeypatch.setattr(sm_driver, "ACK_TIMEOUT", 0.2)
    panel = StuckPanel()
    drv = make_driver(panel)
    drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert panel.unstuck == 1 and drv.uploads == 1
    data = drv.picture.data
    assert bytes(panel.received[:len(data)]) == data


def test_driver_flash_stops_when_the_service_stops(make_driver, stats):
    drv = make_driver(FakePanel())
    drv.on_progress = lambda what: what.startswith("block 2")
    with pytest.raises(DisplayError, match="interrupted"):
        drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert drv.flashed is None                                        # nothing remembered: flash again later


@pytest.fixture
def clock(monkeypatch):
    """The driver's clock, [seconds]: each reading moves it, so waits for an answer end."""
    now = [1000.0]

    def monotonic():
        now[0] += 0.01
        return now[0]
    monkeypatch.setattr(sm_driver.time, "monotonic", monotonic)
    return now


def test_an_upload_cut_short_forgets_the_picture_it_erased(make_driver, stats):
    base = dict(settings.defaults())
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))
    shown = drv.flashed
    drv.on_progress = lambda what: what.startswith("block 2")
    with pytest.raises(DisplayError, match="interrupted"):
        drv.present(drv.build_frame(dict(base, name="Second"), stats))
    assert drv.flashed is None
    again = make_driver(FakePanel())                                  # service restart, back on the old look
    again.present(again.build_frame(base, stats))
    assert again.uploads == 1 and again.flashed == shown


def test_a_refused_upload_keeps_the_picture_on_the_panel(make_driver, stats, clock):
    base = dict(settings.defaults())
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))
    shown = drv.flashed
    drv.hid = SilentPanel()
    drv.hid.open()
    with pytest.raises(DisplayError):
        drv.present(drv.build_frame(dict(base, name="Second"), stats))
    assert drv.flashed == shown                                       # nothing was erased


def test_failed_uploads_wait_longer_each_time(make_driver, stats, clock):
    base = dict(settings.defaults(), brightness=40)
    panel = DyingPanel()

    def frame():
        """One frame of a driver made anew after every error, as the runtime does."""
        drv = make_driver(panel)
        drv.present(drv.build_frame(base, stats))
        return drv
    uploads = []
    for wait in (60, 120, 240):
        with pytest.raises(DisplayError, match="waits"):
            frame()
        uploads.append(panel.uploads)
        until = sm_driver._FAILED_UPLOADS["1-1"].until
        assert wait - 1 < until - clock[0] <= wait
        clock[0] = until - 5
        panel.writes.clear()
        frame()                                                       # waiting: no error, the clock goes on
        assert panel.uploads == uploads[-1]
        assert {w[0] for w in panel.writes} == {protocol.DATETIME}
        clock[0] = until + 1
    assert uploads == sorted(set(uploads))                            # each wait ended in another try
    sm_driver._FAILED_UPLOADS["1-1"].failures = 30
    with pytest.raises(DisplayError, match="waits 60 min"):           # never more than an hour
        frame()
    clock[0] += 3601
    panel = FakePanel()
    assert frame().uploads == 1 and "1-1" not in sm_driver._FAILED_UPLOADS


def test_the_old_picture_stays_live_while_the_next_waits(make_driver, stats, clock, monkeypatch):
    base = dict(settings.defaults())
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))

    def gone(_data):
        raise DisplayError(DISCONNECTED, "vanished before the first block")
    monkeypatch.setattr(drv, "upload", gone)
    second = dict(base, name="Second")
    with pytest.raises(DisplayError, match="waits 1 min"):
        drv.present(drv.build_frame(second, stats))
    again = make_driver(FakePanel())
    again.present(again.build_frame(second, stats))
    assert again.uploads == 0 and again.retry_in() > 0
    assert protocol.SENSOR in {w[0] for w in again.hid.writes}


@pytest.mark.parametrize("change", ["theme", "replug"])
def test_a_failed_upload_does_not_hold_back(change, make_driver, stats, clock, monkeypatch):
    address = ["1:7"]
    monkeypatch.setattr(sm_driver, "usb_address", lambda _path: address[0])
    base = dict(settings.defaults())
    drv = make_driver(DyingPanel())
    with pytest.raises(DisplayError, match="waits"):
        drv.present(drv.build_frame(base, stats))
    address[0] = "1:8"                                                # the panel restarted by itself
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))
    assert drv.uploads == 0 and drv.retry_in() > 0
    clock[0] += sm_driver.REENUMERATE_WAIT + 1
    drv.present(drv.build_frame(base, stats))
    assert drv.uploads == 0
    if change == "theme":
        base["theme"] = "gkrellm"
    else:
        address[0] = "1:9"
        drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))
    assert drv.uploads == 1 and drv.retry_in() is None


def test_a_panel_that_keeps_dropping_off_usb_is_not_flashed_each_time(make_driver, stats, clock, monkeypatch):
    address = [0]
    monkeypatch.setattr(sm_driver, "usb_address", lambda _path: f"1:{address[0]}")
    base, panel = dict(settings.defaults()), DyingPanel()
    end = clock[0] + 3 * 3600
    while clock[0] < end:
        address[0] += 1
        drv = make_driver(panel)
        for _ in range(2):                                            # seen again before it goes
            with contextlib.suppress(DisplayError):
                drv.present(drv.build_frame(base, stats))
            clock[0] += 10
    failures = sm_driver._FAILED_UPLOADS["1-1"].failures              # no replug forgives them
    assert 3 <= failures <= 4 + 3 * 6 and panel.uploads == failures * sm_driver.UPLOAD_ATTEMPTS
    drv.forget_picture()                                              # Reconnect
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(base, stats))
    assert drv.uploads == 1


def test_forgetting_the_picture_sends_it_again(make_driver, stats):
    drv = make_driver(FakePanel())
    drv.present(drv.build_frame(dict(settings.defaults()), stats))
    drv.forget_picture()
    again = make_driver(FakePanel())
    again.present(again.build_frame(dict(settings.defaults()), stats))
    assert again.uploads == 1


def test_state_written_by_an_older_version_is_understood(make_driver, stats, tmp_path):
    state = tmp_path / "state.json"
    state.write_text('{"layout": "0123456789abcdef", "bytes": 400000, "flashed": "2026-01-01T10:00:00-0300"}')
    drv = make_driver(FakePanel())
    assert drv.flashed == "0123456789abcdef" and drv.settled.held is None
    drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert drv.uploads == 1
    state.write_text("[1]")
    assert make_driver(FakePanel()).flashed is None


# ---------------------------------------------------------------- identification

def test_registry_and_discovery_pick_the_panel():
    profile = registry.get("smartmonitor_hid")
    assert profile.transport == "hid"
    device = discovery.UsbDevice("1-1", 0x0483, 0x0065, serial="2022100600", manufacturer="llhmi.com",
                                 product="llTechCo.,Ltd", bus=1, address=4, hidraws=("/dev/hidraw6",))
    found = discovery.discover([device])
    assert found and found[0].best.profile.id == "smartmonitor_hid" and found[0].confidence == registry.CONFIRMED
    drv = profile.create(found[0])
    assert isinstance(drv, sm_driver.SmartMonitorHid) and drv.hid.path == "/dev/hidraw6"


def test_runtime_feeds_the_driver_its_own_frames(tmp_path, stats):
    class Drv(sm_driver.SmartMonitorHid):
        def __init__(self):
            super().__init__("/dev/x", "1-1", state_path=str(tmp_path / "s.json"))
            self.frames = []

        def present(self, frame):
            self.frames.append(frame)

    since = []
    host = SimpleNamespace(clock=time.monotonic, backoff=runtime.health.Backoff(), playing=lambda: False,
                           idle_since=lambda: since[-1] if since else None)
    session = runtime.DisplaySession(host, "usb-1-1", None)
    session.driver = Drv()
    session.mailbox.wait_consumed = lambda timeout: True
    session.wake_render.set()
    chosen = dict(settings.defaults(), rest_enabled=True, brightness=70, rest_dim="instant")
    session._telemetry_step(chosen, session.hb["render"])
    frame = session.mailbox.take(0)
    assert isinstance(frame, sm_driver.Frame) and frame.spec["theme"] == "standard" and frame.brightness == 70
    assert session.last_metrics["layout"] == frame.key
    # Resting only turns the backlight down: another picture would have to be flashed.
    since.append(time.monotonic() - 301)
    session.wake_render.set()
    session._telemetry_step(chosen, session.hb["render"])
    resting = session.mailbox.take(0)
    assert resting.brightness == 10 and resting.key == frame.key
    assert session._rest_status(chosen)["clock"] is False
    # Progress during a flash keeps the transport heartbeat fresh and honours stop.
    beat = session.hb["transport"]
    beat.begin("present")
    beat.op_started -= 100
    assert session._driver_progress("block 1/2") is False and beat.stalled(30, 30) is None
    session.stop_event.set()
    assert session._driver_progress("block 2/2") is True


def test_a_value_in_two_places_shows_what_the_narrow_one_can():
    atlas = layout.digit_atlas(12)
    kept = [(0, imgdat.Number(0, (0, 0, 40, 12), (255, 255, 255), atlas),
             {"cand": "cpu_freq", "part": "whole", "max": top}, index) for index, top in enumerate((999, 99))]
    assert [binding["max"] for binding in capture.Capture._channels(kept).values()] == [99]


# ---------------------------------------------------------------- theme capture (worker process, as in production)

@pytest.mark.parametrize("theme_id", ["standard", "old_computer"])
def test_themes_are_captured_into_live_widgets(theme_id, stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    layout._MEMORY.clear()
    values = dict(settings.defaults(), theme=theme_id)
    theme_spec = layout.spec(values, stats)
    picture = layout.compiled(theme_spec, values, stats)
    assert picture.bindings, picture.report                         # not the fallback dashboard
    records = imgdat.parse(picture.data)
    numbers = [r for r in records if r["type"] == imgdat.NUMBER]
    assert len(numbers) >= 6 and len({r["channel"] for r in numbers}) <= imgdat.MAX_CHANNELS
    cands = {b["cand"] for b in picture.bindings.values()}
    assert {"hour", "minute", "cpu_percent"} <= cands               # clock and CPU found in the theme's drawing
    live = layout.values(picture, dict(stats, cpu_percent=42.0))
    cpu = [int(c) for c, b in picture.bindings.items() if b["cand"] == "cpu_percent" and b.get("part") != "pct"]
    assert cpu and all(live[c] == 42 for c in cpu)
    for record in numbers:                                          # never more digits than the place has
        binding = picture.bindings[str(record["channel"])]
        if binding.get("part") in ("whole", "int", "rate"):
            assert 10 ** (record["box"][2] // record["widths"][0]) > binding["max"], binding
    # The disk cache serves the next service start without a capture.
    layout._MEMORY.clear()
    again = layout.compiled(theme_spec, values, stats)
    assert again.data == picture.data and again.bindings == picture.bindings
    assert imgdat.render(picture.data, live).size == (480, 320)


@pytest.mark.parametrize("theme_id", ["standard", "kojiro"])
def test_the_twelve_hour_clock_is_live_on_both_sides_of_noon(theme_id, stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    values = dict(copy.deepcopy(settings.defaults()), theme=theme_id, std_clock_24h=False)
    for widget in values["kojiro"]["layouts"]["landscape"]:
        if widget["type"] == "clock":
            widget["opts"]["h24"] = False
    picture = layout.compiled(layout.spec(values, stats), values, stats)
    parts = {b["cand"]: (channel, b) for channel, b in picture.bindings.items()}
    assert parts["ampm"][1]["words"] == ["AM", "PM"]
    shown = []
    for hour in (0, 9, 12, 21):
        live = layout.values(picture, stats, datetime.datetime(2026, 5, 4, hour, 5).timestamp())
        shown.append((live[int(parts["hour12"][0])], live[int(parts["ampm"][0])]))
    assert shown == [(12, 0), (9, 0), (12, 1), (9, 1)]


def test_a_scene_of_brother_away_is_drawn_alike_by_every_process(tmp_path):
    worker = os.path.join(os.path.dirname(layout.__file__), "worker.py")
    request = {"theme": "brother_away", "settings": dict(settings.defaults(), theme="brother_away"), "rotation": 0,
               "stats": smartmonitor_readouts.telemetry(0), "date": "2026-05-04", "hour": 23,
               "scene": {"story": "night_fire", "part": 1}}
    runs = []
    for name in ("one", "two"):
        runs.append(subprocess.Popen([sys.executable, "-I", worker], stdin=subprocess.PIPE, text=True,
                                     env=dict(os.environ, STATE_DIRECTORY=str(tmp_path))))
        runs[-1].stdin.write(json.dumps(dict(request, out=str(tmp_path / name))))
        runs[-1].stdin.close()
    assert [run.wait(timeout=120) for run in runs] == [0, 0]
    assert (tmp_path / "one.dat").read_bytes() == (tmp_path / "two.dat").read_bytes()
    live = {b["cand"] for b in json.loads((tmp_path / "one.json").read_text())["bindings"].values()}
    assert set(LIVE["brother_away"].split()) <= live                 # no sample stays in the picture


def _amounts(text):
    """The readings of a printed number ("1.2M": thousands of 1000 or 1024) as (value, rounding)."""
    number, letter = re.fullmatch(r"([\d.]*)([kKMG]?)", text).groups()
    if not number:
        return []
    step = 0.5 * 10 ** -len(number.partition(".")[2])
    return [(float(number) * unit, step * unit) for unit in
            ({"": 1, "k": 1, "K": 1, "M": thousand, "G": thousand ** 2}[letter] for thousand in (1000, 1024))]


def _same_number(theme, panel):
    return theme == panel or any(abs(a - b) <= (round_a + round_b) * 1.001 for (a, round_a), (b, round_b) in
                                 zip(_amounts(theme), _amounts(panel), strict=False))


# What each theme keeps live with its default settings, one network interface and one card.
LIVE = {
    "standard": "hour minute cpu_percent cpu_temp ram_percent ram_used_mb swap_percent swap_used_mb disk_percent "
                "disk_used_gb gpu_percent gpu_temp gpu_mem_percent gpu_mem_used_mb gpu_enc net_rx_mbps net_tx_mbps",
    "kojiro": "hour minute cpu_percent ram_percent ram_used_mb swap_percent swap_used_mb disk_percent gpu_percent "
              "gpu_enc net_rx_mbps net_tx_mbps fan_pct:chip/fan2",
    "gkrellm": "hour minute second cpu_user cpu_system cpu_temp ram_percent ram_used_mb swap_percent swap_used_mb "
               "disk_percent disk_used_gb disk_io_kbs gpu_percent gpu_temp gpu_mem_used_mb iface_rx:eth0 iface_tx:eth0",
    "planet": "hour minute second uptime_days uptime_hours_mod uptime_minutes cpu_percent cpu_temp cpu_mhz cpu_power "
              "ram_percent ram_used_mb disk_percent gpu_percent gpu_temp gpu_clock gpu_power gpu_mem_used_mb "
              "net_rx_mbps net_tx_mbps",
    "old_computer": "hour minute uptime_days uptime_hours_mod uptime_minutes cpu_percent ram_percent gpu_percent "
                    "gpu_mem_percent procs",
    "brother_away": "hour minute second cpu_percent cpu_temp ram_used_mb disk_percent gpu_percent gpu_temp",
    "big_media_player": "hour minute cpu_percent cpu_temp ram_used_mb gpu_percent gpu_temp media_min media_sec "
                        "media_volume"}


def _readouts(tmp_path, *args):
    """What the helper reports, once the panel is found to print what the theme prints."""
    helper = os.path.join(os.path.dirname(__file__), "smartmonitor_readouts.py")
    done = subprocess.run([sys.executable, helper, *args], capture_output=True, text=True, timeout=120,
                          check=False, env=dict(os.environ, TMPDIR=str(tmp_path)))
    assert done.returncode == 0, done.stderr
    assert os.listdir(tmp_path) == []                                # the capture's copies are gone
    report = json.loads(done.stdout)
    assert report["crossed"] == []                                   # each channel carries its widgets' own value
    assert [r for r in report["numbers"] if not _same_number(r["theme"], r["panel"])] == []
    return report


@pytest.mark.parametrize(("theme_id", "track"), [
    ("standard", 0), ("kojiro", 0), ("gkrellm", 0), ("planet", 0), ("old_computer", 0), ("brother_away", 0),
    ("big_media_player", 236), ("big_media_player", 3 * 3600 + 754)])
def test_panel_prints_what_the_theme_prints(theme_id, track, tmp_path):
    report = _readouts(tmp_path, theme_id, str(track))
    assert set(LIVE[theme_id].split()) <= set(report["live"])
    assert "/mnt/data" not in report["texts"]                        # GKrellM: only the disk the telemetry follows
    seen = {(r["cand"], r["theme"]) for r in report["numbers"]}
    assert {("gpu_percent", "100"), ("gpu_percent", "0"), ("hour", "09"), ("hour", "23")} <= seen
    assert not track or ("media_volume", "100") in seen


# Computers where the values do not all fit, or fit only with fewer decimals or a shorter clock.
@pytest.mark.parametrize("theme_id, hardware", [
    ("standard", ["performance"]), ("standard", ["power-saver"]), ("standard", ["performance", "12 h"]),
    ("standard", ["power-saver", "12 h"]), ("kojiro", ["two networks", "no swap"]), ("gkrellm", ["no swap"]),
    ("gkrellm", ["two networks", "no swap"]), ("planet", ["bare card"]), ("planet", ["two networks", "no cpu power"]),
    ("old_computer", ["bare card"]), ("brother_away", ["bare card"]), ("big_media_player", ["bare card"])])
def test_channels_stay_with_their_values(theme_id, hardware, tmp_path):
    assert _readouts(tmp_path, theme_id, "0", *hardware)["numbers"]


@pytest.mark.parametrize("hardware, live", [
    ("still fan", "fan_pct:chip/fan2"), ("fan without PWM", "fan_rpm:chip/fan2")])
def test_the_fan_kojiro_shows_is_live(hardware, live, tmp_path):
    assert live in _readouts(tmp_path, "kojiro", "0", hardware)["live"]


def test_a_chosen_fan_has_its_own_bar_and_turns_in_the_picture():
    fans = [{"id": f"nct/fan{n}", "label": f"fan{n}", "chip": "nct", "rpm": rpm, "percent": 30.0}
            for n, rpm in ((1, 0), (2, 900))]
    fan = kojiro_model.new_widget("fan", "fan-1")
    fan["opts"]["fan"] = "nct/fan1"
    values = {"theme": "kojiro", "kojiro": {"layouts": {"landscape": [fan]}}}
    try:
        base = fields.base_stats({"fans": fans}, fans=fields.chosen_fans(values))
        assert [kojiro_data.metric(fan, dict(base, **change(base))).lines for change in fields.FIELDS["fan"][1]] == \
            [[("rpm", "9603 RPM")], [("rpm", "2351 RPM")]]
        setter, candidate = fields.PERCENT["fan"]
        assert candidate == "fan_pct:nct/fan1" and [f["percent"] for f in setter(base, 0)["fans"]] == [0.0, 114.0]
    finally:
        fields.set_fans([])


def test_capture_failure_falls_back_to_the_dashboard(stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    layout._MEMORY.clear()
    values = dict(settings.defaults(), theme="standard")
    theme_spec = dict(layout.spec(values, stats), theme="no_such_theme")
    picture = layout.compiled(theme_spec, values, stats)
    assert picture.bindings is None and "fallback" in picture.report
    assert imgdat.parse(picture.data)[0]["type"] == imgdat.BACKGROUND


@pytest.mark.parametrize(("skin", "number"), [("bigamp", True), ("bigmediaplayer", True), ("bigx", True),
                                              ("big_ember", True), ("big_ember", False), ("big_groove", True),
                                              ("big_wave", True)])
def test_song_and_volume_move_in_every_skin(skin, number, stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    values = dict(settings.defaults(), theme="big_media_player", bmp_skin=skin, bmp_volume_percent=number)
    media = {"present": True, "status": "Playing", "title": "Song", "artist": "Band", "album": "Record", "volume": 35,
             "muted": False, "length_us": 200_000_000, "position_us": 70_000_000}
    snap = dict(stats, media=media)
    picture = layout.compiled(layout.spec(values, snap), values, snap)
    assert picture.bindings, picture.report
    records = {}
    for record in imgdat.parse(picture.data):
        if "channel" in record:
            binding = picture.bindings[str(record["channel"])]
            records.setdefault((binding["cand"], binding.get("part")), []).append((record, binding))

    def lit(changes, box):
        """Columns of ``box`` that differ from the empty player's."""
        shots = [imgdat.render(picture.data, layout.values(picture, dict(snap, media=dict(media, **change))))
                 .crop((box[0], box[1], box[0] + box[2], box[1] + box[3])) for change in ({}, changes)]
        difference = ImageChops.difference(*shots).getbbox()
        return (difference[0], difference[2]) if difference else None
    (song, binding), = records["media_pct", "pct"]
    assert song["box"][2] > 200 and "curve" not in binding
    third, half = round(0.35 * song["box"][2]), round(0.5 * song["box"][2])
    left, right = lit({"position_us": 100_000_000}, song["box"])       # 35 % -> 50 %: only what is between
    assert abs(left - third) <= 3 and abs(right - half) <= 3
    if skin != "big_ember" or not number:             # its bar gives way to a number that leaves no room
        volume = records["media_volume", "pct"][0][0]["box"]
        assert lit({"volume": 100}, volume) and not lit({"muted": True}, volume)
    assert (("media_volume", "whole") in records) == number            # "35%", live
    button = max((record["box"] for record, _binding in records["media_paused", "state"]), key=lambda box: box[2])
    assert lit({"status": "Paused"}, button)
    speaker = max((record["box"] for record, _binding in records["media_muted", "state"]), key=lambda box: box[2])
    assert lit({"muted": True}, speaker)


def test_a_ready_picture_does_not_wait_for_a_capture(stats):
    values = dict(settings.defaults(), theme="standard")
    dash = layout.dashboard_spec(values, stats)
    ready = []
    with layout._LOCK:                                               # another panel is being adapted
        thread = threading.Thread(target=lambda: ready.append(layout.compiled(dash, values, stats)), daemon=True)
        thread.start()
        thread.join(10)
        assert ready and ready[0].key == layout.key(dash)
        # One that needs its own capture reports progress, and stops when the service does.
        with pytest.raises(DisplayError, match="interrupted"):
            layout.compiled(dict(layout.spec(values, stats), date="2001-01-01"), values, stats, lambda: True)


def test_a_capture_stopped_halfway_leaves_nothing(stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "state"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(layout.tempfile, "tempdir", str(scratch))
    values = dict(settings.defaults(), theme="planet")
    planet = dict(layout.spec(values, stats), date="2001-01-02")
    with pytest.raises(DisplayError, match="interrupted"):
        layout.compiled(planet, values, stats, lambda: any(scratch.rglob("bsmd-capture-*")))
    assert layout._cached(planet) is None and not list(scratch.iterdir())


def test_bindings_turn_telemetry_into_panel_integers():
    from bsmd.displays.smartmonitor import fields
    stats = {"ram_used_mb": 11571, "net_rx_mbps": 2.9}
    assert fields.binding_value({"cand": "ram_used_mb", "scale": 1 / 1024, "part": "int", "decimals": 1}, stats) == 11
    assert fields.binding_value({"cand": "ram_used_mb", "scale": 1 / 1024, "part": "frac", "decimals": 1}, stats) == 3
    assert fields.binding_value({"cand": "net_rx_mbps", "scale": 125.0, "part": "whole"}, stats) == 362
    when = datetime.datetime(2026, 11, 8, 9, 5).timestamp()
    assert fields.binding_value({"cand": "hour", "part": "tens"}, {}, when) == 0
    assert fields.binding_value({"cand": "hour", "part": "ones"}, {}, when) == 9
    # Twelve month names over two word widgets of nine words + a blank cell.
    assert fields.binding_value({"cand": "month0", "part": "word_chunk", "first": 0}, {}, when) == 9     # blank
    assert fields.binding_value({"cand": "month0", "part": "word_chunk", "first": 9}, {}, when) == 1     # "nov"


# ---------------------------------------------------------------- Big Media Player on the panel

def test_a_number_is_rounded_once():
    for value in (0.95, 1.95, 8.95, 17.95, 9.999, 0.04, 64.09):
        for decimals in (1, 2):
            printed = f"{value:.{decimals}f}".split(".")
            binding = {"cand": "load1", "decimals": decimals}
            integer = fields.binding_value(dict(binding, part="int"), {"load_avg": (value,)})
            digits = [fields.binding_value(dict(binding, part="frac_digit", digit=d), {"load_avg": (value,)})
                      for d in range(decimals)]
            assert [str(integer), "".join(map(str, digits))] == printed


UNMEASURED = {"cpu_temp", "cpu_temp_f", "cpu_power", "cpu_mhz", "gpu_percent", "gpu_temp", "gpu_temp_f", "gpu_clock",
              "gpu_power", "gpu_enc", "gpu_mem_used_mb", "gpu_mem_percent", "swap_percent", "swap_used_mb",
              "swap_used_pct"}


@pytest.fixture
def bare(stats):
    """A computer without sensors, swap or a video driver that reports anything."""
    return dict(stats, cpu_temp_value=None, cpu_temp="?°C", cpu_power_w=None, cpu_freq_mhz=None, swap_total_mb=0,
                swap_used_mb=0, swap_percent=0.0,
                gpus=[dict(telemetry._empty_gpu("/x", "GPU"), clock_mhz=None, power_w=None, enc_percent=None)])


@pytest.mark.parametrize("theme_id", ["standard", "gkrellm"])
def test_unmeasured_values_are_not_shown_as_zero(theme_id, stats, bare, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    layout._MEMORY.clear()
    values = dict(settings.defaults(), theme=theme_id)
    theme_spec = layout.spec(values, bare)
    picture = layout.compiled(theme_spec, values, bare)
    shown = {b["cand"] for b in picture.bindings.values()}
    assert shown & {"cpu_percent", "cpu_user"} and not shown & UNMEASURED
    # A sensor that appears is another picture, not a live zero.
    assert layout.key(layout.spec(values, dict(bare, cpu_temp_value=50.0))) != layout.key(theme_spec)


def test_dashboard_leaves_out_what_is_not_measured(bare):
    spec = layout.dashboard_spec(settings.defaults(), bare)
    _key, data = layout.dashboard_compiled(spec)
    channels = {r["channel"] for r in imgdat.parse(data) if r["type"] in (imgdat.NUMBER, imgdat.PROGRESS)}
    absent = {layout.CPU_TEMP, layout.CPU_MHZ, layout.GPU, layout.GPU_TEMP, layout.GPU_MEM, layout.SWAP}
    assert not channels & absent and set(layout.dashboard_values(spec, bare)) == channels


def test_dashboard_memory_of_a_thousand_gigabytes(stats):
    snap = dict(stats, ram_total_mb=1024 * 1024, ram_used_mb=1007 * 1024)
    spec = layout.dashboard_spec(settings.defaults(), snap)
    _key, data = layout.dashboard_compiled(spec)
    box = next(r for r in imgdat.parse(data) if r.get("channel") == layout.RAM_GB)
    assert layout.dashboard_values(spec, snap)[layout.RAM_GB] == 1007
    assert box["widths"][0] * 4 <= box["box"][2]


CAPTURED = layout.compiled


def _card(path, awake, **values):
    card = dict(telemetry._empty_gpu(path, "GPU " + path[-1]), clock_mhz=None, power_w=None, enc_percent=None)
    if awake:
        card.update(usage_known=True, percent=30.0, temp_value=50.0, temp="50°C", mem_used_mb=1024,
                    mem_total_mb=8192, clock_mhz=1500, power_w=60.0, enc_percent=0.0)
    return dict(card, **values)


def _asleep(t):
    return {"gpus": [_card("/a", False)]}


def _awake(t):
    return {"gpus": [_card("/a", True)]}


def _two(first, second):
    """Two cards, the telemetry showing each for three samples."""
    return lambda t: {"gpus": [_card("/a", first), _card("/b", second)], "active_gpu_idx": int(t // 3) % 2}


def _wakes(length, every):
    return lambda t: {"gpus": [_card("/a", t % every < length)]}


def _warming(then):
    """The first sample of a service: power is a difference between two."""
    return lambda t: dict(then(t), **({"cpu_power_w": None, "cpu_power_status": "warming"} if t < 1 else {}))


@pytest.fixture
def day(monkeypatch):
    """The driver's two clocks, [seconds], moved together by hand."""
    now = [1_000_000.0]
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(sm_driver.time, "time", lambda: now[0])
    return now


def _watch(drv, stats, day, pattern, hours=2.0):
    """Runs ``drv`` for ``hours`` of ``pattern``. Returns (pictures sent, seconds the card's
    temperature was a dash while the panel's card had it)."""
    dash = 0
    for t in range(int(hours * 3600)):
        day[0] += 1.0
        frame = drv.build_frame(dict(settings.defaults()), {**stats, "cpu_power_w": 20.0, **pattern(t)})
        drv.present(frame)
        if drv.picture is not None:
            dash += "gpu_temp" in drv.picture.source_spec["missing"] and \
                fields._gpu(frame.stats).get("temp_value") is not None
    return drv.uploads, dash


def _drops(share):
    """A card whose readings are lost in ``share`` of the samples."""
    return lambda t: {"gpus": [_card("/a", (t * 7919 + 500) % 1000 >= share * 1000)]}


@pytest.mark.parametrize("pattern, uploads, dash", [
    (_asleep, 1, 0),
    (_warming(_awake), 1, 0),
    (_two(True, False), 1, 0),
    (_two(False, True), 1, 0),
    (_wakes(5, 540), 1, 0),                           # awake at the start: its values stay, as zeros
    (_drops(0.05), 1, 0),
    (lambda t: {"gpus": [_card("/a", True, clock_mhz=1500 * (t // 700 % 2))]}, 1, 0),
    (lambda t: {"gpus": [_card("/a", True)], "ram_total_mb": 65536 - t * 4}, 2, 0),
    (lambda t: {"gpus": [_card("/a", t < 1800)]}, 1, 0),
    (lambda t: {"gpus": [_card("/a", t >= 1800)]}, 2, 299),
    (lambda t: {"gpus": [_card("/a", 1800 <= t < 3000)]}, 2, 299),
], ids=["asleep", "service start", "first of two", "second of two", "wakes", "dropouts", "idle clock", "moving total",
        "gone", "woken", "woken for a while"])
def test_the_picture_settles(make_driver, stats, day, pattern, uploads, dash):
    assert _watch(make_driver(FakePanel()), stats, day, pattern) == (uploads, dash)


def test_a_restart_with_the_card_asleep_keeps_the_picture(make_driver, stats, day):
    assert _watch(make_driver(FakePanel()), stats, day, _awake, 0.1)[0] == 1
    # The service starts again and the card only wakes after a while.
    again = make_driver(FakePanel())
    assert _watch(again, stats, day, _warming(lambda t: {"gpus": [_card("/a", t > 500)]}), 0.5) == (0, 0)


def test_the_next_change_of_the_day_waits_through_a_restart(make_driver, stats, day):
    assert _watch(make_driver(FakePanel()), stats, day, lambda t: {"gpus": [_card("/a", t > 60)]}, 0.2)[0] == 2
    larger = {"gpus": [_card("/a", True)], "ram_total_mb": 2 * stats["ram_total_mb"]}
    drv = make_driver(FakePanel())
    assert _watch(drv, stats, day, lambda t: larger)[0] == 0
    day[0] += 22 * 3600
    assert _watch(drv, stats, day, lambda t: larger, 0.5)[0] == 1
    with open(drv.state_path, "rb") as handle:
        assert _watch(drv, stats, day, lambda t: larger, 0.1)[0] == 1 and b'"changed"' in handle.read()


@pytest.mark.parametrize("asks", ["reconnect", "theme"])
def test_only_the_person_makes_a_value_missing_again(asks, make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _awake, 0.1)
    _watch(drv, stats, day, _asleep, 1.0)
    assert "gpu_temp" not in drv.settled.held["missing"] and drv.uploads == 1
    values, now = dict(settings.defaults()), {**stats, **_asleep(0)}
    if asks == "reconnect":
        drv.forget_picture()
    else:
        values["theme"] = "gkrellm"
        # A theme only looked at leaves what the panel's picture is drawn for as it was.
        drv.build_frame(values, now)
        assert "gpu_temp" not in drv.build_frame(dict(settings.defaults()), now).spec["missing"]
    drv.present(drv.build_frame(values, now))
    assert "gpu_temp" in drv.settled.held["missing"] and drv.uploads == 2
    assert "gpu_temp" in make_driver(FakePanel())._saved["held"]["missing"]


def test_the_card_of_the_picture_changes_only_for_a_measured_one(make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _two(True, False), 0.1)
    assert fields._gpu(drv.last_frame.stats)["name"] == "GPU a"
    _watch(drv, stats, day, _two(False, True), 0.07)
    assert fields._gpu(drv.last_frame.stats)["name"] == "GPU a"
    _watch(drv, stats, day, _two(False, True), 0.1)
    assert fields._gpu(drv.last_frame.stats)["name"] == "GPU b" and "gpu_temp" not in drv.settled.held["missing"]
    day[0] += settled.EVERY
    _watch(drv, stats, day, _two(True, False), 0.3)                    # never back to the one that slept
    assert fields._gpu(drv.last_frame.stats)["name"] == "GPU b"


def test_a_card_left_behind_returns_when_the_shown_one_is_removed(make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _two(True, False), 0.1)
    day[0] += settled.EVERY
    _watch(drv, stats, day, _two(False, True), 0.1)
    assert drv.settled.held["left"] == ["/a"] and drv.settled.held["card"]["id"] == "/b"
    alone = _awake(0)
    _watch(drv, stats, day, lambda t: alone, 0.2)
    assert drv.settled.held["card"]["id"] == "/b"                      # one picture a day all the same
    day[0] += settled.EVERY
    _watch(drv, stats, day, lambda t: alone, 0.1)
    assert fields._gpu(drv.last_frame.stats)["temp_value"] == 50.0
    assert drv.settled.held["card"]["id"] == "/a" and drv.settled.held["left"] == []
    day[0] += settled.EVERY
    changed = drv.settled.changed
    _watch(drv, stats, day, _two(True, True), 0.1)                     # the other is plugged in again
    assert drv.settled.held["card"]["id"] == "/a" and drv.settled.changed == changed


def test_a_measured_card_is_drawn_the_same_asleep(stats):
    """Whatever a theme prints for a value of the card that is not in the missing list."""
    held = settled.Settled({}, "kojiro")
    drawn = []
    for awake in (True, False):
        card = _card("/a", awake, **({"ppt": "60.0W", "video_engine": "VCN"} if awake else {}))
        shown = held.view(dict(stats, gpus=[card]), None, 0.0)
        drawn.append(fields.base_stats(shown, held.held["missing"]))
        assert kojiro_data.metric({"type": "encdec"}, drawn[-1]).big == "111%"
    assert fields._gpu(drawn[0]) == fields._gpu(drawn[1])


def _settle(held, stats, day, seconds):
    for _step in range(0, seconds, 10):
        day[0] += 10
        shown = held.view(stats, None, day[0])
    return shown


def test_names_and_sizes_the_telemetry_lost_stay_drawn(stats, day):
    held = settled.Settled({}, "kojiro")
    full = dict(stats, hostname="pc", ram_total_mb=16384, disk_total_gb=500.0,
                gpus=[_card("/a", True, video_engine="VCN")])
    held.view(full, None, day[0])
    poor = dict(full, hostname="", ram_total_mb=None, disk_total_gb=900.0, gpus=[_card("/a", False, video_engine=None)])
    shown = _settle(held, poor, day, 400)
    assert shown["disk_total_gb"] == 900.0                             # a new picture, without what was lost
    assert (shown["hostname"], shown["ram_total_mb"]) == ("pc", 16384)
    assert (fields._gpu(shown)["mem_total_mb"], fields._gpu(shown)["video_engine"]) == (8192, "VCN")


def test_a_change_that_comes_and_goes_is_not_drawn(stats, day):
    held = settled.Settled({}, "standard")
    small, large = dict(stats, disk_total_gb=500.0), dict(stats, disk_total_gb=900.0)
    held.view(small, None, day[0])
    for _turn in range(4):
        _settle(held, large, day, 200)
        assert _settle(held, small, day, 200)["disk_total_gb"] == 500.0
    assert held.changed == 0.0
    assert _settle(held, large, day, 400)["disk_total_gb"] == 900.0


def test_a_value_the_new_card_had_is_not_drawn_missing(stats, day):
    held = settled.Settled({}, "standard")
    held.view(dict(stats, gpus=[_card("/a", True)]), None, day[0])
    _settle(held, dict(stats, gpus=[_card("/b", True)]), day, 100)
    _settle(held, dict(stats, gpus=[_card("/b", True, temp_value=None)]), day, 300)
    assert held.held["card"]["id"] == "/b" and "gpu_temp" not in held.held["missing"]


def test_the_card_kojiro_names_is_the_one_of_the_layout_drawn():
    def widgets(index):
        gpu = kojiro_model.new_widget("gpu", "gpu-1")
        gpu["opts"]["index"] = index
        return [kojiro_model.new_widget("clock", "clock-1"), gpu]
    values = {"theme": "kojiro", "kojiro": {"layouts": {"landscape": widgets(1), "portrait": widgets(0)}}}
    assert fields.chosen_card(values) == 1
    values["kojiro"]["layouts"]["landscape"] = widgets(-1)
    assert fields.chosen_card(values) is None
    held = settled.Settled({}, "kojiro")
    cards = {"gpus": [_card("/a", True), _card("/b", False)]}
    assert fields._gpu(held.view(cards, 0, 0.0))["name"] == "GPU a"
    drawn = held.view(cards, 1, 1.0)
    assert drawn["gpus"][1]["name"] == "GPU b" and not drawn["gpus"][0]["path"]


class Computer:
    """Telemetry that changes at random: values that drop out, cards that sleep, wake, leave
    and trade places, totals that move. ``steady``: nothing changes any more."""

    OFTEN = {"value": 0.05, "card": 0.02, "present": 0.002, "order": 0.001, "total": 0.05}

    def __init__(self, rng):
        self.rng = rng
        self.steady = False
        self.total, self.order = 900.0, ["/a", "/b"]
        self.awake, self.present = {"/a": True, "/b": False}, {"/a": True, "/b": True}

    def sample(self, stats):
        rng, often = self.rng, dict.fromkeys(self.OFTEN, 0.0) if self.steady else self.OFTEN
        for path in self.awake:
            self.awake[path] ^= rng.random() < often["card"]
            self.present[path] ^= rng.random() < often["present"]
        if rng.random() < often["order"]:
            self.order.reverse()
        if rng.random() < often["total"]:
            self.total += rng.choice((-3, 0.1, 2))
        cards = [_card(path, self.awake[path]) for path in self.order if self.present[path]]
        for card in cards:
            for name in ("temp_value", "power_w", "clock_mhz"):
                if rng.random() < often["value"]:
                    card[name] = None
        changes = {"gpus": cards or [telemetry._empty_gpu()], "disk_total_gb": self.total, "cpu_power_w": 0.0}
        changes.update((name, None) for name in ("cpu_temp_value", "cpu_power_w", "cpu_freq_mhz", "swap_total_mb")
                       if rng.random() < often["value"])
        return {**stats, "cpu_temp_value": 50.0, "cpu_freq_mhz": 0.0, "swap_total_mb": 4096, **changes}


@pytest.mark.parametrize("seed, named", [(1, None), (2, None), (3, 0), (4, 1)])
def test_no_telemetry_sends_two_pictures_in_a_day(stats, day, seed, named):
    """Guards: flash wear: whatever the computer does, a picture nobody asked for a day at most."""
    rng, step, changes = random.Random(seed), 60, []
    computer = Computer(rng)
    values, now = dict(settings.defaults()), datetime.datetime(2026, 5, 4, 12)

    def key():
        shown = held.view(sample, named, day[0])
        return layout.key(layout.spec(values, shown, now, held.held["missing"]))
    held = settled.Settled({}, "standard")
    sample = computer.sample(stats)
    last = key()
    for minute in range(16 * 1440):
        day[0] += step
        computer.steady = minute > 14 * 1440
        if rng.random() < 0.003:                                       # the service starts again
            held = settled.Settled(json.loads(json.dumps(held.state())), "standard")
        sample = computer.sample(stats)
        if key() != last:
            last = key()
            changes.append(day[0])
    assert len(changes) > 5
    assert min(b - a for a, b in itertools.pairwise(changes)) >= settled.EVERY
    # At rest the picture has everything that is measured.
    shown = held.view(sample, named, day[0])
    assert not set(held.held["missing"]) - set(fields.missing(shown))
    assert fields.hardware(shown)["disk"] == round(computer.total)
    left = held.held["left"] if fields._gpu(shown)["path"] in [gpu["path"] for gpu in sample["gpus"]] else ()
    others = [gpu for gpu in sample["gpus"] if gpu["usage_known"] and gpu["path"] not in left]
    assert fields._gpu(shown).get("usage_known") or not others or named is not None


def test_a_clock_set_back_does_not_hold_the_picture(stats, day):
    held = settled.Settled({"changed": day[0] + 400 * settled.EVERY}, "standard")
    asleep, awake = ({**stats, **pattern(0)} for pattern in (_asleep, _awake))
    held.view(asleep, None, day[0])
    for _hour in range(26):
        day[0] += 3600
        held.view(awake, None, day[0])
    assert "gpu_temp" not in held.held["missing"]


def test_a_clock_once_ahead_holds_no_picture_of_a_computer_off_at_night(stats, day):
    asleep, awake = ({**stats, **pattern(0)} for pattern in (_asleep, _awake))
    held = settled.Settled({"changed": day[0] + 400 * settled.EVERY}, "standard")
    held.view(asleep, None, day[0])
    for _day in range(4):
        held = settled.Settled(json.loads(json.dumps(held.state())), "standard")
        for _minute in range(10 * 60):
            day[0] += 60
            held.view(awake, None, day[0])
        day[0] += 14 * 3600
    assert "gpu_temp" not in held.held["missing"]


def _ram(gigabytes):
    return lambda t: {**_awake(t), "ram_total_mb": 1024 * gigabytes}


def test_a_reconnection_gives_no_other_picture_that_day(make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _ram(32), 0.01)
    assert _watch(drv, stats, day, _ram(64), 0.1)[0] == 2
    drv.forget_picture()
    assert _watch(drv, stats, day, _ram(64), 0.01)[0] == 3            # asked for
    assert _watch(drv, stats, day, _ram(128), 1.0)[0] == 3
    day[0] += settled.EVERY
    assert _watch(drv, stats, day, _ram(128), 0.1)[0] == 4


def test_a_change_the_theme_does_not_draw_takes_an_hour_not_the_day(make_driver, stats, day, monkeypatch):
    captures, compiled = [], layout.compiled

    def count(*args):
        captures.append(day[0])
        return compiled(*args)
    monkeypatch.setattr(layout, "compiled", count)
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _ram(32), 0.01)
    assert _watch(drv, stats, day, lambda t: {**_ram(32)(t), "kernel": f"6.{t // 60}"}, 4.0)[0] == 1
    assert 4 <= len(captures) <= 6
    assert _watch(drv, stats, day, _ram(64), 1.1)[0] == 2
    again = make_driver(FakePanel())                                   # what was sent has the day, all the same
    assert _watch(again, stats, day, _ram(128), 20.0)[0] == 0


def test_an_upload_stopped_before_it_began_counts_for_the_day(make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _ram(32), 0.01)
    drv.on_progress = lambda _what: True                               # the service stops
    with pytest.raises(DisplayError, match="interrupted"):
        _watch(drv, stats, day, _ram(64), 0.1)
    again = make_driver(FakePanel())
    assert _watch(again, stats, day, _ram(128), 1.0)[0] == 1
    assert again.last_frame.stats["ram_total_mb"] == 64 * 1024


def test_a_state_file_without_a_key_is_a_new_start(make_driver, stats, day):
    drv = make_driver(FakePanel())
    _watch(drv, stats, day, _awake, 0.01)
    with open(drv.state_path, encoding="utf-8") as handle:
        state = json.load(handle)
    del state["held"]["card"]["name"], state["held"]["left"]
    for held in (state["held"], {**state["held"], "left": [], "card": "/a"}, {"theme": "standard"}):
        with open(drv.state_path, "w", encoding="utf-8") as handle:
            json.dump({**state, "held": held}, handle)
        again = make_driver(FakePanel())
        again.build_frame(dict(settings.defaults()), {**stats, **_awake(0)})
        assert again.settled.held["card"]["name"] == "GPU a"


def test_a_clock_that_starts_in_the_past_sends_no_picture_per_boot(stats, day, monkeypatch):
    """No battery clock: each boot is in 1970 until the network has told the time."""
    today, state, pictures = day[0], {"changed": day[0]}, 0
    clock = [today]
    monkeypatch.setattr(settled.time, "time", lambda: clock[0])
    for boot in range(4):
        held, before = settled.Settled(state, "standard"), state.get("held")
        for minute in range(45):
            day[0], today = 60.0 * minute, today + 60
            clock[0] = today if minute > 2 else day[0]
            held.view(dict(stats, ram_total_mb=8192 * (boot + 1)), None, day[0])
        state = json.loads(json.dumps(held.state()))
        pictures += before is not None and state["held"] != before
    assert pictures == 0


@pytest.mark.parametrize("theme_id", ["gkrellm", "brother_away"])
def test_only_values_the_theme_draws_send_a_picture(theme_id, make_driver, stats, day, tmp_path, monkeypatch):
    drv = make_driver(FakePanel())
    monkeypatch.setattr(layout, "compiled", CAPTURED)
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    keys, uploads = [], []
    for power, temperature in ((None, None), (20.0, None), (20.0, 50.0)):
        for _settled in range(2):
            frame = drv.build_frame(dict(settings.defaults(), theme=theme_id),
                                    dict(stats, cpu_power_w=power, cpu_temp_value=temperature))
            day[0] += settled.EVERY + 1
        drv.present(frame)
        keys.append(drv.picture.key)
        uploads.append(drv.uploads)
    assert len(set(keys)) == 3 and uploads == [1, 1, 2]


@pytest.mark.parametrize("celsius, fahrenheit", [(None, 0), (0.0, 32), (50.0, 122), (-20.0, 0)])
def test_temperatures_in_fahrenheit(celsius, fahrenheit):
    stats = {"cpu_temp_value": celsius, "gpus": [{"temp_value": celsius}]}
    for name in ("cpu_temp_f", "gpu_temp_f"):
        assert round(fields.binding_value({"cand": name, "part": "whole"}, stats)) == fahrenheit


def test_a_negative_temperature_is_zero_not_its_opposite():
    stats = {"cpu_temp_value": -12.0}
    for part in ("whole", "int", "tens", "ones"):
        assert fields.binding_value({"cand": "cpu_temp", "part": part}, stats) == 0


def test_values_stay_inside_what_the_picture_holds():
    assert fields.binding_value({"cand": "cpu_temp", "part": "whole", "max": 99}, {"cpu_temp_value": 105.0}) == 99


def test_media_values_follow_the_playing_track():
    from bsmd.displays.smartmonitor import fields
    now = time.monotonic()
    media = {"present": True, "status": "Playing", "position_us": 95_000_000, "position_mono": now - 10,
             "rate": 1.0, "length_us": 354_000_000, "volume": 65}
    stats = {"media": media}
    assert fields.binding_value({"cand": "media_min", "part": "whole"}, stats) == 1          # 1:45
    assert fields.binding_value({"cand": "media_sec", "part": "tens"}, stats) == 4
    assert fields.binding_value({"cand": "media_volume", "part": "pct"}, stats) == 65
    paused = {"media": dict(media, status="Paused")}
    assert fields.binding_value({"cand": "media_sec", "part": "ones"}, paused) == 5          # 1:35, not moving
    held = {"media": dict(media, rate=0.0)}
    assert fields.binding_value({"cand": "media_sec", "part": "tens"}, held) == 3
    assert fields.binding_value({"cand": "media_pct", "part": "pct"}, {"media": {"present": False}}) == 0


def test_player_spec_changes_with_media_and_optionally_with_songs(stats):
    base = dict(settings.defaults(), theme="big_media_player", sm_bmp_track_refresh=False)
    song = {"present": True, "title": "A", "artist": "B", "album": "C", "art": "x1"}
    idle = layout.spec(base, dict(stats, media={"present": False}))
    playing = layout.spec(base, dict(stats, media=song))
    assert layout.key(idle) != layout.key(playing)                                            # player <-> idle
    other = layout.spec(base, dict(stats, media=dict(song, title="Z")))
    assert layout.key(other) == layout.key(playing)                                           # songs: live only
    follow = dict(base, sm_bmp_track_refresh=True)
    assert layout.key(layout.spec(follow, dict(stats, media=song))) != \
        layout.key(layout.spec(follow, dict(stats, media=dict(song, title="Z"))))             # opt-in: every song


def test_media_changes_flash_at_most_every_two_minutes(make_driver, stats, monkeypatch):
    panel = FakePanel()
    drv = make_driver(panel)
    follow = dict(settings.defaults(), theme="big_media_player", sm_bmp_track_refresh=True)
    first = drv.build_frame(follow, dict(stats, media={"present": True, "title": "A"}))
    drv.present(first)
    assert drv.uploads == 1
    drv.present(drv.build_frame(follow, dict(stats, media={"present": True, "title": "B"})))
    assert drv.uploads == 1                                   # a new song 1 s later: no flash yet
    drv.last_flash -= sm_driver.MEDIA_REFLASH_MIN + 1
    second = drv.build_frame(follow, dict(stats, media={"present": True, "title": "B"}))
    assert sm_driver.SmartMonitorHid._media_only_change(drv.picture, second)


def test_brother_away_scenes_follow_the_clock_and_the_setting():
    base = dict(settings.defaults(), theme="brother_away")
    day = datetime.datetime(2026, 11, 8, 14, 0)
    first = layout.brother_away_scene(base, day)
    later = layout.brother_away_scene(base, day + datetime.timedelta(minutes=30))
    assert first["story"] in layout.BA_DAY_STORIES and first != later              # next scene after 30 min
    night = layout.brother_away_scene(base, datetime.datetime(2026, 11, 8, 23, 0))
    assert night["story"] in layout.BA_NIGHT_STORIES
    assert layout.brother_away_scene(dict(base, sm_ba_scene_minutes="0"), day) is None
    stats = {"hostname": "h"}
    assert layout.key(layout.spec(base, stats, day)) != \
        layout.key(layout.spec(base, stats, day + datetime.timedelta(minutes=30)))


def test_player_settings_keep_footer_and_player():
    from bsmd.displays.smartmonitor import capture
    adjusted = capture._player_settings({"bmp_tele_mode": "auto", "bmp_idle_mode": "theme"})
    assert adjusted["bmp_tele_mode"] == "always"
    assert adjusted["bmp_idle_mode"] == "screen"
    assert capture._player_settings({"bmp_tele_mode": "hidden"})["bmp_tele_mode"] == "hidden"


def test_spectrum_regroup_keeps_loudest_of_each_group():
    from bsmd.displays.smartmonitor import fields
    assert fields.regroup([0.1, 0.9, 0.2, 0.3, 0.8, 0.0], 3) == [0.9, 0.3, 0.8]
    assert fields.regroup([0.5], 0) == []
    assert len(fields.regroup([0.4] * 32, 12)) == 12


def test_spectrum_hint_ignores_the_song():
    a = {"theme": "big_media_player", "media": {"present": True, "track": "x"}}
    b = {"theme": "big_media_player", "hour": 3, "media": {"present": True, "length": False, "track": "y"}}
    assert layout._song_free_key(a) == layout._song_free_key(b)
    assert layout._song_free_key(a) != layout._song_free_key(dict(a, media={"present": False}))


def test_a_song_starting_shows_the_player_without_the_long_wait(make_driver, stats):
    drv = make_driver(FakePanel())
    plain = dict(settings.defaults(), theme="big_media_player", sm_bmp_track_refresh=False)
    drv.present(drv.build_frame(plain, dict(stats, media={"present": False})))
    drv.last_flash -= sm_driver.MEDIA_TRACK_MIN + 1             # the service just started, then music
    playing = drv.build_frame(plain, dict(stats, media={"present": True, "title": "A"}))
    drv.present(playing)
    assert drv.picture.source_key == playing.key
    drv.last_flash -= sm_driver.MEDIA_TRACK_MIN + 1
    stopped = drv.build_frame(plain, dict(stats, media={"present": False}))
    drv.present(stopped)
    assert drv.picture.source_key == playing.key                # stopping still waits the long interval


def test_cover_and_title_of_every_song_is_on_by_default():
    assert settings.defaults()["sm_bmp_track_refresh"] is True


def test_new_pictures_are_captured_while_the_current_one_stays_live(make_driver, stats, monkeypatch):
    monkeypatch.setattr(sm_driver, "FLASH_SETTLE", 0.0)
    drv = make_driver(FakePanel())
    drv.background_capture = True
    base = dict(settings.defaults(), brightness=40)
    first = drv.build_frame(base, stats)
    drv.present(first)                               # no picture yet: captured right away
    assert drv.picture.source_key == first.key
    other = drv.build_frame(dict(base, theme="big_media_player", sm_bmp_track_refresh=False), stats)
    drv.present(other)                               # captured in the background...
    assert drv.picture.source_key == first.key       # ...the current picture keeps going
    drv._job["done"].wait(30)
    drv.present(other)
    assert drv.picture.source_key == other.key


def test_one_capture_runs_at_a_time_and_waits_for_its_data(make_driver, stats, monkeypatch):
    monkeypatch.setattr(sm_driver, "FLASH_SETTLE", 0.0)
    drv = make_driver(FakePanel())
    base = dict(settings.defaults(), brightness=40)
    drv.present(drv.build_frame(base, stats))
    drv.background_capture = True
    release, started, dashboard = threading.Event(), [], layout.compiled

    def slow(theme_spec, settings_, stats_, progress=None):
        started.append(settings_["theme"])
        release.wait(10)
        return dashboard(theme_spec, settings_, stats_, progress)
    monkeypatch.setattr(layout, "compiled", slow)
    monkeypatch.setattr(sm_driver, "_lacks_data", lambda _settings, _stats: True)
    drv.present(drv.build_frame(dict(base, theme="kojiro"), stats))
    assert drv._job is None
    monkeypatch.setattr(sm_driver, "_lacks_data", lambda _settings, _stats: False)
    for theme_id in ("gkrellm", "planet", "old_computer"):
        drv.present(drv.build_frame(dict(base, theme=theme_id), stats))
    release.set()
    assert drv._job["done"].wait(10) and started == ["gkrellm"]


def test_a_computer_without_fans_gets_the_themes_that_have_one(make_driver, stats, monkeypatch):
    clock, asked = [1000.0], []
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: clock[0])
    drv = make_driver(FakePanel())
    drv.precapture = False
    base, stats = settings.defaults(), dict(stats, fans=[])
    drv.present(drv.build_frame(base, stats))
    drv.background_capture = True
    dashboard = layout.compiled
    monkeypatch.setattr(layout, "compiled", lambda spec, *rest: asked.append(spec["theme"]) or dashboard(spec, *rest))
    clock[0] += 60.0
    for _second in range(int(sm_driver.DATA_WAIT) - 1):
        drv.present(drv.build_frame(dict(base, theme="kojiro"), stats))
        clock[0] += 1.0
    assert asked == []                                                 # the fans may still be on their way
    clock[0] += 2.0
    drv.present(drv.build_frame(dict(base, theme="kojiro"), stats))
    assert drv._job["done"].wait(30) and asked == ["kojiro"]


def test_a_theme_left_before_its_data_came_waits_again(make_driver, stats, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: clock[0])
    drv = make_driver(FakePanel())
    drv.precapture = False
    base, stats = settings.defaults(), dict(stats, fans=[])
    for theme in (base["theme"], "kojiro", base["theme"], "kojiro"):
        drv.present(drv.build_frame(dict(base, theme=theme), stats))
        drv.background_capture = True
        clock[0] += 60.0
    assert drv._job is None


def test_media_hub_starts_once_when_sessions_ask_together(tmp_path, monkeypatch):
    import threading as th
    from bsmd.media import hub as hub_mod
    created = []

    class SlowHub:
        def __init__(self, path, on_change=None, clock=None, on_presence=None):
            created.append(self)
            self.server = type("S", (), {"error": None})()

        def start(self):
            time.sleep(0.2)                       # the window two threads used to race in
            return len(created) == 1

        def stop(self):
            pass
    monkeypatch.setattr(hub_mod, "MediaHub", SlowHub)
    store_ = settings.SettingsStore(str(tmp_path / "s.json"))
    app = runtime.Runtime(store_, simulate=None, status_file=str(tmp_path / "run" / "status.json"),
                          state_directory=str(tmp_path / "state"), scan=lambda: [])
    threads = [th.Thread(target=app._start_media_hub) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1 and app.media_hub is created[0]


def test_a_new_picture_waits_until_the_settings_stop_changing(make_driver, stats, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: clock[0])
    drv = make_driver(FakePanel())
    drv.background_capture = True
    drv.precapture = False
    base = dict(settings.defaults(), brightness=40)
    drv.present(drv.build_frame(base, stats))
    clock[0] += 60.0
    picked = drv.build_frame(dict(base, theme="big_media_player"), stats)
    drv.present(picked)                              # another theme picked: captured at once
    assert drv._job is not None and drv._job["key"] == picked.key
    drv._job["done"].wait(30)
    drv.present(picked)
    flashed = drv.flashed
    for skin in ("a", "b", "c"):                     # then edited: a new picture every second
        clock[0] += 1.0
        editing = drv.build_frame(dict(base, theme="big_media_player", bmp_skin=skin), stats)
        drv.present(editing)
        assert drv._job is None and drv.flashed == flashed
    clock[0] += sm_driver.FLASH_SETTLE + 0.1          # quiet: now it is captured
    drv.present(editing)
    assert drv._job is not None and drv._job["key"] == editing.key
    drv._job["done"].wait(30)


def test_other_themes_are_adapted_ahead_after_a_switch(make_driver, stats, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: clock[0])
    drv = make_driver(FakePanel())
    drv._started = clock[0]
    adapted = []
    monkeypatch.setattr(layout, "is_cached", lambda spec: spec["theme"] == "planet")
    original = layout.compiled
    monkeypatch.setattr(layout, "compiled", lambda spec, s, st, progress=None:
                        adapted.append(spec["theme"]) or original(spec, s, st, progress))
    base = dict(settings.defaults(), brightness=40)

    def quiet(values):
        drv.present(drv.build_frame(values, stats))
        adapted.clear()
        clock[0] += sm_driver.PRECAPTURE_IDLE + 1
        drv.present(drv.build_frame(values, stats))
        if drv._pre is not None:
            drv._pre.join(60)
        return set(adapted)
    assert quiet(base) == set() and quiet(dict(base, std_scheme="nord")) == set()    # no switch in this run
    from bsmd.displays.smartmonitor import capture
    switched = dict(base, theme="gkrellm")
    expected = set(capture.THEME_OPTIONS) - {"gkrellm", "planet"}
    if sm_driver._lacks_data(dict(base, theme="kojiro"), stats):
        expected.discard("kojiro")                   # its fans are not sampled yet
    assert quiet(switched) == expected
    assert quiet(dict(switched, brightness=50)) == set()                             # once per switch


class SilentPanel(FakePanel):
    """A panel whose upload was cut after its theme was erased: takes reports, answers nothing."""

    def _handle(self, payload):
        return


def test_a_panel_silent_after_an_interrupted_upload_asks_to_be_replugged(make_driver, stats, monkeypatch, clock):
    from bsmd.displays.base import NEEDS_REPLUG
    monkeypatch.setattr(sm_driver, "ACK_TIMEOUT", 0.05)
    monkeypatch.setattr(sm_driver, "REENUMERATE_WAIT", 0.05)
    monkeypatch.setattr(sm_driver, "usb_address", lambda _path, sysfs=None: "3:4")
    monkeypatch.setattr(sm_driver, "_STUCK", {})
    monkeypatch.setattr(sm_driver.SmartMonitorHid, "_ask_ymodem", lambda self, timeout: False)
    drv = make_driver(SilentPanel())
    with pytest.raises(DisplayError) as caught:
        drv.present(drv.build_frame(dict(settings.defaults()), stats))
    assert caught.value.kind == NEEDS_REPLUG
    drv.hid = FakePanel()
    with pytest.raises(DisplayError) as caught:      # no more tries until it is plugged in again
        drv.open()
    assert caught.value.kind == NEEDS_REPLUG


class ResetStuckPanel(FakePanel):
    """A panel after a USB reset: every write times out in the kernel."""

    def write(self, data):
        import errno
        raise DisplayError("io", "write: timed out", OSError(errno.ETIMEDOUT, "Connection timed out"))


def test_a_panel_stuck_after_a_usb_reset_asks_to_be_replugged(tmp_path, monkeypatch):
    from bsmd.displays.base import NEEDS_REPLUG
    address = ["1:5"]
    monkeypatch.setattr(sm_driver, "usb_address", lambda _path, sysfs=None: address[0])
    monkeypatch.setattr(sm_driver, "_STUCK", {})
    drv = sm_driver.SmartMonitorHid("/dev/hidraw-fake", "1-1", state_path=str(tmp_path / "state.json"))
    drv.hid = panel = ResetStuckPanel()
    with pytest.raises(DisplayError) as caught:
        drv.open()
    assert caught.value.kind == NEEDS_REPLUG and panel.fd is None
    opens = panel.opens
    with pytest.raises(DisplayError) as caught:      # same USB address: no 5 s write again
        drv.open()
    assert caught.value.kind == NEEDS_REPLUG and panel.opens == opens
    address[0] = "1:6"                               # replugged: a new address, tried again
    drv.hid = FakePanel()
    drv.open()
    assert "1-1" not in sm_driver._STUCK


def test_fans_are_live_values_found_by_id():
    from bsmd.displays.smartmonitor import fields
    fans = [{"id": "amdgpu/fan1", "label": "fan1", "chip": "amdgpu", "rpm": 1450, "percent": 28.0},
            {"id": "nct6793/fan1", "label": "fan1", "chip": "nct6793", "rpm": 0, "percent": 30.0},
            {"id": "nct6793/fan2", "label": "fan2", "chip": "nct6793", "rpm": 1378, "percent": 62.7}]
    try:
        base = fields.base_stats({"fans": fans})
        names = fields.FIELDS["fan"][2]
        assert "fan_rpm:nct6793/fan2" in names and "fan_pct:amdgpu/fan1" in names
        variant = dict(base, **fields.FIELDS["fan"][1][1](base))
        values = {n: (fields.candidate_value(n, base), fields.candidate_value(n, variant)) for n in names}
        rpm_pairs = [v for n, v in values.items() if n.startswith(fields.FAN_RPM) and v[0]]
        assert len(set(rpm_pairs)) == len(rpm_pairs) == 2           # each spinning fan is told apart
        assert values["fan_rpm:nct6793/fan1"] == (0.0, 0.0)          # a stopped fan stays stopped
        assert fields.PERCENT["fan"][1] == "fan_pct:nct6793/fan2"    # "auto": the motherboard fan
        assert "fans" not in fields.noise(base)
        live = {"fans": [dict(f, rpm=f["rpm"] + 5) for f in fans]}
        binding = {"cand": "fan_rpm:nct6793/fan2", "part": "whole"}
        assert fields.binding_value(binding, live) == 1383
        assert fields.binding_value({"cand": "fan_rpm:gone/fan9", "part": "whole"}, live) == 0
    finally:
        fields.set_fans([])
    assert "fan" not in fields.FIELDS


def test_kojiro_auto_fan_prefers_the_computer_fan():
    from bsmd.kojiro import data
    fans = [{"id": "amdgpu/fan1", "label": "fan1", "chip": "amdgpu", "rpm": 1450},
            {"id": "nct6793/fan2", "label": "fan2", "chip": "nct6793", "rpm": 1378}]
    assert data._fan({"fans": fans}, "auto")["id"] == "nct6793/fan2"
    labelled = fans + [{"id": "it87/CPU Fan", "label": "CPU Fan", "chip": "it87", "rpm": 900}]
    assert data._fan({"fans": labelled}, "auto")["id"] == "it87/CPU Fan"
    assert data._fan({"fans": fans[:1]}, "auto")["id"] == "amdgpu/fan1"   # only the GPU's: still shown


def test_telemetry_displays_ask_the_collector_for_what_kojiro_shows():
    config = settings.kojiro_defaults()
    widgets = config["layouts"]["landscape"]
    if not any(w["type"] == "fan" for w in widgets):
        widgets.append(dict(widgets[0], id="fan-9", type="fan", opts={"fan": "auto"}, visible=True))
    needs = runtime._telemetry_needs({"theme": "kojiro", "kojiro": config, "orientation": "horizontal"})
    assert needs["fans"] is True
    assert runtime._telemetry_needs({"theme": "standard"}) is None


def test_live_values_go_out_fast_while_a_song_plays_every_value_every_time(make_driver, stats, monkeypatch):
    clock = [500.0]
    monkeypatch.setattr(sm_driver.time, "monotonic", lambda: clock[0])
    panel = FakePanel()
    drv = make_driver(panel)
    base = dict(settings.defaults(), brightness=40)
    drv.present(drv.build_frame(base, stats))
    assert drv.frame_interval(dict(base, theme="big_media_player")) == sm_driver.IDLE_INTERVAL
    panel.writes.clear()
    clock[0] += 0.2
    frame = drv.build_frame(base, stats)
    drv.present(frame)                                   # nothing changed: every value anyway
    sent = sum(w[1] for w in panel.writes if w[0] == protocol.SENSOR)
    assert sent == len(frame.values) and not any(w[0] == protocol.DATETIME for w in panel.writes)
    panel.writes.clear()
    clock[0] += 1.0
    drv.present(frame)                                   # a second later: the clock too
    assert panel.writes[0][0] == protocol.DATETIME
    playing = dict(stats, media={"present": True, "status": "Playing"})
    drv.present(drv.build_frame(dict(base, theme="standard"), playing))
    for profile, interval in sm_driver.MEDIA_INTERVAL.items():
        assert drv.frame_interval({"theme": "big_media_player", "performance_profile": profile}) == interval
    assert drv.frame_interval({"theme": "standard"}) == sm_driver.IDLE_INTERVAL


def test_resource_caches_survive_a_capture_render():
    from bsmd.displays.smartmonitor import capture
    from bsmd.kojiro import draw
    from bsmd import legacy_themes
    draw.font_file("default", False)
    legacy_themes.ICON_CACHE["probe"] = "kept"
    legacy_themes._TEXT_PROBE_CACHE = {"x": 1}
    try:
        capture._clear_theme_caches()
        assert draw.font_file.cache_info().currsize >= 1
        assert legacy_themes.ICON_CACHE.get("probe") == "kept"
        assert legacy_themes._TEXT_PROBE_CACHE == {}       # drawing caches are still emptied
    finally:
        legacy_themes.ICON_CACHE.pop("probe", None)
        del legacy_themes._TEXT_PROBE_CACHE


def test_kojiro_is_not_adapted_ahead_without_its_fans():
    config = settings.kojiro_defaults()
    widgets = config["layouts"]["landscape"]
    if not any(w["type"] == "fan" for w in widgets):
        widgets.append(dict(widgets[0], id="fan-9", type="fan", opts={"fan": "auto"}, visible=True))
    wanted = {"theme": "kojiro", "kojiro": config, "orientation": "horizontal"}
    assert sm_driver._lacks_data(wanted, {"fans": []}) is True
    assert sm_driver._lacks_data(wanted, {"fans": [{"id": "nct6793/fan2", "rpm": 1300}]}) is False
    assert sm_driver._lacks_data({"theme": "standard"}, {}) is False


def test_standard_process_list_is_a_snapshot_renewed_every_n_minutes(stats):
    base = dict(settings.defaults(), theme="standard")
    assert settings.defaults()["sm_std_processes"] == "0"
    off = layout.spec(base, stats, datetime.datetime(2026, 11, 20, 12, 0))
    assert "procs" not in off
    on = dict(base, sm_std_processes="30")
    first = layout.spec(on, stats, datetime.datetime(2026, 11, 20, 12, 1))
    same = layout.spec(on, stats, datetime.datetime(2026, 11, 20, 12, 29))
    later = layout.spec(on, stats, datetime.datetime(2026, 11, 20, 12, 31))
    assert layout.key(first) == layout.key(same) != layout.key(later)
    from bsmd.displays.smartmonitor import capture
    assert capture._standard_settings(on)["std_side_panel"] == "processes"
    assert capture._standard_settings(dict(base, std_side_panel="graphs"))["std_side_panel"] == "graphs"
    assert capture._standard_settings(dict(base, std_side_panel="processes"))["std_side_panel"] == "none"
    needs = runtime._telemetry_needs(on)
    assert needs["processes"] is True and runtime._telemetry_needs(base) is None
    assert sm_driver._lacks_data(on, {"procs": []}) is True
    assert sm_driver._lacks_data(on, {"procs": [{"name": "x"}]}) is False


def test_history_graphs_are_never_frozen_in_the_picture():
    from bsmd.displays.smartmonitor import capture, fields
    assert {"standard", "gkrellm"} <= capture.HISTORY_THEMES and "old_computer" not in capture.HISTORY_THEMES
    stats = {"gpus": [{"path": "g", "percent": 30, "usage_history": [5, 60, 40], "mem_history": [10, 20, 30]}]}
    noise = fields.noise(fields.base_stats(stats))
    assert noise[fields.HISTORY_LEVEL] != 0                          # moved: whatever follows it is left out
    assert noise["gpus"][0]["usage_history"] != [5, 60, 40]


def test_standard_graphs_side_panel_keeps_its_values_live(stats, tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    layout._MEMORY.clear()
    plain = dict(settings.defaults(), theme="standard", std_side_panel="none")
    graphs = dict(plain, std_side_panel="graphs")
    without = layout.compiled(layout.spec(plain, stats), plain, stats)
    with_graphs = layout.compiled(layout.spec(graphs, stats), graphs, stats)
    assert with_graphs.bindings and with_graphs.data != without.data
    numbers = [r for r in imgdat.parse(with_graphs.data) if r["type"] == imgdat.NUMBER]
    assert len(numbers) > len([r for r in imgdat.parse(without.data) if r["type"] == imgdat.NUMBER])


def test_planet_globe_turns_every_n_minutes_at_the_real_time(stats):
    base = dict(settings.defaults(), theme="planet")
    assert settings.defaults()["sm_planet_minutes"] == "180"
    when = datetime.datetime(2026, 11, 20, 14, 10, tzinfo=datetime.timezone.utc)
    half = dict(base, sm_planet_minutes="30")
    a = layout.spec(half, stats, when)
    b = layout.spec(half, stats, when + datetime.timedelta(minutes=15))
    c = layout.spec(half, stats, when + datetime.timedelta(minutes=25))
    assert a["astronomy"] == b["astronomy"] != c["astronomy"]
    assert datetime.datetime.fromisoformat(a["astronomy"]) == datetime.datetime(2026, 11, 20, 14, 15,
                                                                                tzinfo=datetime.timezone.utc)
    slow = layout.spec(base, stats, when)
    assert datetime.datetime.fromisoformat(slow["astronomy"]).hour == 13    # 12:00-15:00, middle 13:30


def test_active_gpu_clock_power_and_encoder_are_live_not_noise():
    from bsmd.displays.smartmonitor import fields
    stats = {"active_gpu_idx": 0, "gpus": [{"path": "a", "clock_mhz": 200, "power_w": 8, "enc_percent": 0},
                                           {"path": "b", "clock_mhz": 300}]}
    noise = fields.noise(stats)
    assert noise["gpus"][0]["clock_mhz"] == 200 and noise["gpus"][0]["power_w"] == 8
    assert noise["gpus"][1]["clock_mhz"] != 300                        # another GPU's: left out


def test_planet_reads_the_cpu_frequency_from_the_collector(monkeypatch):
    from bsmd import legacy_themes, telemetry
    monkeypatch.setitem(telemetry.SYSTEM_STATS, "cpu_freq_mhz", 3814.0)
    monkeypatch.setattr(legacy_themes.psutil, "cpu_freq", lambda: pytest.fail("the collector's value is used"))
    legacy_themes.render_dashboard_planet(480, 320, dict(settings.defaults(), theme="planet"))


def test_values_not_on_screen_beat_repeats_and_large_decimals():
    from bsmd.displays.smartmonitor import capture
    sel = capture.Capture.__new__(capture.Capture)
    sel.scene = type("S", (), {"base": {"gpus": [{"path": "g", "clock_mhz": 1768.0}], "cpu_percent": 7.0,
                                         "net_rx_mbps": 0.3}})()

    def number(cand, part="whole"):
        return imgdat.Number(0, (0, 0, 10, 9), (255, 255, 255), imgdat.Atlas((1,) * 12, 1, bytes(12)))
    items = []
    for _ in range(capture.MAX_NUMBERS - 4):                         # a screen almost full of clocks
        items.append((0, number("hour"), {"cand": "hour", "part": "whole"}, 0))
    items += [(0, number("hour"), {"cand": "hour", "part": "whole"}, 1),          # a repeat
              (46, number("gpu_clock"), {"cand": "gpu_clock", "part": "int"}, 2),
              (46, number("gpu_clock"), {"cand": "gpu_clock", "part": "frac", "decimals": 1}, 2),
              (34, number("net"), {"cand": "net_rx_mbps", "part": "int"}, 3),
              (34, number("net"), {"cand": "net_rx_mbps", "part": "frac", "decimals": 1}, 3),
              (20, number("gpu"), {"cand": "cpu_percent", "part": "whole"}, 4)]
    kept, dropped = sel._select_once(items)
    kept_parts = {(k[2]["cand"], k[2]["part"], k[3]) for k in kept}
    assert ("net_rx_mbps", "frac", 3) in kept_parts                  # 0.3 keeps its decimal
    assert ("gpu_clock", "int", 2) in kept_parts and ("cpu_percent", "whole", 4) in kept_parts
    assert ("gpu_clock", "frac", 2) not in kept_parts and ("hour", "whole", 1) not in kept_parts


def test_an_hour_keeps_its_zero_unless_that_brings_another_value():
    from bsmd.displays.smartmonitor import capture

    def digit(cand, part, compact, text):
        number = imgdat.Number(0, (0, 0, 10, 9), (255, 255, 255), imgdat.Atlas((1,) * 12, 1, bytes(12)))
        number.compact = compact
        return (text, number, {"cand": cand, "part": part}, text)
    clock = [digit("hour", "tens", (0, 0, 20, 9), 0), digit("hour", "ones", None, 0)]
    sel = capture.Capture.__new__(capture.Capture)
    sel.scene = type("S", (), {"base": {}})()

    def parts(room, *others):
        full = [digit(f"cpu_{k}", "whole", False, k + 1) for k in range(capture.MAX_CHANNELS - room)]
        kept, _dropped = sel._select(clock + full + list(others))
        return {(item[2]["cand"], item[2]["part"]) for item in kept}
    footer = [digit("uptime_hours_mod", "tens", (0, 0, 20, 9), 90), digit("uptime_hours_mod", "ones", None, 90),
              *(digit(f"load{k}", "whole", False, 90) for k in range(3))]
    assert ("hour", "tens") in parts(3, *footer)                       # no room for the line either way: 04:20
    assert {("hour", "whole"), ("procs", "whole")} <= parts(2, digit("procs", "whole", False, 90))


def test_two_decimals_keep_their_leading_zero():
    from bsmd.displays.smartmonitor import fields
    binding = {"cand": "ram_used_pct", "decimals": 2, "part": "frac_digit"}
    stats = {"ram_used_mb": 6409.0, "ram_total_mb": 10000.0}                 # 64.09 %
    assert [fields.binding_value(dict(binding, digit=d), stats) for d in (0, 1)] == [0, 9]
    assert fields.binding_value({"cand": "ram_used_pct", "decimals": 2, "part": "int"}, stats) == 64


def test_capture_date_is_drawn_and_renewed_daily(stats):
    base = dict(settings.defaults(), theme="standard")
    today = layout.spec(base, stats, datetime.datetime(2026, 11, 20, 23, 59))
    tomorrow = layout.spec(base, stats, datetime.datetime(2026, 11, 21, 0, 0))
    assert today["date"] == "2026-11-20" and layout.key(today) != layout.key(tomorrow)
    from bsmd.displays.smartmonitor import fields
    saved = fields.T0, fields.T1
    try:
        fields.set_date(datetime.date(2026, 11, 20))
        assert fields.T0.date() == fields.T1.date() == datetime.date(2026, 11, 20)
        assert fields.T0.time() != fields.T1.time()
    finally:
        fields.T0, fields.T1 = saved


def test_gkrellm_cpu_split_and_interfaces_are_live_fields():
    from bsmd.displays.smartmonitor import fields
    stats = {"net_ifaces": {"enp6s0": {"rx": 0.2, "tx": 2.9, "rx_history": [1, 2]}, "lo": {"rx": 0, "tx": 0}}}
    try:
        base = fields.base_stats(stats)
        names = fields.FIELDS["iface"][2]
        assert "iface_rx:enp6s0" in names and "iface_tx:lo" in names
        variant = dict(base, **fields.FIELDS["iface"][1][1](base))
        assert fields.candidate_value("iface_rx:enp6s0", base) != fields.candidate_value("iface_rx:enp6s0", variant)
        assert fields.candidate_value("iface_rx:enp6s0", base) >= 1                  # "2.9M": the M unit
        assert "cpu_user" in fields.FIELDS["cpu_split"][2]
        assert fields.noise(base)["net_ifaces"]["enp6s0"]["rx_history"] == [70, 70]   # graphs: never frozen
    finally:
        fields.set_ifaces({})


def _panel_overflows(translate):
    """Dashboard captions that would not fit the 480x320 panel with ``translate``."""
    font = lambda size: layout._font(layout.SANS_BOLD, size)  # noqa: E731
    caption, title = font(11), font(15)
    card_w = (layout.SIZE[0] - 8 * 2 - 8) // 2
    mid = layout.digit_atlas(17).widths[0]
    unit = layout.word_atlas(layout.UNITS, 12).widths[0]
    label = translate
    column = card_w // 2 - 6 - 12                     # one of the two captions of a card
    problems = []
    for msgid in ("USAGE %", "TEMP °C", "TEMP °F", "USED GB", "UPTIME h", "LOAD %"):
        if caption.getlength(label(msgid)) > column:
            problems.append(msgid)
    for msgid in ("DOWN", "UP"):
        if caption.getlength(label(msgid)) + 5 + unit > column:
            problems.append(msgid)
    for head, corner, digits in (("SYSTEM", "DISK MB/s", 4), ("MEMORY", "SWAP %", 3), ("NETWORK", "DISK %", 3)):
        title_end = 12 + title.getlength(label(head)) + 4      # 4 px between title and corner
        corner_start = card_w - 12 - mid * digits - 6 - caption.getlength(label(corner))
        if title_end > corner_start:
            problems.append(f"{head} + {corner}")
    return problems


def test_dashboard_captions_fit_the_panel_in_every_catalog(tmp_path):
    import gettext
    import subprocess
    locale_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locale")
    assert not _panel_overflows(lambda message: message)
    failures = {}
    for name in sorted(os.listdir(locale_dir)):
        if not name.endswith(".po"):
            continue
        mo = tmp_path / (name[:-3] + ".mo")
        subprocess.run(["msgfmt", "-o", str(mo), os.path.join(locale_dir, name)], check=True)
        with open(mo, "rb") as handle:
            catalog = gettext.GNUTranslations(handle)
        problems = _panel_overflows(catalog.gettext)
        if problems:
            failures[name] = problems
    assert not failures
