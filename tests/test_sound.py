import io
import random
import wave

import pytest

from bsmd import sound
from bsmd.brother_away import BrotherAwayTheme

from test_brother_away import Ctx, ba_settings
from bsmd import themes


def test_every_effect_is_a_short_valid_wav():
    for kind in ("awaaay", "alarm", "bonk", "splash", "ufo", "fanfare", "laugh", "squawk", "blip_up", "speech"):
        data = sound.to_wav(sound.synth(kind), volume=0.5)
        with wave.open(io.BytesIO(data)) as handle:
            assert handle.getframerate() == sound.RATE and handle.getnchannels() == 1
            assert 0.05 < handle.getnframes() / sound.RATE < 2.0


def test_event_mapping_and_speech_frequency():
    rng = random.Random(1)
    assert sound.sound_for("say:awaaay", "low", rng) == "awaaay"
    assert sound.sound_for("fx:laugh", "low", rng) == "laugh"
    assert sound.sound_for("fx:unknown", "high", rng) is None
    hits = sum(sound.sound_for("say:idle", "low", rng) == "speech" for _ in range(1000))
    assert 80 < hits < 250


def test_theme_publishes_bounded_sound_events():
    theme = BrotherAwayTheme(themes.REGISTRY["brother_away"], Ctx())
    values = ba_settings()
    theme.render(480, 320, values, theme.ctx)
    theme.engine.interrupt()
    theme.engine.start(next(s for s in theme.engine.stories if s.id == "coconut_tree"))
    for _ in range(600):
        theme._advance(0.1, values, theme.world.when)
    events = [event for _seq, event in theme.sound_events]
    assert "say:awaaay" in events and "say:coconut_hit" in events
    assert len(theme.sound_events) <= 20 and theme.engine.events == []


def test_autostart_file(tmp_path, monkeypatch):
    gi = pytest.importorskip("gi")
    gi.require_version("GLib", "2.0")
    from gi.repository import GLib
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    entry = tmp_path / "autostart" / "big-screen-monitor-sound.desktop"
    for main_py in ("/usr/share/big-screen-monitor-display/main.py", '/home/me/My "Apps" $HOME/50% `x` \\/main.py'):
        sound.set_autostart(True, main_py)
        text = entry.read_text()
        assert "--sound-agent" in text
        keyfile = GLib.KeyFile()
        assert keyfile.load_from_file(str(entry), GLib.KeyFileFlags.NONE)
        _ok, argv = GLib.shell_parse_argv(keyfile.get_string("Desktop Entry", "Exec"))
        assert [arg.replace("%%", "%") for arg in argv] == ["python3", main_py, "--sound-agent"]
    sound.set_autostart(False, "x")
    assert not entry.exists() and list(entry.parent.iterdir()) == []


# ---------------------------------------------------------------- session agent

def run_with(monkeypatch, statuses, **values):
    """(kind, volume) of every sound the agent plays for each status in turn, until it is switched off."""
    played, waiting = [], iter(statuses)
    config = {"sound_enabled": True, "sound_volume": 40, **values}

    class Store:
        def refresh(self):
            pass

        def get(self):
            return config

    class Player:
        def play(self, kind, volume):
            played.append((kind, volume))

    def status():
        try:
            return next(waiting)
        except StopIteration:
            config["sound_enabled"] = False
            return None
    monkeypatch.setattr(sound.settings, "SettingsStore", Store)
    monkeypatch.setattr(sound, "Player", Player)
    monkeypatch.setattr(sound.runtime, "read_status", status)
    monkeypatch.setattr(sound.time, "sleep", lambda _seconds: None)
    assert sound.run_agent() == 0
    return played


def test_agent_plays_only_new_events(monkeypatch):
    laugh, gull = "fx:laugh", "fx:gull"
    statuses = [{"sound_events": [[29, laugh], [30, laugh]]},              # before the agent started
                {"sound_events": [[30, laugh], [31, gull]]}, None, {},
                {"sound_events": [[30, laugh], [31, gull]]},
                {"sound_events": [[1, laugh]]},                            # the theme started again
                {"sound_events": [[1, laugh], [2, gull]]}]
    assert run_with(monkeypatch, statuses) == [("squawk", 40), ("laugh", 40), ("squawk", 40)]


def test_sounds_never_wait_in_a_shared_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert sound.Player().cache_dir.startswith(str(tmp_path))


def test_player_limits_volume_and_pace(monkeypatch, tmp_path):
    commands = []
    monkeypatch.setattr(sound.shutil, "which", lambda name: name if name == "paplay" else None)
    monkeypatch.setattr(sound.subprocess, "Popen", lambda argv, **_kwargs: commands.append(argv))
    player = sound.Player(str(tmp_path))
    for volume, expected in ((500, 65536), (-5, 0)):
        player.last = -100.0
        assert player.play("laugh", volume) and not player.play("laugh", volume)      # one sound at a time
        assert commands[-1] == ["paplay", f"--volume={expected}", str(tmp_path / "laugh.wav")]
    assert len(commands) == 2 and [path.name for path in tmp_path.iterdir()] == ["laugh.wav"]
