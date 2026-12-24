import json
import os
import subprocess
import sys

import pytest

from bsmd import control, settings
from bsmd.kojiro import model


def test_defaults_are_valid():
    values, problems = settings.validate(settings.defaults())
    assert problems == []
    assert values["theme"] == "standard" and values["performance_profile"] == "auto"


def test_invalid_values_fall_back_and_are_reported():
    values, problems = settings.validate({"theme": "nope", "brightness": "high", "unknown": 1,
                                          "overlay_opacity": 250, "ba_animation": "yes"})
    assert values["theme"] == "standard"
    assert values["brightness"] == 70
    assert values["overlay_opacity"] == 100
    assert values["ba_animation"] is True
    assert "unknown" not in values
    assert len(problems) == 4


def test_legacy_values_are_migrated():
    values, problems = settings.validate({"model": "other"})
    assert values["model"] == "auto"
    assert problems == []


def test_low_brightness_is_a_percentage():
    values, problems = settings.validate({"brightness": 5, "displays": {"usb-1-2": {"brightness": 1}}})
    assert values["brightness"] == 5 and values["displays"]["usb-1-2"]["brightness"] == 1 and not problems


def test_removed_keys_load_without_a_problem():
    old = {"network_iface": "wifi", "gk_show_ppp": True, "gk_show_vlan": True, "theme": "planet"}
    values, problems = settings.validate(old)
    assert values["theme"] == "planet" and not problems and not set(old) - {"theme"} & set(values)


@pytest.mark.parametrize("text", ['{"brightness": 1e999}', '{"brightness": NaN}',
                                  '{"brightness": ' + "[" * 500 + "]" * 500 + "}",
                                  '{"kojiro": {"theme": {"speed": ' + "[" * 500 + "]" * 500 + "}}}",
                                  '{"kojiro": {"layouts": {"landscape": [{"type": []}, {"type": {}}, 7]}}}',
                                  "[" * 200_000, "[]", "null", b"\xff\xfe{}"])
def test_hostile_file_never_raises(tmp_path, text):
    path = tmp_path / "s.json"
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    values, problems = settings.read_file(str(path))
    assert values["brightness"] == 70 and problems
    assert max(map(len, problems)) < 400


def test_identifiers_refuse_a_trailing_newline():
    values, problems = settings.validate({"displays": {"usb-1\n": {"theme": "planet"}}})
    assert values["displays"] == {} and problems
    assert settings.validate_command({"action": "reconnect", "display": "usb-1\n"}) is None


@pytest.mark.parametrize("seconds", [float("inf"), float("nan"), "9", None, True])
def test_command_time_that_is_no_number_uses_the_default(seconds):
    command = settings.validate_command({"action": "pattern", "pattern": "bars", "seconds": seconds})
    assert command["seconds"] == 10


def test_pairing_secret_must_decode():
    command = {"action": "android_pair_open", "ticket": "0" * 16}
    assert settings.validate_command(dict(command, secret="A" * 24))["seconds"] == 300
    assert settings.validate_command(dict(command, secret="A" * 25)) is None


def test_android_port_leaves_room_for_discovery():
    assert settings.validate({"android_port": 65535})[0]["android_port"] == 65534


def test_largest_settings_fit_in_the_size_limit(tmp_path):
    """The helper accepts what the service can read back: 16 displays, each with two full layouts."""
    layout = [dict(model.new_widget("cpu", f"w-{index}"), label="\u00e9" * 40)
              for index in range(model.MAX_WIDGETS)]
    kojiro = {"layouts": {"landscape": layout, "portrait": layout}}
    path = str(tmp_path / "s.json")
    displays = {f"usb-1-{port}": dict(settings.defaults(), kojiro=kojiro) for port in range(settings.MAX_DISPLAYS)}
    clean, _problems = settings.save({"kojiro": kojiro, "displays": displays}, path)
    values, _problems, readable = settings.read_file_checked(path)
    assert readable and values == clean
    assert len(values["displays"]) == settings.MAX_DISPLAYS


def test_change_is_merged_into_the_file_as_it_is(tmp_path):
    """Two programs hold an old copy; each saves its own choice and neither undoes the other."""
    path = str(tmp_path / "s.json")
    settings.save({"theme": "planet", "brightness": 70, "displays": {
        "usb-1-2": {"name": "Desk", "theme": "kojiro", "brightness": 10}, "usb-1-3": {"brightness": 40}}}, path)
    window = tray = settings.read_file(path)[0]
    settings.update(settings.changes(tray, control.set_display(
        dict(tray, brightness=25), "usb-1-2", "orientation", "vertical")), path)
    edited = control.set_global(dict(window, theme="gkrellm"), "brightness", 70)
    settings.update(settings.changes(window, edited), path)
    saved = settings.read_file(path)[0]
    assert saved["theme"] == "gkrellm" and saved["brightness"] == 25
    assert saved["displays"] == {"usb-1-2": {"name": "Desk", "theme": "kojiro", "orientation": "vertical"}}


@pytest.mark.parametrize("after", [{}, {"displays": {}}, {"displays": {"usb-1": {}}},
                                   {"displays": {"usb-1": {"name": "b"}, "usb-2": {"theme": "planet"}}},
                                   {"theme": "planet", "kojiro": None, "displays": {"usb-2": {"name": "c"}}}])
def test_changes_and_patched_are_inverse(after):
    before = dict(settings.defaults(), displays={"usb-1": {"name": "a", "brightness": 3}})
    after = dict(before, **after)
    result = settings.patched(before, settings.changes(before, after))
    after["displays"] = {key: entry for key, entry in after["displays"].items() if entry}
    assert result == after
    assert settings.changes(before, before) == {}


def test_concurrent_changes_all_arrive(tmp_path):
    path = str(tmp_path / "s.json")
    settings.save({}, path)
    keys = ["std_header", "std_logo", "std_date", "std_footer", "std_network", "std_history"]
    code = "import sys; from bsmd import settings; settings.update({sys.argv[2]: False}, sys.argv[1])"
    env = dict(os.environ, PYTHONPATH=os.path.dirname(os.path.dirname(settings.__file__)))
    for process in [subprocess.Popen([sys.executable, "-c", code, path, key], env=env) for key in keys]:
        assert process.wait(30) == 0
    saved = settings.read_file(path)[0]
    assert [saved[key] for key in keys] == [False] * len(keys)
    assert oct(os.stat(path + ".lock").st_mode & 0o777) == "0o600"


def test_unreadable_file_is_kept_and_the_good_copy_returns(tmp_path):
    path = tmp_path / "s.json"
    settings.save({"theme": "planet", "displays": {"usb-1-2": {"name": "Desk"}}}, str(path))
    settings.save({"theme": "kojiro", "displays": {"usb-1-2": {"name": "Desk"}}}, str(path))
    broken = path.read_text().replace('"theme": "kojiro",', '"theme": "kojiro",,')
    path.write_text(broken)
    clean, problems = settings.update({"brightness": 20}, str(path))
    assert clean["displays"] == {"usb-1-2": {"name": "Desk"}} and clean["brightness"] == 20
    assert (tmp_path / "s.json.damaged").read_text() == broken
    assert any("s.json.damaged" in problem for problem in problems)
    path.write_text("{again")
    settings.save({"theme": "gkrellm"}, str(path))         # a full replace keeps it too
    assert (tmp_path / "s.json.damaged").read_text() == "{again"
    assert settings.read_file(str(path))[0]["theme"] == "gkrellm"


def test_only_the_settings_wait_for_the_disk(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr(settings.os, "fsync", synced.append)
    settings.atomic_write_json(str(tmp_path / "state.json"), {})
    assert not synced
    settings.save({}, str(tmp_path / "s.json"))
    assert len(synced) == 1


def test_legacy_themes_become_standard_schemes():
    for old in ("dark", "light", "neon", "cyberpunk"):
        values, problems = settings.validate({"theme": old})
        assert values["theme"] == "standard" and values["std_scheme"] == old and not problems
    # An explicit scheme wins over the legacy id.
    assert settings.validate({"theme": "neon", "std_scheme": "nord"})[0]["std_scheme"] == "nord"


def test_corrupted_file_gives_defaults(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("{not json")
    values, problems = settings.read_file(str(path))
    assert values == settings.defaults() and problems


def test_atomic_save_roundtrip(tmp_path):
    path = str(tmp_path / "etc" / "settings.json")
    settings.save({"theme": "planet", "brightness": 40}, path)
    assert settings.read_file(path)[0]["theme"] == "planet"
    assert oct(os.stat(path).st_mode & 0o777) == "0o644"
    assert not [p for p in os.listdir(os.path.dirname(path)) if p.startswith(".tmp-")]


def test_migrate_picks_newest_legacy_file(tmp_path):
    homes = tmp_path / "home"
    for index, (user, theme) in enumerate((("ana", "neon"), ("bia", "planet"))):
        cfg = homes / user / ".config" / "big-screen-monitor"
        cfg.mkdir(parents=True)
        (cfg / "settings.json").write_text(json.dumps({"theme": theme}))
        os.utime(cfg / "settings.json", (1000 + index * 100, 1000 + index * 100))
    target = str(tmp_path / "etc" / "settings.json")
    source = settings.migrate_legacy(target, home_glob=str(homes / "*"), root_home=str(tmp_path / "root"))
    assert source.endswith("bia/.config/big-screen-monitor/settings.json")
    assert settings.read_file(target)[0]["theme"] == "planet"
    # Never overwrites an existing system file.
    assert settings.migrate_legacy(target, home_glob=str(homes / "*")) is None


def test_migrate_converts_the_old_brightness_scale(tmp_path):
    for old, percent in ((1, 10), (7, 100), (40, 40)):
        home = tmp_path / f"home{old}"
        cfg = home / "ana" / ".config" / "big-screen-monitor"
        cfg.mkdir(parents=True)
        (cfg / "settings.json").write_text(json.dumps({"brightness": old}))
        target = str(tmp_path / f"etc{old}" / "settings.json")
        settings.migrate_legacy(target, home_glob=str(home / "*"), root_home=str(tmp_path / "root"))
        assert settings.read_file(target)[0]["brightness"] == percent


def test_migrate_skips_a_damaged_file(tmp_path):
    for user, text, stamp in (("ana", '{"theme": "planet"}', 1000), ("bia", '{"theme": "nov', 2000)):
        cfg = tmp_path / user / ".config" / "big-screen-monitor"
        cfg.mkdir(parents=True)
        (cfg / "settings.json").write_text(text)
        os.utime(cfg / "settings.json", (stamp, stamp))
    target = str(tmp_path / "etc" / "settings.json")
    source = settings.migrate_legacy(target, home_glob=str(tmp_path / "*"), root_home=str(tmp_path / "root"))
    assert "/ana/" in source and settings.read_file(target)[0]["theme"] == "planet"


def test_store_detects_changes(tmp_path):
    path = str(tmp_path / "s.json")
    settings.save({"brightness": 50}, path)
    store = settings.SettingsStore(path)
    assert store.refresh() == set()
    settings.save({"brightness": 60, "theme": "planet"}, path)
    assert store.refresh() == {"brightness", "theme"}
    assert store.get()["brightness"] == 60
