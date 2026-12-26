import itertools
import os
import re
import threading
import time
import types

import pytest
from PIL import Image

import fakes
from bsmd import drivers
from bsmd.displays import transport


def make_ax206(width=480, height=320):
    device = fakes.FakeAX206Device(width, height)
    driver = drivers.AX206(usb_module=fakes.fake_usb(device))
    return driver, device


def test_ax206_open_detects_resolution():
    driver, _device = make_ax206(800, 480)
    info = driver.open()
    assert (info.width, info.height) == (800, 480)
    assert driver.native_size == (800, 480)


def test_ax206_absent_raises_not_found():
    module = fakes.fake_usb(None)
    with pytest.raises(drivers.DisplayError) as error:
        drivers.AX206(usb_module=module).open()
    assert error.value.kind == drivers.NOT_FOUND


def test_ax206_full_then_partial_blit():
    driver, device = make_ax206()
    driver.open()
    image = Image.new("RGB", (480, 320), (10, 20, 30))
    first = driver.present(image)
    assert first.full and device.blits[-1][:4] == (0, 0, 480, 320)
    image.putpixel((479, 319), (255, 255, 255))
    second = driver.present(image)
    assert not second.full and device.blits[-1][:4] == (448, 304, 480, 320)
    assert second.bytes == 32 * 16 * 2
    assert driver.present(image).bytes == 0  # unchanged: nothing is sent


def test_ax206_disconnect_is_reported_not_swallowed():
    driver, device = make_ax206()
    driver.open()
    driver.present(Image.new("RGB", (480, 320)))
    device.faults = [fakes.ENODEV]
    with pytest.raises(drivers.DisplayError) as error:
        driver.present(Image.new("RGB", (480, 320), (100, 100, 100)))
    assert error.value.kind == drivers.DISCONNECTED
    assert driver._prev is None  # next frame is sent in full


@pytest.mark.parametrize("fault,kind", [(fakes.ETIMEDOUT, drivers.TIMEOUT), (fakes.EIO, drivers.IO)])
def test_ax206_error_classification(fault, kind):
    driver, device = make_ax206()
    driver.open()
    device.faults = [fault]
    with pytest.raises(drivers.DisplayError) as error:
        driver.set_brightness(50)
    assert error.value.kind == kind


def test_ax206_brightness_mapping():
    assert [drivers.brightness_to_ax206(p) for p in (0, 10, 50, 70, 100)] == [0, 1, 3, 5, 7]
    driver, device = make_ax206()
    driver.open()
    driver.set_brightness(100)
    assert device.brightness == 7


def test_ax206_bad_csw_is_protocol_error():
    driver, device = make_ax206()
    driver.open()
    device.read = lambda *a, **k: b"XXXX" + bytes(9)
    with pytest.raises(drivers.DisplayError) as error:
        driver.set_brightness(10)
    assert error.value.kind == drivers.PROTOCOL


def test_ax206_failed_command_is_not_taken_as_done():
    driver, device = make_ax206()
    driver.open()
    driver.present(Image.new("RGB", (480, 320)))
    read = device.read
    device.read = lambda endpoint, length, timeout=None: read(endpoint, length)[:12] + b"\x01"
    with pytest.raises(drivers.DisplayError) as error:
        driver.present(Image.new("RGB", (480, 320), (9, 90, 200)))
    assert error.value.kind == drivers.PROTOCOL and driver._prev is None


@pytest.mark.parametrize("width,height", [(2049, 480), (480, 2049), (0, 320)])
def test_ax206_impossible_size_is_refused(width, height):
    driver, _device = make_ax206(width, height)
    with pytest.raises(drivers.DisplayError) as error:
        driver.open()
    assert error.value.kind == drivers.PROTOCOL and driver.dev is None


def test_ax206_never_touches_another_device():
    driver, device = make_ax206()
    device.idProduct = 0x0103
    with pytest.raises(drivers.DisplayError) as error:
        driver.open()
    assert error.value.kind == drivers.PROTOCOL and not device.writes
    device.idProduct = driver.PID
    driver.open()
    device.idProduct = 0x0103
    assert not driver.reset_port() and not device.reset_called


def test_ax206_probe_notices_another_panel():
    driver, device = make_ax206()
    driver.open()
    driver.probe()
    device.width = 800
    with pytest.raises(drivers.DisplayError) as error:
        driver.probe()
    assert error.value.kind == drivers.PROTOCOL


def ax206_with_a_late_status(monkeypatch):
    """A panel that holds the answer of a command whose wait ran out."""
    monkeypatch.setattr(drivers.AX206, "_tags", itertools.count(7))
    driver, device = make_ax206()
    driver.open()
    device.held = []
    with pytest.raises(drivers.DisplayError) as error:
        driver.set_brightness(10)
    assert error.value.kind == drivers.TIMEOUT
    device.held[0] = device.held[0][:12] + b"\x01"              # that command failed, the next will not
    return driver, device


@pytest.mark.parametrize("arrives", ["before the next command", "after the reopen", "after a restart"])
def test_ax206_late_status_is_not_an_answer(arrives, monkeypatch):
    driver, device = ax206_with_a_late_status(monkeypatch)
    if arrives == "before the next command":
        device.release()
        driver.set_brightness(50)
        assert device.brightness == 3
    elif arrives == "after a restart":                          # a new process counts its tags from 1
        monkeypatch.setattr(drivers.AX206, "_tags", itertools.count(1))
        device.release()
    driver.close()
    driver = drivers.AX206(usb_module=fakes.fake_usb(device))
    if arrives == "after the reopen":
        drain, driver._drain = driver._drain, lambda: (drain(), device.release())
    info = driver.open()
    assert (info.width, info.height) == (480, 320)
    driver.set_brightness(100)
    assert device.brightness == 7


def test_ax206_only_old_statuses_are_an_error():
    driver, device = make_ax206()
    driver.open()
    device.read = lambda endpoint, length, timeout=None: b"USBS" + (1).to_bytes(4, "little") + bytes(5)
    with pytest.raises(drivers.DisplayError) as error:
        driver.set_brightness(10)
    assert error.value.kind == drivers.PROTOCOL


def make_turing():
    from bsmd.displays.transport import SerialTransport
    fakes.FakeSerial.instances.clear()
    transport = SerialTransport("/dev/null", serial_module=fakes.fake_serial_module()).open()
    return drivers.TuringSmartScreen("/dev/null", transport=transport)


def test_turing_uses_write_timeout_and_exclusive_port():
    driver = make_turing()
    info = driver.open()
    port = fakes.FakeSerial.instances[-1]
    assert port.write_timeout and port.write_timeout > 0
    assert port.exclusive and port.rtscts
    assert (info.width, info.height) == (480, 320)


def test_turing_write_timeout_becomes_display_error():
    driver = make_turing()
    driver.open()
    driver.transport.ser.faults = [fakes.SerialTimeoutException("Write timeout")]
    with pytest.raises(drivers.DisplayError) as error:
        driver.present(Image.new("RGB", (480, 320)))
    assert error.value.kind == drivers.TIMEOUT


def test_serial_short_write_is_an_error():
    class Short(fakes.FakeSerial):
        def write(self, data):
            return len(data) - 1
    module = types.SimpleNamespace(Serial=Short, SerialTimeoutException=fakes.SerialTimeoutException)
    port = transport.SerialTransport("/dev/null", serial_module=module).open()
    with pytest.raises(drivers.DisplayError) as error:
        port.write(b"abc")
    assert error.value.kind == drivers.IO


def test_failed_blit_resends_the_whole_frame():
    driver = make_turing()
    driver.open()
    driver.present(Image.new("RGB", driver.native_size))
    with pytest.raises(ValueError):
        driver.present(Image.new("RGB", (10, 10)))
    fakes.FakeSerial.instances[-1].faults = [fakes.SerialTimeoutException("Write timeout")]
    changed = Image.new("RGB", driver.native_size)
    changed.putpixel((3, 3), (255, 255, 255))
    with pytest.raises(drivers.DisplayError):
        driver.present(changed)
    assert driver.present(changed).full


def test_a_port_the_kernel_keeps_closing_holds_nobody(monkeypatch):
    """usb-serial has no buffer discard: close() waits up to 30 s for a device that stopped reading."""
    read = threading.Event()

    class Stuck(fakes.FakeSerial):
        def close(self):
            read.wait(20)
    module = types.SimpleNamespace(Serial=Stuck, SerialTimeoutException=fakes.SerialTimeoutException)
    monkeypatch.setattr(transport.SerialTransport, "CLOSE_WAIT", 0.1)
    monkeypatch.setattr(transport, "_CLOSING", {})
    port = transport.SerialTransport("/dev/null", serial_module=module).open()
    start = time.monotonic()
    port.close()
    with pytest.raises(drivers.DisplayError) as error:               # never two handles on one port
        port.open()
    assert error.value.kind == drivers.BUSY and time.monotonic() - start < 2.0
    transport.SerialTransport("/dev/zero", serial_module=module).open()
    read.set()
    assert port.open().ser is not None


def test_turing_partial_update_covers_edges():
    driver = make_turing()
    driver.open()
    driver.display_width, driver.display_height = 480, 800   # 5" model: 800 is not a multiple of 48
    driver.set_orientation(2)
    driver._ready("UsbPCMonitor 5\"")
    image = Image.new("RGB", (800, 480))
    driver.present(image)
    image.putpixel((799, 0), (255, 0, 0))
    transfer = driver.present(image)
    assert transfer.rects == 1 and transfer.bytes == 2     # the edge pixel itself (trimmed rectangle)


def reference_command(cmd, x, y, ex, ey):
    """3.x TuringSmartScreen._send_command encoding."""
    buf = bytearray(6)
    buf[0] = (x >> 2)
    buf[1] = (((x & 3) << 6) + (y >> 4))
    buf[2] = (((y & 15) << 4) + (ex >> 6))
    buf[3] = (((ex & 63) << 2) + (ey >> 8))
    buf[4] = (ey & 255)
    buf[5] = cmd
    return bytes(buf)


@pytest.mark.parametrize("args", [(197, 0, 0, 479, 319), (197, 48, 20, 95, 39), (110, 128, 0, 0, 0)])
def test_turing_command_encoding(args):
    assert drivers.TuringSmartScreen.command(*args) == reference_command(*args)


def test_brightness_turing_scale():
    assert drivers.brightness_to_turing(100) == 0 and drivers.brightness_to_turing(0) == 255


def test_turing_absent():
    driver = drivers.TuringSmartScreen(None)
    with pytest.raises(drivers.DisplayError) as error:
        driver.open()
    assert error.value.kind == drivers.NOT_FOUND


def test_presence_detection_uses_discovery():
    from bsmd.displays.discovery import UsbDevice
    ax206 = UsbDevice("5-1.4.4", 0x1908, 0x0102, bus=5, address=13)
    turing = UsbDevice("3-2", 0x1A86, 0x5722, serial="USB35INCHIPSV2", ttys=("/dev/ttyACM0",))
    keyboard = UsbDevice("1-1", 0x046D, 0xC31C)
    assert drivers.device_present({"model": "ax206"}, devices=[keyboard]) is False
    assert drivers.device_present({"model": "auto"}, devices=[]) is False
    assert drivers.device_present({"model": "turing"}, devices=[ax206]) is False
    assert drivers.device_present({"model": "auto"}, devices=[ax206]) is True
    with pytest.raises(drivers.DisplayError):
        drivers.make_driver({"model": "auto"}, devices=[keyboard])
    driver = drivers.make_driver({"model": "turing"}, devices=[ax206, turing])
    assert isinstance(driver, drivers.TuringSmartScreen) and driver.port == "/dev/ttyACM0"
    driver = drivers.make_driver({"model": "auto"}, devices=[ax206])
    assert isinstance(driver, drivers.AX206) and (driver.bus, driver.address) == (5, 13)


def test_ax206_busy_device_is_classified():
    import errno as errno_
    driver, device = make_ax206()
    driver.open()
    device.faults = [fakes.USBError("Resource busy", -6, errno_.EBUSY)]
    with pytest.raises(drivers.DisplayError) as error:
        driver.set_brightness(10)
    assert error.value.kind == drivers.BUSY
    assert drivers.BUSY in drivers.EXTERNAL_KINDS


def test_udev_opens_only_the_supported_devices():
    """Guards: security refusal. Who gets a device node, pinned by everything its rule compares."""
    path = os.path.join(os.path.dirname(__file__), "..", "usr", "lib", "udev", "rules.d",
                        "70-big-screen-monitor-display.rules")
    with open(path, encoding="utf-8") as handle:
        rules = handle.read().replace("\\\n", " ").splitlines()
    granted = set()
    for rule in rules:
        if "MODE=" in rule and not rule.startswith("#"):
            assert 'MODE="0660"' in rule and 'GROUP="big-screen-monitor"' in rule
            pins = dict(re.findall(r'ATTRS?\{(\w+)\}=="([^"]+)"', rule))
            granted.add((re.search(r'SUBSYSTEM=="(\w+)"', rule).group(1), pins.get("idVendor"),
                         pins.get("idProduct"), pins.get("serial") or pins.get("product")))
    assert granted == {
        ("usb", "1908", "0102", None),
        ("usb", "1cbe", "0028|0046|0050|0080|0088|0092|0123", None),
        ("usb", "3633", "0009", None),
        ("usb", "18d1", "2d00|2d01", None),
        ("tty", "1a86", "5722", None),
        ("tty", "1a86", "fe0c", None),
        ("tty", "1a86", "ca21", None),
        ("tty", "454d", "4e41", None),
        ("tty", None, None, "CT21INCH|CT88INCH|USB7INCH"),
        ("tty", "0525", "a4a7", "20080411"),
        ("tty", "1d6b", "0121|0106", "20080411"),
        ("tty", "045e", "00ce", "Generic Serial (PROTOTYPE--Remember to change idVendor)"),
        ("hidraw", "0483", "0065", None),
        ("hidraw", "3633", "0001|0002|0003|0004|0006|0008|000a|0010|0011|0012", None)}
