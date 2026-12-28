"""The polkit helper accepts only validated settings and fixed verbs."""

import importlib.machinery
import importlib.util
import io
import json
import os
import types

import pytest

from bsmd import settings

HELPER = os.path.join(os.path.dirname(__file__), "..", "usr", "lib", "big-screen-monitor-display", "bsm-helper")


@pytest.fixture
def helper(monkeypatch, tmp_path, capsys):
    loader = importlib.machinery.SourceFileLoader("bsm_helper", HELPER)
    spec = importlib.util.spec_from_loader("bsm_helper", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module, "APP_DIR", os.path.join(os.path.dirname(HELPER), "..", "..", "share",
                                                        "big-screen-monitor-display"))
    target = tmp_path / "etc" / "settings.json"
    monkeypatch.setattr(settings, "SYSTEM_CONFIG", str(target))
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)

    def run(argv, stdin=b""):
        monkeypatch.setattr(module.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(stdin)))
        try:
            code = module.main(argv)
        except SystemExit as exit_:
            code = exit_.code
        out = capsys.readouterr().out.strip().splitlines()
        return code, json.loads(out[-1]) if out else {}

    run.target = target
    run.calls = calls
    run.module = module
    return run


def test_apply_settings_validates_and_writes(helper):
    code, reply = helper(["apply-settings"], json.dumps({"theme": "planet", "brightness": 999,
                                                          "evil": "rm -rf /"}).encode())
    assert code == 0 and reply["ok"]
    written = json.loads(helper.target.read_text())
    assert written["theme"] == "planet" and written["brightness"] == 100 and "evil" not in written
    assert reply["problems"]


def test_invalid_json_is_rejected(helper):
    code, reply = helper(["apply-settings"], b"{nope")
    assert code == 2 and not reply["ok"]
    assert not helper.target.exists()


def test_oversized_input_is_rejected(helper):
    code, reply = helper(["apply-settings"], b" " * (settings.MAX_FILE_SIZE + 1))
    assert code == 2 and "large" in reply["error"]


@pytest.mark.parametrize("payload", [b"[" * 200_000, b"[]", b"null", b'{"changes": []}', b'{"changes": null}'])
def test_apply_settings_rejects_other_shapes(helper, payload):
    code, reply = helper(["apply-settings"], payload)
    assert code == 2 and not reply["ok"] and not helper.target.exists()


@pytest.mark.parametrize("changed", ['{"x": %s}', '{"kojiro": %s}', '{"displays": {"usb-1": {"name": %s}}}'])
def test_deeply_nested_changes_are_rejected(helper, changed):
    settings.save({"theme": "planet"}, str(helper.target))
    before = helper.target.read_text()
    code, reply = helper(["apply-settings"], ('{"changes": %s}' % changed % ("[" * 2000 + "]" * 2000)).encode())
    assert code == 2 and "invalid JSON" in reply["error"]
    assert helper.target.read_text() == before


def test_apply_settings_merges_only_the_changes(helper):
    """The rest of the payload is for a helper that does not know "changes"."""
    settings.save({"theme": "planet", "brightness": 25, "displays": {"usb-1-2": {"name": "Desk", "theme": "kojiro"}}},
                  str(helper.target))
    payload = dict(settings.defaults(), changes={"std_scheme": "nord", "displays": {"usb-1-2": {"theme": None}}})
    code, reply = helper(["apply-settings"], json.dumps(payload).encode())
    written = settings.read_file(str(helper.target))[0]
    assert code == 0 and reply["ok"]
    assert (written["theme"], written["brightness"], written["std_scheme"]) == ("planet", 25, "nord")
    assert written["displays"] == {"usb-1-2": {"name": "Desk"}}


def test_apply_settings_replaces_only_a_damaged_file(helper):
    settings.save({"theme": "planet", "brightness": 25}, str(helper.target))
    payload = json.dumps(dict(settings.defaults(), std_scheme="nord", changes={"std_scheme": "nord"},
                              over_damage=True)).encode()
    assert helper(["apply-settings"], payload)[0] == 0
    written = settings.read_file(str(helper.target))[0]
    assert (written["theme"], written["brightness"], written["std_scheme"]) == ("planet", 25, "nord")
    helper.target.write_text("{damaged")
    assert helper(["apply-settings"], payload)[0] == 0
    assert settings.read_file(str(helper.target))[0] == dict(settings.defaults(), std_scheme="nord")


@pytest.mark.parametrize("extra", ['"x": ' + "[" * 1000 + "]" * 1000, '"x": "\\ud800"',
                                   '"overlay_opacity": 1' + "0" * 400])
def test_apply_settings_survives_odd_files_and_payloads(helper, extra):
    helper.target.parent.mkdir()
    text = '{"theme": "planet", ' + extra + "}"
    helper.target.write_text(text)
    assert helper(["apply-settings"], b'{"changes": {"brightness": 20}}')[0] == 0
    assert settings.read_file(str(helper.target))[0]["theme"] == "planet"
    assert (helper.target.parent / "settings.json.bak").read_text() == text
    assert helper(["apply-settings"], text.encode())[0] == 0


def test_migrate_opens_the_directories_of_an_earlier_version(helper, monkeypatch):
    monkeypatch.setattr(settings, "migrate_legacy", lambda target: None)
    assert helper(["migrate"])[0] == 0 and not helper.target.parent.exists()
    wallpapers = helper.target.parent / "wallpapers"
    wallpapers.mkdir(parents=True, mode=0o700)
    helper.target.parent.chmod(0o700)
    assert helper(["migrate"])[0] == 0
    assert [path.stat().st_mode & 0o777 for path in (helper.target.parent, wallpapers)] == [0o755, 0o755]


def test_migrate_opens_the_settings_file(helper, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "migrate_legacy", lambda target: None)
    helper.target.parent.mkdir()
    helper.target.write_text("{}")
    helper.target.chmod(0o600)
    assert helper(["migrate"])[0] == 0
    assert helper.target.stat().st_mode & 0o777 == 0o644
    private = tmp_path / "private"
    private.write_text("secret")
    private.chmod(0o600)
    helper.target.unlink()
    helper.target.symlink_to(private)
    assert helper(["migrate"])[0] == 0
    assert private.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("step", ["fdopen", "rename"])
def test_failed_command_leaves_no_file(helper, tmp_path, monkeypatch, step):
    spool = tmp_path / "commands"
    spool.mkdir()
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(spool))

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(helper.module.os, step, full)
    code, reply = helper(["display-command"], b'{"action": "reconnect"}')
    monkeypatch.undo()
    assert code == 2 and "space" in reply["error"] and not list(spool.iterdir())


def test_a_private_umask_leaves_everything_readable(helper, tmp_path, monkeypatch):
    spool = tmp_path / "commands"
    spool.mkdir()
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(spool))
    helper.target.parent.mkdir(mode=0o700)               # left by an earlier version
    previous = os.umask(0o077)
    try:
        assert helper(["apply-settings"], b"{}")[0] == 0
        assert helper(["import-wallpaper"], _png())[0] == 0
        assert helper(["display-command"], b'{"action": "reconnect"}')[0] == 0
    finally:
        os.umask(previous)
    modes = {path: path.stat().st_mode & 0o777 for path in (
        helper.target.parent, helper.target, helper.target.parent / "wallpapers", *spool.iterdir())}
    assert sorted(modes.values()) == [0o644, 0o644, 0o755, 0o755]


def test_only_root_may_run_it(helper, monkeypatch):
    monkeypatch.setattr(helper.module.os, "geteuid", lambda: 1000)
    code, reply = helper(["apply-settings"], b"{}")
    assert code == 2 and "root" in reply["error"] and not helper.target.exists()


def test_oversized_command_and_image_are_rejected(helper, tmp_path, monkeypatch):
    spool = tmp_path / "commands"
    spool.mkdir()
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(spool))
    code, _reply = helper(["display-command"], b'{"action": "reconnect"}' + b" " * 5000)
    assert code == 2 and not list(spool.iterdir())
    monkeypatch.setattr(helper.module, "MAX_IMAGE", len(_png()) - 2)
    code, reply = helper(["import-wallpaper"], _png())
    assert code == 2 and not reply["ok"]


@pytest.mark.parametrize("argv", [["service", "mask"], ["service"], ["service", "restart", "x"],
                                  ["shell", "id"], ["apply-settings", "extra"], []])
def test_only_fixed_verbs(helper, argv):
    code, reply = helper(argv, b"{}")
    assert code == 2 and not reply["ok"]
    assert helper.calls == [] and not helper.target.exists()


def test_service_verbs_target_only_this_unit(helper):
    for verb in ("start", "stop", "restart", "enable", "disable"):
        code, reply = helper(["service", verb])
        assert code == 0 and reply["ok"]
    assert all(call[0] == "/usr/bin/systemctl" and call[-1] == "big-screen-monitor-display.service"
               for call in helper.calls)
    assert ["/usr/bin/systemctl", "enable", "--now", "big-screen-monitor-display.service"] in helper.calls


def test_recover_sends_sigusr1(helper):
    code, _reply = helper(["recover"])
    assert code == 0
    assert helper.calls[-1] == ["/usr/bin/systemctl", "kill", "--signal=SIGUSR1", "--kill-whom=main",
                                "big-screen-monitor-display.service"]


def test_display_command_goes_to_the_spool(helper, tmp_path, monkeypatch):
    spool = tmp_path / "run" / "commands"
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(spool))
    code, reply = helper(["display-command"], b'{"action": "pattern", "pattern": "bars", "display": "usb-1-2"}')
    assert code == 2 and "not running" in reply["error"]        # no spool: service down
    spool.mkdir(parents=True)
    code, reply = helper(["display-command"], b'{"action": "pattern", "pattern": "bars", "display": "usb-1-2",'
                                              b' "seconds": 999, "extra": "x"}')
    assert code == 0 and reply["ok"]
    (written,) = spool.iterdir()
    assert json.loads(written.read_text()) == {"action": "pattern", "pattern": "bars", "display": "usb-1-2",
                                               "seconds": 60}


@pytest.mark.parametrize("payload", [b'{"action": "flash"}', b'{"action": "pattern", "pattern": "../x"}',
                                     b'{"action": "reconnect", "display": "../../etc"}', b"not json",
                                     b'{"action": "reconnect", "display": "' + b"a" * 5000 + b'"}'])
def test_display_command_rejects_bad_input(helper, tmp_path, monkeypatch, payload):
    spool = tmp_path / "commands"
    spool.mkdir()
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(spool))
    code, reply = helper(["display-command"], payload)
    assert code == 2 and not reply["ok"] and not list(spool.iterdir())


def test_display_command_refuses_symlinked_spool(helper, tmp_path, monkeypatch):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "commands"
    link.symlink_to(target)
    monkeypatch.setattr(helper.module, "SPOOL_DIR", str(link))
    code, _reply = helper(["display-command"], b'{"action": "reconnect"}')
    assert code == 2 and not list(target.iterdir())


def _png():
    import io
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (1, 2, 3)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_wallpaper_import_and_removal(helper, tmp_path):
    code, reply = helper(["import-wallpaper"], _png())
    assert code == 0 and reply["ok"]
    stored = helper.target.parent / "wallpapers" / f"{reply['id']}.png"
    assert stored.exists() and oct(stored.stat().st_mode & 0o777) == "0o644"
    code, reply2 = helper(["remove-wallpaper", reply["id"]])
    assert code == 0 and not stored.exists()


@pytest.mark.parametrize("payload", [b"not an image", b"\x89PNG\r\n\x1a\n" + b"\x00" * 50, b"GIF89a....."])
def test_wallpaper_import_rejects_non_png(helper, payload):
    code, reply = helper(["import-wallpaper"], payload)
    assert code == 2 and not reply["ok"]
    wallpapers = helper.target.parent / "wallpapers"
    assert not wallpapers.exists() or not list(wallpapers.iterdir())


@pytest.mark.parametrize("bad_id", ["../../etc/passwd", "x" * 32, ""])
def test_wallpaper_removal_rejects_bad_ids(helper, bad_id):
    code, reply = helper(["remove-wallpaper", bad_id])
    assert code == 2 and not reply["ok"]


def test_wallpaper_removal_stays_in_its_folder(helper):
    """Guards: security refusal: this command runs as root."""
    (helper.target.parent / "wallpapers").mkdir(parents=True)
    outside = helper.target.parent / "secret.png"
    outside.write_bytes(_png())
    code, reply = helper(["remove-wallpaper", "../secret"])
    assert code == 2 and not reply["ok"] and outside.exists()


def test_privileged_writes_need_an_administrator():
    """Only administrators (wheel, local and active) skip the password; nobody else
    may change system settings, wallpapers or send display commands without one."""
    import re
    root = os.path.join(os.path.dirname(__file__), "..", "usr", "share", "polkit-1")
    with open(os.path.join(root, "actions", "br.com.biglinux.big-screen-monitor-display.policy"),
              encoding="utf-8") as fh:
        policy = fh.read()
    actions = re.findall(r'<action id="([^"]+)">(.*?)</action>', policy, re.S)
    assert len(actions) == 5
    for action, body in actions:
        assert dict(re.findall(r"<allow_(\w+)>([^<]+)</allow_", body)) == {
            "any": "auth_admin", "inactive": "auth_admin", "active": "auth_admin_keep"}, action
    with open(os.path.join(root, "rules.d", "50-big-screen-monitor-display.rules"), encoding="utf-8") as fh:
        rule = fh.read()
    assert 'action.id.indexOf("br.com.biglinux.big-screen-monitor-display.") == 0' in rule
    assert 'subject.local && subject.active && subject.isInGroup("wheel")' in rule
