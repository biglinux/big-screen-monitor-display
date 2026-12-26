"""BSMD-lite: the protocol for home-made clients, its bridge and the reference client."""

import importlib
import os
import socket
import subprocess
import sys
import threading

import pytest

from bsmd import lite

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "device-clients", "lite"))
bridge = importlib.import_module("bsmd_lite_bridge")
client = importlib.import_module("lite_client")

SNAP = {
    "cpu_percent": 12.6, "cpu_temp": "61°C", "cpu_temp_value": 61.4, "cpu_freq_mhz": 4120,
    "gpus": [{"percent": 3.0, "usage_known": True, "temp_value": 41, "mem_total_mb": 512},
             {"percent": 77.0, "usage_known": True, "temp_value": 66, "mem_total_mb": 16368, "clock_mhz": 2400}],
    "ram_percent": 33.2, "ram_used_mb": 15872, "ram_total_mb": 47513,
    "disk_percent": 63.0, "net_rx_mbps": 1.25, "net_tx_mbps": 0.04, "hostname": "estacao",
}


def test_round_trip():
    line = lite.encode(lite.metrics(SNAP), "Banda - Música")
    assert line.endswith("\n") and line.startswith("BSMD1|")
    fields = lite.decode(line)
    assert fields == client.parse(line)                         # the reference client agrees
    assert fields["cpu"] == "13" and fields["cpu_t"] == "61" and fields["gpu"] == "77"
    assert fields["gpu_mhz"] == "2400" and fields["ram_used"] == "15.5" and fields["host"] == "estacao"
    assert fields["media"] == "Banda - Música"


def test_unknown_is_a_dash_never_zero():
    snap = dict(SNAP, gpus=[{"percent": 0.0, "usage_known": False, "mem_total_mb": 8000}], cpu_temp_value=None,
                cpu_temp="?°C")
    fields = lite.decode(lite.encode(lite.metrics(snap)))
    assert fields["gpu"] == "-" and fields["gpu_t"] == "-" and fields["cpu_t"] == "-"
    assert client.number(fields, "gpu") is None
    empty = lite.decode(lite.encode(lite.metrics({})))
    assert empty["cpu"] == "-" and empty["host"] == "-"


def test_text_cannot_break_the_framing_or_the_size():
    snap = dict(SNAP, hostname="a|b=c\nd" + "x" * 80)
    line = lite.encode(lite.metrics(snap), "Só|Eu=Nós\t" + "ção 🎵 " * 80)
    raw = line.encode("cp1252")
    assert raw.count(b"\n") == 1 and len(raw) <= lite.MAX_LINE
    fields = lite.decode(line)
    assert "|" not in fields["host"] and "=" not in fields["media"]
    assert len(fields["host"].encode("cp1252")) <= lite.TEXT_LIMITS["host"]


def test_line_never_cuts_a_field():
    values = dict(lite.metrics(SNAP), **{f"extra{i}": 123456.0 for i in range(40)})
    line = lite.encode(values)
    assert len(line.encode("cp1252")) <= lite.MAX_LINE
    assert all("=" in part for part in line.rstrip("\n").split("|")[1:])


def test_other_versions_and_garbage_are_rejected():
    assert lite.decode("BSMD2|cpu=1\n") is None and client.parse("M|1|2\n") is None
    assert lite.decode("BSMD1|cpu=5|novo_campo=x|semvalor\n") == {"cpu": "5", "novo_campo": "x"}


def test_commands_are_a_closed_list():
    calls = []
    run = lambda argv, **kw: calls.append(argv)  # noqa: E731
    assert lite.handle_command("CMD|NEXT\r", run=run, log=lambda *_: None) == "NEXT"
    assert calls == [["playerctl", "next"]]
    assert lite.handle_command("CMD|rm -rf /", run=run, log=lambda *_: None) is None
    assert lite.handle_command("BSMD1|cpu=1", run=run, log=lambda *_: None) is None
    assert len(calls) == 1


def test_volume_up_stops_at_full(monkeypatch):
    """The step reaches every channel, so it is the loudest one that must not pass 100 %."""
    pactl = ["pactl", "set-sink-volume", "@DEFAULT_SINK@"]
    wpctl = ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@"]
    stereo = "Volume: front-left: 1 / {} / 0.00 dB,   front-right: 1 / {} / 0.00 dB\n"
    for tool, told, wanted in (
            ("pactl", stereo.format("80%", "40%"), [*pactl, "+5%"]),
            ("pactl", stereo.format("40%", "98%"), [*pactl, "+2%"]),
            ("pactl", stereo.format("100%", "60%"), None), ("pactl", stereo.format("140%", "140%"), None),
            ("wpctl", "Volume: 0.40\n", [*wpctl, "5%+"]), ("wpctl", "Volume: 0.98 [MUTED]\n", [*wpctl, "2%+"]),
            ("wpctl", "Volume: 1.40\n", None)):
        calls = []

        def run(argv, told=told, calls=calls, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=told)
        monkeypatch.setattr(lite.shutil, "which", lambda name, tool=tool: f"/usr/bin/{name}" if name == tool else None)
        assert lite.handle_command("CMD|VOL_UP", run=run, log=lambda *_: None) == "VOL_UP"
        assert calls[1:] == ([wanted] if wanted else []), told


def test_volume_up_needs_the_current_level(monkeypatch):
    monkeypatch.setattr(lite.shutil, "which", lambda name: "/usr/bin/" + name)
    calls, said = [], []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, stdout="")
    assert lite.handle_command("CMD|VOL_UP", run=run, log=said.append) == "VOL_UP"
    assert [argv[1] for argv in calls] == ["get-sink-volume"] and "volume" in said[-1]


class Clock:
    now = 100.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def sampler(monkeypatch):
    """A Sampler on a clock the test moves, with a collector that records its calls."""
    clock = Clock()
    monkeypatch.setattr(lite, "time", clock)
    sampler = lite.Sampler(1.0, lambda snap: f"line {len(sampler.calls)}")
    sampler.calls, sampler.clock = [], clock
    sampler.collector.prime = lambda: sampler.calls.append("prime")
    sampler.collector.sample_once = lambda: sampler.calls.append("sample")
    return sampler


def test_nothing_is_measured_until_a_sender_asks(sampler):
    assert sampler.calls == []
    first = sampler.line()
    sampler.clock.now += 0.5
    assert sampler.line() == first and sampler.calls == ["prime", "sample"]     # a second client shares the line
    sampler.clock.now += 0.5
    assert sampler.line() != first and sampler.calls == ["prime", "sample", "sample"]


def test_rates_start_again_after_a_pause(sampler):
    sampler.line()
    sampler.clock.now += 600                                    # no client for ten minutes
    sampler.line()
    assert sampler.calls == ["prime", "sample"] * 2


def test_failing_sensor_keeps_the_bridge_alive(sampler, capsys):
    def broken():
        raise RuntimeError("sensor gone")
    sampler.collector.sample_once = broken
    assert sampler.line() == "line 1"
    assert "sensor gone" in capsys.readouterr().err


@pytest.fixture
def started(monkeypatch):
    """What main() hands to a transport, without opening one or touching the signal handlers."""
    seen = {}
    monkeypatch.setattr(bridge.signal, "signal", lambda *_: None)
    monkeypatch.setattr(bridge, "run_tcp", lambda sampler, stop, port, bind: seen.update(
        sampler=sampler, port=port, bind=bind))
    monkeypatch.setattr(bridge, "run_serial", lambda sampler, stop, port, baud: seen.update(serial=port))
    return seen


def test_tcp_stays_on_this_computer_by_default(started):
    assert bridge.main(["--tcp", "7720", "--interval", "0"]) == 0
    assert started["bind"] == "127.0.0.1" and started["port"] == 7720
    assert started["sampler"].interval == 0.2                   # a client cannot be flooded
    bridge.main(["--tcp", "7720", "--bind", "0.0.0.0"])
    assert started["bind"] == "0.0.0.0"


@pytest.mark.parametrize("port", ["0", "-1", "65536", "99999", "http"])
def test_impossible_port_is_refused(started, capsys, port):
    with pytest.raises(SystemExit) as stopped:
        bridge.main([f"--tcp={port}"])
    assert stopped.value.code == 2 and "--tcp" in capsys.readouterr().err and started == {}


def test_no_player_is_a_dash_and_no_media_leaves_the_field_out(started, monkeypatch):
    monkeypatch.setattr(lite, "media_text", lambda: None)
    for arguments, media in (([], "-"), (["--no-media"], None)):
        bridge.main(["--tcp", "7720", *arguments])
        assert lite.decode(started["sampler"].render(SNAP)).get("media") == media


def test_line_reader_splits_and_bounds_the_buffer():
    seen = []
    reader = bridge.LineReader(handle=seen.append)
    reader.feed(b"CMD|NE")
    reader.feed(b"XT\nCMD|PREV\n")
    assert seen == ["CMD|NEXT", "CMD|PREV"]
    reader.feed(b"x" * 600)
    assert reader.buffer == b""


class FixedSampler:
    interval = 0.05

    def __init__(self):
        self._line = lite.encode(lite.metrics(SNAP), "Banda - Música")

    def line(self):
        return self._line


def test_tcp_bridge_and_reference_client_end_to_end(capsys, monkeypatch):
    commands = []
    monkeypatch.setattr(lite, "handle_command", lambda line, **kw: commands.append(line.strip()))
    monkeypatch.setattr(bridge.LineReader.__init__, "__defaults__", (lite.handle_command,))
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    stop = threading.Event()
    server = threading.Thread(target=bridge.run_tcp, args=(FixedSampler(), stop, port, "127.0.0.1"), daemon=True)
    server.start()
    try:
        for _ in range(50):                     # wait until it listens
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                stop.wait(0.05)
        assert client.main(["127.0.0.1", str(port), "--once"]) == 0
        out = capsys.readouterr().out
        assert "estacao" in out and "CPU" in out and "77%" in out and "Banda - Música" in out
        with socket.create_connection(("127.0.0.1", port), timeout=2) as conn:
            conn.sendall(b"CMD|PLAY_PAUSE\n")
            assert conn.recv(512).startswith(b"BSMD1|")
            for _ in range(40):
                if commands:
                    break
                stop.wait(0.05)
        assert commands == ["CMD|PLAY_PAUSE"]
    finally:
        stop.set()
        server.join(timeout=3)


def test_stdout_mode_with_real_telemetry():
    result = subprocess.run([sys.executable, os.path.join(ROOT, "device-clients", "lite", "bsmd_lite_bridge.py"),
                             "--stdout", "--count", "1", "--no-media", "--interval", "0.2"],
                            capture_output=True, text=True, encoding="cp1252", timeout=60, check=True)
    fields = lite.decode(result.stdout.splitlines()[0])
    assert fields is not None and {"cpu", "ram", "disk", "host"} <= fields.keys()


@pytest.mark.parametrize("value, expected", [(None, None), (5, 5.0), ("61°C", 61.0), ("?°C", None), (True, None)])
def test_number_parsing(value, expected):
    assert lite._number(value) == expected
