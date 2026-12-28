import errno
import json
import os
import subprocess
import sys
import types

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
                                  '{"overlay_opacity": 1' + "0" * 400 + "}",
                                  '{"displays": {"usb-1": {"brightness": -1' + "0" * 4000 + "}}}",
                                  '{"kojiro": {"glow": 1' + "0" * 400 + "}, \"brightness\": []}",
                                  '{"brightness": ' + "[" * 500 + "]" * 500 + "}",
                                  '{"kojiro": {"theme": {"speed": ' + "[" * 500 + "]" * 500 + "}}}",
                                  '{"kojiro": {"layouts": {"landscape": [{"type": []}, {"type": {}}, 7]}}}',
                                  '{"kojiro": {"layouts": {"landscape": [{"type": "cpu", "id": "a", "style": {}, "w": 1'
                                  + "0" * 400 + ', "color": []}]}}}',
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


@pytest.mark.parametrize(("seconds", "used"), [(float("inf"), 10), (float("nan"), 10), ("9", 10), (None, 10),
                                               (True, 10), (10**400, 60), (-10**400, 2)],
                         ids=["infinite", "nan", "text", "none", "bool", "huge", "minus_huge"])
def test_command_time_is_limited(seconds, used):
    command = settings.validate_command({"action": "pattern", "pattern": "bars", "seconds": seconds})
    assert command["seconds"] == used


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
    values, _problems, error = settings.read_file_checked(path)
    assert error is None and values == clean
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


def test_emptied_display_keeps_what_another_program_added(tmp_path):
    path = str(tmp_path / "s.json")
    settings.save({"displays": {"usb-1": {"name": "Desk"}}}, path)
    window = settings.read_file(path)[0]
    settings.update({"displays": {"usb-1": {"theme": "planet"}}}, path)
    settings.update(settings.changes(window, dict(window, displays={})), path)
    assert settings.read_file(path)[0]["displays"] == {"usb-1": {"theme": "planet"}}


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


def test_screen_rest_starts_on_only_without_a_settings_file(tmp_path):
    """Guards: upgrade behavior: a file that exists, even damaged, belongs to someone who had the program."""
    path = tmp_path / "s.json"
    assert settings.read_file(str(path))[0]["rest_enabled"]
    for content in ("{}", '{"theme": "nov'):
        path.write_text(content)
        assert not settings.read_file(str(path))[0]["rest_enabled"], content


def test_damaged_file_is_replaced_by_what_the_window_shows(tmp_path):
    path = tmp_path / "s.json"
    settings.save({"theme": "planet"}, str(path))
    settings.save({"theme": "planet", "brightness": 30}, str(path))
    shown = dict(settings.defaults(), std_scheme="nord")
    repaired = settings.update({"std_scheme": "nord"}, str(path), over_damage=shown)[0]
    assert (repaired["theme"], repaired["brightness"], repaired["std_scheme"]) == ("planet", 30, "nord")
    path.write_text("{again")
    assert settings.update({"std_scheme": "nord"}, str(path), over_damage=shown)[0] == shown
    path.unlink()                                            # deleted while the window showed the damage
    assert settings.update({}, str(path), over_damage=dict(shown, theme="gkrellm"))[0]["theme"] == "gkrellm"


@pytest.mark.parametrize("extra", ['"x": ' + "[" * 1000 + "]" * 1000, '"x": "\\ud800"', '"x": 1e999'])
def test_previous_file_is_kept_byte_by_byte(tmp_path, extra):
    """What this version does not know must not stop a save, nor change in the copy."""
    path = tmp_path / "s.json"
    text = '{"theme": "planet",\n  ' + extra + "}"
    path.write_text(text)
    assert settings.update({"brightness": 20}, str(path))[0]["theme"] == "planet"
    assert (tmp_path / "s.json.bak").read_text() == text
    path.write_text(text)
    settings.save({"theme": "gkrellm"}, str(path))
    assert (tmp_path / "s.json.bak").read_text() == text


@pytest.mark.parametrize("content", ["[]", "null", '"planet"'])
def test_json_that_is_no_object_keeps_the_running_settings(tmp_path, content):
    path = tmp_path / "s.json"
    settings.save({"brightness": 30}, str(path))
    store = settings.SettingsStore(str(path))
    path.write_text(content)
    assert store.refresh() == set() and store.problems
    assert store.get()["brightness"] == 30


def test_file_that_cannot_be_opened_is_not_replaced(tmp_path, monkeypatch):
    path = tmp_path / "s.json"
    settings.save({"theme": "planet"}, str(path))
    settings.save({"theme": "planet", "brightness": 30}, str(path))
    store = settings.SettingsStore(str(path))
    good = path.read_text()
    real_open = open

    def failing_open(file, *args, **kwargs):
        if file == str(path):
            raise OSError(5, "Input/output error", file)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(settings, "open", failing_open, raising=False)
    os.utime(path, (1, 1))
    assert isinstance(settings.read_file_checked(str(path))[2], OSError)
    assert store.refresh() == set() and store.get()["brightness"] == 30
    for write in (lambda: settings.update({"brightness": 5}, str(path)),
                  lambda: settings.update({"brightness": 5}, str(path), over_damage=settings.defaults()),
                  lambda: settings.save({}, str(path))):
        with pytest.raises(OSError, match="Input/output"):
            write()
    monkeypatch.undo()
    assert path.read_text() == good and not (tmp_path / "s.json.damaged").exists()


def test_store_reads_again_after_a_permission_change(tmp_path, monkeypatch):
    path = tmp_path / "s.json"
    settings.save({"brightness": 30}, str(path))
    store = settings.SettingsStore(str(path))
    real_open = open

    def open_as_the_service(file, *args, **kwargs):      # the tests may run as root, which opens any file
        if not os.stat(file).st_mode & 0o777:
            raise PermissionError(errno.EACCES, "refused", file)
        return real_open(file, *args, **kwargs)

    def chmod(mode):
        before = os.stat(path).st_ctime_ns
        while os.stat(path).st_ctime_ns == before:       # the kernel stamps the change with a coarse clock
            os.chmod(path, mode)

    monkeypatch.setattr(settings, "open", open_as_the_service, raising=False)
    chmod(0)
    assert store.refresh() == set() and any("refused" in problem for problem in store.problems)
    assert store.get()["brightness"] == 30
    chmod(0o644)
    assert store.refresh() == set() and not store.problems


def test_store_tries_again_after_a_passing_error(tmp_path, monkeypatch):
    path = tmp_path / "s.json"
    settings.save({"brightness": 30, "rest_enabled": False}, str(path))
    failing = True
    real_open = open

    def failing_open(file, *args, **kwargs):
        if failing:
            raise OSError(errno.EIO, "refused", file)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(settings, "open", failing_open, raising=False)
    store = settings.SettingsStore(str(path))
    assert store.refresh() == set() and store.problems
    failing = False                                              # with no change to the file
    assert store.refresh() == {"brightness"} and store.get()["brightness"] == 30 and not store.problems
    failing = True
    settings.atomic_write_json(str(path), {**settings.defaults(), "brightness": 60, "rest_enabled": False})
    assert store.refresh() == set() and store.get()["brightness"] == 30
    failing = False
    assert store.refresh() == {"brightness"} and store.get()["brightness"] == 60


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
    assert values == {**settings.defaults(), "rest_enabled": False} and problems


def test_atomic_save_roundtrip(tmp_path):
    path = str(tmp_path / "etc" / "settings.json")
    settings.save({"theme": "planet", "brightness": 40}, path)
    assert settings.read_file(path)[0]["theme"] == "planet"
    assert oct(os.stat(path).st_mode & 0o777) == "0o644"
    assert not [p for p in os.listdir(os.path.dirname(path)) if p.startswith(".tmp-")]


@pytest.fixture
def old_home(tmp_path, monkeypatch):
    """Substitute accounts: ``old_home(name, text, group=..., stamp=...)`` writes a 3.x file and returns its
    path. Every home belongs to the account running the tests unless ``uid`` says otherwise."""
    accounts, groups = [], {}

    def account(name, text=None, group="", uid=None, gid=100, stamp=1000):
        home = tmp_path / "home" / name
        file = home / ".config" / "big-screen-monitor" / "settings.json"
        file.parent.mkdir(parents=True)
        if text is not None:
            file.write_text(text)
            os.utime(file, (stamp, stamp))
        accounts.append(types.SimpleNamespace(pw_name=name, pw_uid=os.getuid() if uid is None else uid,
                                              pw_gid=gid, pw_dir=str(home)))
        if group:
            groups.setdefault(group, []).append(name)
        return file

    def find(wanted):
        for entry in accounts:
            if wanted(entry):
                return entry
        raise KeyError

    def getgrnam(name):
        if name not in groups and name != "wheel":
            raise KeyError(name)
        return types.SimpleNamespace(gr_gid=998 if name == "wheel" else 27, gr_mem=groups.get(name, []))

    account.listed = []

    def getpwall():
        account.listed.append(1)
        return [entry for entry in accounts if entry.pw_name != "remote"]      # a directory server lists nobody

    monkeypatch.setattr(settings, "pwd", types.SimpleNamespace(
        getpwall=getpwall, getpwnam=lambda name: find(lambda entry: entry.pw_name == name),
        getpwuid=lambda uid: find(lambda entry: entry.pw_name == {0: "root", 4242: "me"}.get(uid))))
    monkeypatch.setattr(settings, "grp", types.SimpleNamespace(getgrnam=getgrnam))
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_UID", raising=False)
    return account


def test_migrate_prefers_who_asked_then_root_then_administrators(old_home, tmp_path, monkeypatch):
    target = str(tmp_path / "etc" / "settings.json")
    administrators = [old_home("ana", '{"theme": "neon"}', group="wheel"),
                      old_home("bia", '{"theme": "planet"}', group="sudo", stamp=2000),
                      old_home("carla", '{"theme": "gkrellm"}', gid=998, stamp=1500)]
    old_home("visitor", '{"theme": "brother_away"}', stamp=9000)
    root = old_home("root", '{"brightness": 40}')
    mine = old_home("me", '{"brightness": 50}')
    monkeypatch.setenv("SUDO_UID", "4242")
    for expected in (mine, root, administrators[1], administrators[2], administrators[0], None):
        assert settings.migrate_legacy(target) == (str(expected) if expected else None)
        if expected:
            os.unlink(target)
            os.unlink(expected)
    assert not os.path.exists(target)


def test_migrate_finds_an_administrator_nobody_lists(old_home, tmp_path):
    remote = old_home("remote", '{"theme": "planet"}', group="wheel")
    old_home("ana", group="wheel")
    assert settings.migrate_legacy(str(tmp_path / "etc" / "settings.json")) == str(remote)
    assert len(old_home.listed) == 1


def test_migrate_never_overwrites(old_home, tmp_path):
    target = str(tmp_path / "etc" / "settings.json")
    settings.save({"theme": "planet"}, target)
    old_home("root", '{"theme": "neon"}')
    assert settings.migrate_legacy(target) is None and settings.read_file(target)[0]["theme"] == "planet"


@pytest.mark.parametrize(("old", "percent"), [(1, 10), (7, 100), (40, 40)])
def test_migrate_converts_the_old_brightness_scale(old_home, tmp_path, old, percent):
    old_home("root", json.dumps({"brightness": old}))
    target = str(tmp_path / "etc" / "settings.json")
    settings.migrate_legacy(target)
    assert settings.read_file(target)[0]["brightness"] == percent


@pytest.mark.parametrize("trap", ["pipe", "link", "zero", "oversized", "damaged", "foreign", "linked_folder"])
def test_migrate_skips_what_is_no_plain_file_of_that_home(old_home, tmp_path, trap):
    """Guards: security refusal: a home chooses the file root opens."""
    file = old_home("ana", group="wheel", stamp=2000, uid=os.getuid() + 1 if trap == "foreign" else None,
                    text='{"theme": "nov' if trap == "damaged" else '{"theme": "neon"}')
    good = old_home("bia", '{"theme": "planet"}', group="wheel")
    if trap in ("pipe", "link", "zero"):
        file.unlink()
    if trap == "pipe":
        os.mkfifo(file)
    elif trap == "link":
        file.symlink_to(old_home("visitor", '{"theme": "neon"}'))
    elif trap == "zero":
        file.symlink_to("/dev/zero")
    elif trap == "oversized":
        file.write_text('{"theme": "neon"}' + " " * settings.MAX_FILE_SIZE)
    elif trap == "linked_folder":
        file.unlink()
        file.parent.rmdir()
        file.parent.symlink_to("/dev")
    target = str(tmp_path / "etc" / "settings.json")
    assert settings.migrate_legacy(target) == str(good)
    assert settings.read_file(target)[0]["theme"] == "planet"


def test_store_detects_changes(tmp_path):
    path = str(tmp_path / "s.json")
    settings.save({"brightness": 50}, path)
    store = settings.SettingsStore(path)
    assert store.refresh() == set()
    settings.save({"brightness": 60, "theme": "planet"}, path)
    assert store.refresh() == {"brightness", "theme"}
    assert store.get()["brightness"] == 60
