"""Generated documentation stays in sync with the code."""

import importlib.util
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def test_compatibility_page_matches_the_registry():
    """docs/compatibilidade.md is generated from bsmd/displays/registry.py:
    run tools/make_compat.py after adding or promoting a driver."""
    result = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_compat.py"), "--check"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_aur_package_matches_the_biglinux_one():
    """pkgbuild/aur/ is generated from pkgbuild/PKGBUILD: run tools/make_aur.py after changing it."""
    result = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_aur.py"), "--check"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr



def load_make_aur():
    spec = importlib.util.spec_from_file_location("make_aur", os.path.join(ROOT, "tools", "make_aur.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("on_disk", "current"), [
    ("pkgver=5.6.1\npkgrel=1\n", True),
    # makepkg writes back what pkgver() prints: git describe of v5.6.1, 5 commits later
    ("pkgver=5.6.1.r5.g583cdcb\npkgrel=1\n", True),
    ("pkgver=5.6.0\npkgrel=1\n", False),
    # a makepkg build of an older version is stale, not current
    ("pkgver=5.6.0.r5.g583cdcb\npkgrel=1\n", False),
    ("pkgver=5.6.1.r5.g583cdcb\npkgrel=2\n", False),
    (None, False),
])
def test_aur_check_tolerates_built_pkgver(tmp_path, on_disk, current):
    """Guards: regression: a local makepkg build is current, a stale version is not."""
    path = tmp_path / "PKGBUILD"
    if on_disk is not None:
        path.write_text(on_disk, encoding="utf-8")
    assert load_make_aur().is_current(str(path), "pkgver=5.6.1\npkgrel=1\n") is current

def test_aur_package_installs_to_the_real_paths():
    with open(os.path.join(ROOT, "pkgbuild", "aur", "PKGBUILD"), encoding="utf-8") as fh:
        text = fh.read()
    package = text[text.index("package() {"):]
    assert "${pkgname}" not in package and "$pkgname" not in package     # would be ...-git
    assert "pkgname=big-screen-monitor-display-git" in text and "conflicts=" in text


def test_documentation_index_links_exist():
    import re
    index = os.path.join(ROOT, "docs", "README.md")
    with open(index, encoding="utf-8") as fh:
        links = re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", fh.read())
    missing = [link for link in links if not link.startswith("http")
               and not os.path.exists(os.path.normpath(os.path.join(ROOT, "docs", link)))]
    assert not missing, missing


def test_workflow_actions_are_pinned_to_a_commit():
    """Supply chain: a tag (@v7) can be moved to other code; a commit hash cannot."""
    import glob
    import re
    loose = []
    for path in glob.glob(os.path.join(ROOT, ".github", "workflows", "*.yml")):
        with open(path, encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                match = re.search(r"uses:\s*([^\s#]+)", line)
                if match and not re.search(r"^[.$]/|@[0-9a-f]{40}$", match.group(1)):
                    loose.append(f"{os.path.basename(path)}:{number}: {match.group(1)}")
    assert not loose, loose


def test_workflows_run_code_without_a_writing_token():
    """Dependencies from pip, Gradle and container images run in these jobs: only the job that
    publishes the APK, which builds nothing, may hold a token that writes to the repository."""
    import re
    pending = {"install.yml",                          # waits for the choice between pinned and current images
               "translate-and-build-package.yml"}      # cancels its own run with its token
    names = set(os.listdir(os.path.join(ROOT, ".github", "workflows")))
    assert pending <= names and "tests.yml" in names
    for name in sorted(names - pending):
        text = read(".github", "workflows", name)
        assert re.search(r"(?m)^permissions:\n  contents: read$", text), name
        assert text.count("uses: actions/checkout@") == text.count("persist-credentials: false"), name
        writers = [job for job in re.split(r"(?m)^  (?=[\w-]+:$)", text)
                   if re.search(r"contents: write|write-all", job)]
        assert [job.partition(":")[0] for job in writers] == (["release"] if name == "android.yml" else []), name
        assert not any("gradle -p" in job for job in writers)


def test_mirror_waits_for_the_published_release():
    """A tag whose APK is refused must not reach the repository the BigLinux package is built from."""
    import re
    mirror = read(".github", "workflows", "mirror-biglinux.yml")
    triggers = re.findall(r"(?m)^  (\w+):", mirror.partition("\non:\n")[2].partition("\npermissions:")[0])
    assert triggers == ["workflow_call", "workflow_dispatch"]
    jobs = dict(re.findall(r"(?ms)^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)",
                           read(".github", "workflows", "android.yml").partition("\njobs:\n")[2]))
    assert "    uses: $/.github/workflows/mirror-biglinux.yml\n" in jobs["mirror"]
    assert "    needs: release\n" in jobs["mirror"] and "    needs: apk\n" in jobs["release"]
    assert "if:" not in jobs["mirror"] and "secrets: inherit" not in jobs["mirror"]


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
        return fh.read()


def test_security_page_lists_every_privileged_operation():
    """docs/04 against the helper's verbs, the display commands, the polkit actions and the device list."""
    import re

    from bsmd import settings
    page = read("docs", "04-seguranca-permissoes.md")
    rows = dict(re.findall(r"(?m)^\| `([a-z-]+)[^`]*` \| (.*) \|$", page))
    helper = read("usr", "lib", "big-screen-monitor-display", "bsm-helper")
    assert set(rows) == set(re.findall(r'verb == "([a-z-]+)"', helper))
    actions = rows["display-command"].partition("ações ")[2].partition(")")[0]
    assert set(re.findall(r"`(\w+)`", actions)) == set(settings.SPOOL_ACTIONS)
    for verb, limit in (("apply-settings", settings.MAX_FILE_SIZE), ("import-wallpaper", 8 << 20)):
        assert f"≤ {limit >> 20} MiB" in rows[verb]
    policy = read("usr", "share", "polkit-1", "actions", "br.com.biglinux.big-screen-monitor-display.policy")
    text = page.partition("A política tem cinco ações")[2].partition("Todas pedem")[0]
    named = set(re.findall(r"`([a-z-]+)`", text))
    assert named == set(re.findall(r'<action id="br\.com\.[a-z.-]+-display\.([a-z-]+)"', policy))
    unit = read("usr", "lib", "systemd", "system", "big-screen-monitor-display.service")
    assert set(re.findall(r"`(char-[\w-]+)`", page)) == set(re.findall(r"(?m)^DeviceAllow=(\S+)", unit))


def test_readme_quotes_the_real_unit():
    import re
    unit = read("usr", "lib", "systemd", "system", "big-screen-monitor-display.service").splitlines()
    block = read("README.md").partition("```ini\nType=notify")[2].partition("```")[0]
    quoted = re.split(r" · |\n", ("Type=notify" + block).strip())
    assert len(quoted) > 15
    assert not [line for line in quoted if line not in unit]


def test_foston_pages_quote_the_credit_window():
    from bsmd.displays.foston import driver
    windows_ce, bigfoston = driver.FostonDisplay.WINDOW >> 10, driver.FostonLinuxDisplay.WINDOW >> 10
    flow = " ".join(read("docs", "foston-fs707dc", "06-protocolo-fsp.md").split())
    assert f"no máximo {windows_ce} KiB sem crédito no Windows CE e {bigfoston} KiB no BigFoston OS" in flow
    design = read("docs", "foston-fs707dc", "04-alternativas-e-arquitetura.md")
    assert f"janela de créditos {windows_ce} KiB" in design and f"mais de {windows_ce} KiB sem confirmação" in design


def test_foston_udev_rule_is_in_the_tree():
    import re
    page = read("docs", "foston-fs707dc", "09-instalacao-configuracao.md")
    rule = re.search(r"sudo install -m644 (\S+) /etc/udev/rules\.d/", page).group(1)
    assert "045e" in read(rule)


@pytest.mark.parametrize("script, target", [
    ("make_aur.py", ("pkgbuild", "aur", "PKGBUILD")), ("make_compat.py", ("docs", "compatibilidade.md"))])
@pytest.mark.parametrize("argument", ["--chek", "--check=1", "check"])
def test_generator_refuses_unknown_argument(tmp_path, script, target, argument):
    """A mistyped --check used to rewrite the files: run on a copy of the tree they read."""
    import shutil
    for part in ("tools", "pkgbuild", "usr/share/big-screen-monitor-display/bsmd"):
        shutil.copytree(os.path.join(ROOT, part), tmp_path / part,
                        ignore=shutil.ignore_patterns("__pycache__", "*.png"))
    generated = tmp_path.joinpath(*target)
    generated.parent.mkdir(exist_ok=True)
    generated.write_text("stale\n", encoding="utf-8")
    result = subprocess.run([sys.executable, str(tmp_path / "tools" / script), argument],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 2 and argument.partition("=")[0] in result.stderr
    assert generated.read_text(encoding="utf-8") == "stale\n"


@pytest.mark.parametrize("line, changed", [
    ("pkgname=big-screen-monitor-display\n", "pkgname='big-screen-monitor-display'\n"),
    ("pkgrel=$(date +%H%M)\n", "pkgrel=1\n"),
    ('url="https://github.com/biglinux/$pkgname"\n', "url='https://github.com/biglinux/big-screen-monitor-display'\n"),
    ('provides=("$pkgname")\n', "provides=($pkgname)\n"),
    ('source=("git+https://github.com/biglinux/$pkgname.git")\n', "source=()\n"),
    ('if [ -e "pkgbuild.install" ];then\n', "if [ -f pkgbuild.install ]; then\n")])
def test_aur_recipe_refuses_unknown_shape(tmp_path, monkeypatch, line, changed):
    """A line the generator does not find would leave the BigLinux value in the AUR recipe."""
    spec = importlib.util.spec_from_file_location("make_aur_shape", os.path.join(ROOT, "tools", "make_aur.py"))
    make_aur = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_aur)
    recipe = read("pkgbuild", "PKGBUILD")
    assert line in recipe
    source = tmp_path / "PKGBUILD"
    source.write_text(recipe.replace(line, changed), encoding="utf-8")
    monkeypatch.setattr(make_aur, "SRC", str(source))
    with pytest.raises(SystemExit, match="make_aur.py"):
        make_aur.render()
