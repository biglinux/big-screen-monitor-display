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
                if match and not match.group(1).startswith("./") and not re.search(r"@[0-9a-f]{40}$", match.group(1)):
                    loose.append(f"{os.path.basename(path)}:{number}: {match.group(1)}")
    assert not loose, loose
