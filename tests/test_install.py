"""install-system.sh / uninstall-system.sh in a staging directory (no root).

Covers a clean install, a repeated install (idempotent), an upgrade over the
files of the first tray apps (pull request #11), settings preservation and
backup, rollback to the previous settings, removal, and the dependency lists
per distribution family.
"""

import importlib.util
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
INSTALL = os.path.join(ROOT, "install-system.sh")
UNINSTALL = os.path.join(ROOT, "uninstall-system.sh")
MANIFEST = "usr/lib/big-screen-monitor-display/install-manifest"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def run(script, *args, env=None):
    result = subprocess.run(["bash", script, *args], capture_output=True, text=True, timeout=120, check=False,
                            env=dict(os.environ, **(env or {})))
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def manifest(dest):
    return (dest / MANIFEST).read_text().split()


def test_clean_install_and_idempotent_reinstall(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    files = manifest(dest)
    for wanted in ("/usr/bin/big-screen-monitor-tray", "/usr/bin/big-screen-monitor-deepcool",
                   "/usr/share/applications/big-screen-monitor-tray.desktop",
                   "/usr/share/applications/br.com.biglinux.BigScreenMonitorDisplay.desktop",
                   "/usr/share/applications/big-screen-monitor-deepcool.desktop",
                   "/usr/share/icons/hicolor/scalable/apps/big-screen-monitor-deepcool.svg",
                   "/usr/share/big-screen-monitor-display/traykit/base.py",
                   "/usr/share/big-screen-monitor-display/bsmd/control.py",
                   "/usr/lib/systemd/system/big-screen-monitor-display.service",
                   "/usr/lib/udev/rules.d/70-big-screen-monitor-display.rules",
                   "/etc/xdg/autostart/big-screen-monitor-media.desktop"):
        assert wanted in files, wanted
        assert (dest / wanted.lstrip("/")).exists() or (dest / wanted.lstrip("/")).is_symlink()
    assert os.access(dest / "usr/bin/big-screen-monitor-tray", os.X_OK)
    assert not any("__pycache__" in f for f in files)
    assert not (dest / "etc/big-screen-monitor-display").exists()      # settings are never shipped
    run(INSTALL, "--destdir", str(dest))
    assert manifest(dest) == files


def test_upgrade_keeps_settings_and_cleans_first_tray_version(tmp_path):
    dest = tmp_path / "root"
    settings = dest / "etc/big-screen-monitor-display/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "planet", "brightness": 33}\n')
    bin_dir = dest / "usr/bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "deepcool-digital.sh").write_text(
        "#!/bin/bash\nexec python3 /usr/share/big-screen-monitor-display/tray/main.py\n")
    (bin_dir / "deepcool-digital").symlink_to("/usr/bin/deepcool-digital.sh")
    (bin_dir / "screen-monitor-tray").write_text("#!/bin/bash\necho another program\n")   # not ours
    old_app = dest / "usr/share/big-screen-monitor-display/tray"
    old_app.mkdir(parents=True)
    (old_app / "app.py").write_text("# old module\n")
    output = run(INSTALL, "--destdir", str(dest))
    assert json.loads(settings.read_text()) == {"theme": "planet", "brightness": 33}
    backups = list(settings.parent.glob("settings.json.pre-install-*"))
    assert len(backups) == 1 and backups[0].read_text() == settings.read_text()
    assert not (bin_dir / "deepcool-digital.sh").exists() and not (bin_dir / "deepcool-digital").is_symlink()
    assert (bin_dir / "screen-monitor-tray").exists()
    assert not old_app.exists()                                       # removed modules do not linger
    assert "removed old usr/bin/deepcool-digital.sh" in output


def test_changed_conffile_is_kept(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    conffile = dest / "etc/xdg/autostart/big-screen-monitor-media.desktop"
    conffile.write_text("[Desktop Entry]\nHidden=true\n")
    run(INSTALL, "--destdir", str(dest))
    assert conffile.read_text() == "[Desktop Entry]\nHidden=true\n"
    assert (dest / "etc/xdg/autostart/big-screen-monitor-media.desktop.new").exists()
    run(UNINSTALL, "--destdir", str(dest))
    assert not list((dest / "etc/xdg/autostart").iterdir())


def test_rollback_restores_previous_settings(tmp_path):
    """An upgrade leaves a verified copy; putting it back restores the old settings."""
    dest = tmp_path / "root"
    settings = dest / "etc/big-screen-monitor-display/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "gkrellm"}\n')
    run(INSTALL, "--destdir", str(dest))
    settings.write_text('{"theme": "kojiro"}\n')                      # changed after the upgrade
    backup = next(settings.parent.glob("settings.json.pre-install-*"))
    shutil.copy2(backup, settings)
    assert json.loads(settings.read_text()) == {"theme": "gkrellm"}


def test_uninstall_removes_only_installed_files(tmp_path):
    dest = tmp_path / "root"
    settings = dest / "etc/big-screen-monitor-display/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text("{}\n")
    foreign = dest / "usr/share/applications/someone-else.desktop"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("[Desktop Entry]\n")
    run(INSTALL, "--destdir", str(dest))
    files = manifest(dest)
    run(UNINSTALL, "--destdir", str(dest))
    for file in files:
        assert not (dest / file.lstrip("/")).exists(), file
    assert foreign.exists() and settings.exists()
    run(UNINSTALL, "--destdir", str(dest), "--purge")
    assert not settings.parent.exists()
    assert list((dest / "var/backups").glob("big-screen-monitor-display-*.tar.gz"))


def test_purge_removes_the_service_state(tmp_path):
    """Paired phones and this computer's key, also when the settings were never saved."""
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    state = dest / "var/lib/private/big-screen-monitor-display"
    (state / "android").mkdir(parents=True)
    other = dest / "var/lib/private/another-service"
    other.mkdir()
    link = dest / "var/lib/big-screen-monitor-display"
    link.symlink_to("private/big-screen-monitor-display")
    run(UNINSTALL, "--destdir", str(dest))
    assert state.exists() and link.is_symlink()                       # kept without --purge
    run(UNINSTALL, "--destdir", str(dest), "--purge")
    assert not state.exists() and not link.is_symlink() and other.exists()


def test_unverified_settings_copy_stops_the_purge(tmp_path):
    dest = tmp_path / "root"
    settings = dest / "etc/big-screen-monitor-display/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "planet"}\n')
    short_copy = f'case "$3" in -czf) echo short > "$4" ;; *) exec {shutil.which("tar")} "$@" ;; esac'
    tools = stubs(tmp_path / "bin", tar=short_copy)
    result = subprocess.run(["bash", UNINSTALL, "--destdir", str(dest), "--purge"], capture_output=True, text=True,
                            timeout=120, check=False, env=dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"))
    assert result.returncode != 0 and settings.read_text() == '{"theme": "planet"}\n'


def test_uninstall_keeps_another_program_under_an_old_name(tmp_path):
    dest = tmp_path / "root"
    names = {"usr/bin/deepcool-digital": "exec /opt/deepcool/app\n",
             "usr/bin/screen-monitor-tray": "exec /usr/share/big-screen-monitor-display/tray\n"}
    (dest / "usr/bin").mkdir(parents=True)
    for name, text in names.items():
        (dest / name).write_text(text)
    run(UNINSTALL, "--destdir", str(dest))
    assert [name for name in names if (dest / name).exists()] == ["usr/bin/deepcool-digital"]


def test_uninstall_never_leaves_the_installed_places(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    foreign = dest / "home/someone/notes"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("mine")
    with open(dest / MANIFEST, "a") as handle:
        handle.write("/home/someone/notes\n")
    run(UNINSTALL, "--destdir", str(dest))
    assert foreign.exists()


def test_upgrade_removes_files_no_longer_shipped(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    dropped, kept = dest / "usr/bin/big-screen-monitor-old", dest / "etc/xdg/autostart/old.desktop"
    for path in (dropped, kept):
        path.write_text("old")
    with open(dest / MANIFEST, "a") as handle:
        handle.write("/usr/bin/big-screen-monitor-old\n/etc/xdg/autostart/old.desktop\n")
    run(INSTALL, "--destdir", str(dest))
    assert not dropped.exists() and kept.exists()                     # /etc may hold the person's changes
    assert (dest / "usr/bin/big-screen-monitor-tray").exists()


def test_upgrade_without_gettext_keeps_the_translations(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    catalog = dest / "usr/share/locale/pt/LC_MESSAGES/big-screen-monitor-display.mo"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_bytes(b"compiled by the previous install")
    with open(dest / MANIFEST, "a") as handle:
        handle.write("/usr/share/locale/pt/LC_MESSAGES/big-screen-monitor-display.mo\n")
    tools = tmp_path / "bin"
    tools.mkdir()
    for folder in os.environ["PATH"].split(":"):
        for program in (os.listdir(folder) if os.path.isdir(folder) else ()):
            if program != "msgfmt" and not (tools / program).is_symlink():
                (tools / program).symlink_to(os.path.join(folder, program))
    run(INSTALL, "--destdir", str(dest), env={"PATH": str(tools)})
    assert catalog.exists()
    run(UNINSTALL, "--destdir", str(dest))
    assert not catalog.exists()


@pytest.mark.parametrize("script", [INSTALL, UNINSTALL])
@pytest.mark.parametrize("arguments", [["--destdir="], ["--destdir", ""], ["--destdir"]])
def test_empty_staging_directory_is_refused(tmp_path, script, arguments):
    # "id" answers an ordinary user and nothing else exists for the script: it could not touch the system.
    tools = stubs(tmp_path / "bin", id="echo 1000")
    for name in ("dirname", "sed", "head", "tr"):
        (tools / name).symlink_to(shutil.which(name))
    result = subprocess.run([shutil.which("bash"), script, *arguments], capture_output=True, text=True, timeout=30,
                            check=False, env={"PATH": str(tools), "LC_ALL": "C"})
    assert result.returncode != 0 and "--destdir needs a directory" in result.stderr


def test_strict_umask_still_installs_readable_files(tmp_path):
    dest = tmp_path / "root"
    subprocess.run(["bash", "-c", 'umask 077; exec bash "$@"', "sh", INSTALL, "--destdir", str(dest)],
                   check=True, capture_output=True, timeout=120)
    installed = list((dest / "usr").rglob("*"))
    assert installed and not [p for p in installed if not p.stat().st_mode & 0o004]


def test_unverified_settings_copy_stops_the_upgrade(tmp_path):
    """A full disk leaves a short copy: nothing may be replaced after it."""
    dest = tmp_path / "root"
    settings = dest / "etc/big-screen-monitor-display/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "planet"}\n')
    tools = stubs(tmp_path / "bin", cp=': > "${@: -1}"')
    result = subprocess.run(["bash", INSTALL, "--destdir", str(dest)], capture_output=True, text=True, timeout=120,
                            check=False, env=dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"))
    assert result.returncode == 1 and "could not verify" in result.stderr
    assert not (dest / "usr").exists() and settings.read_text() == '{"theme": "planet"}\n'


def stubs(directory, **scripts):
    directory.mkdir()
    for name, body in scripts.items():
        (directory / name).write_text(f"#!{shutil.which('bash')}\n{body}\n")
        (directory / name).chmod(0o755)
    return directory


@pytest.mark.parametrize("script", [INSTALL, UNINSTALL])
@pytest.mark.parametrize("manager,query", [("pacman", "-Qq"), ("rpm", "-q")])
def test_files_of_a_package_are_refused(tmp_path, script, manager, query):
    # Only these programs exist for the script, so it could change nothing even without the refusal.
    tools = stubs(tmp_path / "bin", id="echo 0", **{manager: f'[ "$1" = {query} ]'})
    for name in ("dirname", "sed", "head", "tr"):
        (tools / name).symlink_to(shutil.which(name))
    result = subprocess.run([shutil.which("bash"), script], capture_output=True, text=True, timeout=30, check=False,
                            env={"PATH": str(tools), "LC_ALL": "C"})
    assert result.returncode == 1
    assert "package" in result.stderr and "ERROR" in result.stderr and "python3" not in result.stderr


def loads_without_compiling(app_dir, shown):
    """The bytecode Python would use for bsmd/settings.py is there, unchecked and with the final path."""
    source = app_dir / "bsmd" / "settings.py"
    with open(importlib.util.cache_from_source(str(source)), "rb") as handle:
        data = handle.read()
    assert data[:4] == importlib.util.MAGIC_NUMBER and data[4:8] == b"\x01\0\0\0"      # PEP 552: hash, unchecked
    assert shown.encode() in data and str(app_dir).encode() not in data


def test_bytecode_is_installed(tmp_path):
    dest = tmp_path / "root"
    run(INSTALL, "--destdir", str(dest))
    loads_without_compiling(dest / "usr/share/big-screen-monitor-display",
                            "/usr/share/big-screen-monitor-display/bsmd/settings.py")


def test_package_holds_the_bytecode(tmp_path):
    pkgdir = tmp_path / "pkg"
    pkgdir.mkdir()
    recipe = os.path.join(ROOT, "pkgbuild")
    tools = stubs(tmp_path / "bin", msgfmt='while [ "$1" != -o ]; do shift; done; : > "$2"')
    subprocess.run(["bash", "-ec", "source PKGBUILD; package"], cwd=recipe, check=True, capture_output=True,
                   timeout=120, env=dict(os.environ, pkgdir=str(pkgdir), srcdir=str(tmp_path), startdir=recipe,
                                         PATH=f"{tools}:{os.environ['PATH']}"))
    loads_without_compiling(pkgdir / "usr/share/big-screen-monitor-display",
                            "/usr/share/big-screen-monitor-display/bsmd/settings.py")


@pytest.mark.parametrize("os_release,family,needles", [
    ('ID=manjaro\nID_LIKE=arch\n', "arch", ("python-pyqt6", "python-psutil", "gtk4")),
    ('ID=biglinux\nID_LIKE="manjaro arch"\n', "arch", ("python-pyqt6",)),
    ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"\n', "suse", ("-psutil", "-PyQt6", "typelib-1_0-Gtk-4_0")),
    ('ID="regataos"\nID_LIKE="opensuse suse"\n', "suse", ("-psutil", "-PyQt6")),
    ('ID=ubuntu\nID_LIKE=debian\n', "debian", ("python3-psutil", "python3-pyqt6", "svg")),
])
def test_dependency_lists(tmp_path, os_release, family, needles):
    path = tmp_path / "os-release"
    path.write_text(os_release)
    output = run(INSTALL, "--print-deps", env={"BSM_OS_RELEASE": str(path)})
    assert f"family: {family}" in output
    for needle in needles:
        assert needle in output, needle
    assert "tailscale" in output.split("optional:", 1)[1]          # remote access to Android displays


def test_pkgbuild_declares_tray_dependencies():
    with open(os.path.join(ROOT, "pkgbuild", "PKGBUILD"), encoding="utf-8") as handle:
        text = handle.read()
    assert "'python-pyqt6'" in text
    assert "screentray/main.py" in text and "deepcooltray/main.py" in text


def test_pkgbuild_declares_minimum_versions_and_remote_access():
    """GLibUnix needs GLib 2.80, Adw.Spinner libadwaita 1.6; Tailscale gives the Android display
    remote access (100.64.0.0/10 is allowed by the service unit)."""
    srcinfo = subprocess.run(["bash", "-c", 'source PKGBUILD; printf "%s\\n" "${depends[@]}" "${optdepends[@]}"'],
                             cwd=os.path.join(ROOT, "pkgbuild"), capture_output=True, text=True, check=True).stdout
    lines = srcinfo.splitlines()
    for wanted in ("python>=3.10", "glib2>=2.80", "libadwaita>=1.6", "openssl", "python-gobject", "python-psutil",
                   "qt6-svg", "libx11", "libxext"):
        assert wanted in lines, wanted
    assert any(line.startswith("tailscale: ") for line in lines)
    assert any(line.startswith("python-qrcode: ") for line in lines)


def test_upgrade_replaces_the_launcher_renamed_after_the_application_id(tmp_path):
    dest = tmp_path / "root"
    apps = dest / "usr/share/applications"
    apps.mkdir(parents=True)
    old = apps / "big-screen-monitor-display.desktop"
    old.write_text("[Desktop Entry]\nName=Big Screen Monitor Display\nExec=/usr/bin/big-screen-monitor-config.sh\n")
    run(INSTALL, "--destdir", str(dest))
    assert not old.exists()                                     # no second menu entry after an upgrade
    assert (apps / "br.com.biglinux.BigScreenMonitorDisplay.desktop").exists()
