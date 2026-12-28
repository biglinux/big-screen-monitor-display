"""Which volume backend serves while the audio server comes and goes, and how loud a
command may get. pactl, wpctl, amixer and parec are scripts of the test, first in
PATH, driven by files: the sound of this computer is never touched.
"""

import json
import time

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gio", "2.0")
from gi.repository import GLib  # noqa: E402

from bsmd.media import volume  # noqa: E402

SINK = """[{"name": "speakers", "description": "Speakers", "mute": false,
           "volume": {"front-left": {"value": 26214, "value_percent": "%s%%"}}}]"""
PACTL = """#!/bin/sh
cd "$(dirname "$0")" || exit 1
echo "pactl $*" >> calls
[ -e server ] || exit 1
case "$*" in
    subscribe) while [ -e server ]; do [ -e event ] && { rm event; echo "Event 'new' on sink #1"; }; sleep 0.02; done ;;
    "--format=json list sinks") if [ -e sinks ]; then cat sinks; else echo "[]"; fi ;;
    get-default-sink) [ -e sinks ] && echo speakers ;;
    get-sink-volume*) [ -e sinks ] || exit 1; echo "Volume: 40%" ;;
esac
"""
WPCTL = """#!/bin/sh
cd "$(dirname "$0")" || exit 1
echo "wpctl $*" >> calls
[ -e no-wireplumber ] && exit 2
[ -e hang ] && exec sleep 8
[ "$1" = get-volume ] && { cat level 2>/dev/null || echo "Volume: 0.77"; }
[ "$1" = inspect ] && [ -e name ] && printf '    node.description = "%s"\\n' "$(cat name)"
exit 0
"""
AMIXER = """#!/bin/sh
echo "amixer $*" >> "$(dirname "$0")/calls"
echo "  Mono: Playback 10 [30%] [on]"
"""


def spin(condition, timeout=5.0):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if condition():
            return True
        time.sleep(0.01)
    return condition()


@pytest.fixture
def audio(tmp_path, monkeypatch):
    """(directory of the stand-ins, start(**options) -> SystemVolume)."""
    for name, text in (("pactl", PACTL), ("wpctl", WPCTL), ("amixer", AMIXER)):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "calls").touch()
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(volume, "RESTART_DELAYS", (0,))
    started = []

    def start(**options):
        started.append(volume.SystemVolume(lambda: None, **options))
        return started[-1]
    yield tmp_path, start
    for system in started:
        system.stop()
    (tmp_path / "server").unlink(missing_ok=True)       # ends the subscription


def calls(directory, start):
    return [line for line in (directory / "calls").read_text().splitlines() if line.startswith(start)]


def test_output_that_appears_later_keeps_the_events(audio):
    directory, start = audio
    (directory / "server").touch()
    system = start()
    assert spin(lambda: system.snapshot()["error"] == "no audio output")
    (directory / "sinks").write_text(SINK % 40)
    (directory / "event").touch()
    assert spin(lambda: system.snapshot()["percent"] == 40)
    state = system.snapshot()
    assert (state["backend"], state["output"]) == ("pulse", "Speakers") and system.outputs == [("speakers", "Speakers")]
    (directory / "sinks").unlink()                       # the only screen with sound was switched off
    (directory / "event").touch()
    assert spin(lambda: not system.snapshot()["available"])
    (directory / "sinks").write_text(SINK % 25)
    (directory / "event").touch()
    assert spin(lambda: system.snapshot()["percent"] == 25)
    assert calls(directory, "wpctl") == []


def test_audio_server_takes_over_again_when_it_answers(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "POLL", 1)
    (directory / "sinks").write_text(SINK % 40)
    system = start()
    assert spin(lambda: system.snapshot()["percent"] == 77)       # no server: WirePlumber alone serves
    assert system.snapshot()["backend"] == "wpctl"
    (directory / "server").touch()
    assert spin(lambda: system.snapshot()["percent"] == 40)
    assert system.snapshot()["backend"] == "pulse"
    asked = len(calls(directory, "wpctl"))
    spin(lambda: False, 1.3)
    assert len(calls(directory, "wpctl")) == asked                # and wpctl is no longer polled


def test_wireplumber_alone_names_the_output_in_use(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "POLL", 1)
    monkeypatch.setattr(volume, "RETRY", 1)
    monkeypatch.setattr(volume, "NAME_EVERY", 3)
    monkeypatch.setattr(volume.PulseBackend, "available", staticmethod(lambda: False))
    system = start()
    assert spin(lambda: len(calls(directory, "wpctl get-volume")) == 3)
    assert len(calls(directory, "wpctl inspect")) <= 2 and system.snapshot()["output"] == ""      # it has no name
    (directory / "name").write_text("Speakers")
    (directory / "level").write_text("Volume: 0.40\n")
    assert spin(lambda: system.snapshot()["output"] == "Speakers")
    (directory / "name").write_text("Headset")
    (directory / "level").write_text("Volume: 0.55\n")
    assert spin(lambda: system.snapshot()["output"] == "Headset")
    (directory / "name").write_text("Television")                    # as loud as the headset
    assert spin(lambda: system.snapshot()["output"] == "Television", 15)
    (directory / "name").write_text("Speakers")
    monkeypatch.setattr(volume, "NAME_EVERY", 1000)
    (directory / "no-wireplumber").touch()
    assert spin(lambda: system.snapshot()["error"])
    (directory / "no-wireplumber").unlink()                          # another output may serve now
    assert spin(lambda: system.snapshot()["output"] == "Speakers")


def test_pactl_that_answers_late_still_counts(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "ANSWER_WITHIN", 1)
    (directory / "pactl").write_text(PACTL.replace("get-default-sink)", "get-default-sink) sleep 2;"))
    (directory / "server").touch()
    (directory / "sinks").write_text(json.dumps([
        {"name": name, "description": name, "volume": {"mono": {"value_percent": level}}}
        for name, level in (("television", "10%"), ("speakers", "70%"))]))
    system = start()
    assert spin(lambda: system.snapshot()["percent"] is not None)
    assert (system.snapshot()["output"], system.snapshot()["percent"]) == ("speakers", 70)


def test_wpctl_that_hangs_is_ended_and_reported(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "ANSWER_WITHIN", 1)
    monkeypatch.setattr(volume, "GRACE", 0)
    monkeypatch.setattr(volume.PulseBackend, "available", staticmethod(lambda: False))
    monkeypatch.setattr(volume.AlsaBackend, "available", staticmethod(lambda: False))
    (directory / "hang").touch()
    system = start()
    assert spin(lambda: system.snapshot()["error"])


def test_no_backend_starts_after_the_end(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "POLL", 1)
    monkeypatch.setattr(volume.PulseBackend, "available", staticmethod(lambda: False))
    (directory / "no-wireplumber").touch()
    monkeypatch.setattr(volume, "GRACE", 0)
    answered = []
    system = start()
    system.stop()                                        # the first reading is in course
    system.on_change = lambda: answered.append(True)
    assert spin(lambda: answered)                        # it failed
    spin(lambda: False, 0.2)
    assert system.backend is None and calls(directory, "amixer") == []


def test_nothing_runs_after_the_end(audio):
    directory, start = audio
    (directory / "server").touch()
    (directory / "sinks").write_text(SINK % "40")
    system = start()
    assert spin(lambda: system.snapshot()["percent"] == 40)
    subscription = system.backend.proc
    system.stop()
    assert spin(subscription.get_if_exited) or subscription.get_if_signaled()
    assert system.backend is None


def test_alsa_serves_while_wireplumber_is_not_running(audio, monkeypatch):
    directory, start = audio
    monkeypatch.setattr(volume, "POLL", 1)
    monkeypatch.setattr(volume, "RETRY", 2)
    (directory / "pactl").unlink()
    monkeypatch.setattr(volume.PulseBackend, "available", staticmethod(lambda: False))
    (directory / "no-wireplumber").touch()
    system = start()
    assert spin(lambda: system.snapshot()["percent"] == 30)
    assert system.snapshot()["backend"] == "alsa"
    (directory / "no-wireplumber").unlink()
    assert spin(lambda: system.snapshot()["percent"] == 77)
    assert system.snapshot()["backend"] == "wpctl"
    spin(lambda: False, 0.2)
    asked = len(calls(directory, "amixer"))
    spin(lambda: False, 1.3)
    assert len(calls(directory, "amixer")) == asked


@pytest.mark.parametrize("current,maximum,action,expected", [
    (40, 60, ("set_percent", 500), "60%"), (40, 60, ("set_percent", -5), "0%"),
    (58, 60, ("change", 5), "60%"), (150, 100, ("change", -5), "100%"), (3, 100, ("change", -5), "0%")])
def test_volume_never_passes_the_chosen_maximum(audio, current, maximum, action, expected):
    directory, start = audio
    (directory / "server").touch()
    (directory / "sinks").write_text(SINK % current)
    system = start(max_percent=maximum)
    assert spin(lambda: system.snapshot()["percent"] == current)
    getattr(system, action[0])(action[1])
    assert spin(lambda: calls(directory, "pactl set-sink-volume"))
    assert calls(directory, "pactl set-sink-volume") == [f"pactl set-sink-volume speakers {expected}"]


def test_volume_change_keeps_the_balance(audio):
    directory, start = audio
    (directory / "server").touch()
    (directory / "sinks").write_text(json.dumps([{"name": "speakers", "description": "Speakers", "volume": {
        "front-left": {"value_percent": "80%"}, "front-right": {"value_percent": "40%"}}}]))
    system = start()
    assert spin(lambda: system.snapshot()["percent"] == 80)
    for action, value in (("change", 10), ("change", -20), ("set_percent", 100), ("set_percent", 0)):
        getattr(system, action)(value)
    sent = "pactl set-sink-volume speakers "
    assert spin(lambda: len(calls(directory, sent)) == 4)
    assert sorted(calls(directory, sent)) == sorted(
        sent + levels for levels in ("90% 45%", "60% 30%", "100% 50%", "0% 0%"))


def test_volume_up_does_not_lower_what_is_louder(audio):
    directory, start = audio
    (directory / "server").touch()
    (directory / "sinks").write_text(SINK % 150)
    system = start()
    assert spin(lambda: system.snapshot()["percent"] == 150)
    replies = []
    system.change(5, lambda ok, _message: replies.append(ok))
    assert replies == [True] and calls(directory, "pactl set-sink-volume") == []


def test_unknown_volume_is_not_changed(audio):
    directory, start = audio
    (directory / "server").touch()
    system = start()
    assert spin(lambda: system.snapshot()["error"])
    replies = []
    system.change(5, lambda ok, _message: replies.append(ok))
    assert replies == [False] and calls(directory, "pactl set-sink-volume") == []


def test_alsa_is_never_amplified(audio):
    directory, _start = audio
    backend = volume.AlsaBackend(lambda: None)
    backend.set_percent(140)
    assert spin(lambda: calls(directory, "amixer -M -q"))
    assert calls(directory, "amixer -M -q") == ["amixer -M -q set Master 100%"]
    backend._publish(volume.parse_amixer("Front Left: 52 [80%] [on]\nFront Right: 26 [40%] [on]\n"))
    backend.set_percent(50)
    assert spin(lambda: len(calls(directory, "amixer -M -q")) == 2)
    assert calls(directory, "amixer -M -q")[-1] == "amixer -M -q set Master 50%,25%"


def test_second_start_records_once(audio):
    pytest.importorskip("numpy")
    from bsmd.media import spectrum
    directory, _start = audio
    (directory / "parec").write_text('#!/bin/sh\necho parec >> "$(dirname "$0")/calls"\nexec sleep 20\n')
    (directory / "parec").chmod(0o755)
    capture = spectrum.SpectrumCapture(lambda _levels, _mono: None)
    try:
        assert capture.start() and spin(lambda: calls(directory, "parec"))
        recorder = capture.proc
        assert capture.start() and capture.proc is recorder
    finally:
        capture.stop()
    assert recorder.poll() is not None


def test_spectrum_returns_after_the_capture_ends(audio, monkeypatch):
    pytest.importorskip("numpy")
    from bsmd.media import spectrum
    directory, _start = audio
    (directory / "parec").write_text('#!/bin/sh\ncd "$(dirname "$0")"\necho parec >> calls\n'
                                     '[ -e server ] && exec head -c 40960 /dev/zero\nexit 1\n')
    (directory / "parec").chmod(0o755)
    monkeypatch.setattr(spectrum, "RETRY_DELAYS", (0.0, 0.0, 60.0))
    bands = []
    capture = spectrum.SpectrumCapture(lambda levels, _mono: bands.append(levels))
    try:
        assert capture.start() and spin(lambda: capture.state == "off" and not capture.running)
        (directory / "server").touch()
        assert capture.start() and spin(lambda: bands and not capture.running and capture.state == "off")
        (directory / "server").unlink()
        assert capture.start() and spin(lambda: capture.state == "off" and not capture.running)
        assert capture.start() and spin(lambda: capture.state == "off" and not capture.running)
        assert not capture.start() and len(calls(directory, "parec")) == 4       # failing again and again: it waits
        capture.retry_at = 0.0
        (directory / "parec").unlink()
        monkeypatch.setenv("PATH", str(directory))
        assert not capture.start() and capture.state == "unavailable"
    finally:
        capture.stop()
