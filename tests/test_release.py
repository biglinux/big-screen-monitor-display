"""tools/release.sh: what stops a release, with stand-ins for git, gh and python3.

The script runs in a throwaway tree and finds only the stand-ins, so nothing is
tagged or sent.
"""

import os
import shutil
import subprocess

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# The repository a release leaves from: main, clean, up to date and without the tag.
GIT = """echo "$*" >> "$GIT_LOG"
case "$1 ${2-}" in
    "branch --show-current") echo "${BRANCH-main}" ;;
    "status --porcelain") echo "${DIRTY-}" ;;
    "rev-parse HEAD") echo aaaa ;;
    "rev-parse origin/main") echo "${REMOTE_HEAD-aaaa}" ;;
    "rev-parse -q") exit "${NO_LOCAL_TAG-1}" ;;
    "rev-parse --short") echo aaaa ;;
    "ls-remote --exit-code") exit "${NO_REMOTE_TAG-2}" ;;
    "remote get-url") echo git@github.com:someone/monitor.git ;;
    "push origin") exit "${PUSH-0}" ;;
esac"""


@pytest.fixture
def release(tmp_path):
    tree = tmp_path / "tree"
    package = tree / "usr/share/big-screen-monitor-display/bsmd"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text('__version__ = "1.2.3"\n')
    (tree / "CHANGELOG.md").write_text("## [1.2.3] - today\n")
    (tree / "tools").mkdir()
    shutil.copy(os.path.join(ROOT, "tools", "release.sh"), tree / "tools")
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in (("git", GIT), ("gh", 'echo "${TESTS-success}"'), ("python3", 'exit "${VERSIONS-0}"')):
        (tools / name).write_text(f"#!{shutil.which('bash')}\n{body}\n")
        (tools / name).chmod(0o755)
    for name in ("dirname", "sed", "grep"):
        (tools / name).symlink_to(shutil.which(name))
    log = tmp_path / "git.log"

    def run(*arguments, **state):
        log.write_text("")
        result = subprocess.run([shutil.which("bash"), str(tree / "tools/release.sh"), *arguments], check=False,
                                capture_output=True, text=True, timeout=30,
                                env={"PATH": str(tools), "GIT_LOG": str(log), **state})
        calls = log.read_text().splitlines()
        return result, [call for call in calls if call.startswith(("tag", "push"))]

    run.tree = tree
    return run


CREATE = "tag -a v1.2.3 -m Big Screen Monitor Display 1.2.3"


def test_ready_release_sends_the_tag(release):
    result, changes = release()
    assert result.returncode == 0, result.stderr
    assert changes == [CREATE, "push origin v1.2.3"]


def test_dry_run_changes_nothing(release):
    result, changes = release("--dry-run")
    assert result.returncode == 0, result.stderr
    assert "v1.2.3" in result.stdout and changes == []


@pytest.mark.parametrize("arguments", [["--dryrun"], ["--help"], ["-n"], [""], ["--dry-run", "now"], ["v1.2.3"]])
def test_other_arguments_publish_nothing(release, arguments):
    result, changes = release(*arguments)
    assert result.returncode != 0 and changes == []
    assert "--dry-run" in result.stderr


@pytest.mark.parametrize("state,reason", [
    ({"VERSIONS": "1"}, "versões divergentes"),
    ({"BRANCH": "dev"}, "branch main"),
    ({"DIRTY": " M README.md"}, "não commitadas"),
    ({"REMOTE_HEAD": "bbbb"}, "difere da origin/main"),
    ({"NO_LOCAL_TAG": "0"}, "já existe"),
    ({"NO_REMOTE_TAG": "0"}, "já existe no GitHub"),
    ({"TESTS": "failure"}, "não está verde"),
    ({"TESTS": ""}, "sem execução"),
])
def test_unready_release_is_refused(release, state, reason):
    result, changes = release(**state)
    assert result.returncode != 0 and changes == []
    assert reason in result.stderr


def test_version_without_changelog_is_refused(release):
    (release.tree / "CHANGELOG.md").write_text("## [1.2.2] - before\n")
    result, changes = release()
    assert result.returncode != 0 and changes == []
    assert "CHANGELOG.md" in result.stderr


def test_failed_push_leaves_no_tag_behind(release):
    result, changes = release(PUSH="1")
    assert result.returncode != 0
    assert changes == [CREATE, "push origin v1.2.3", "tag -d v1.2.3"]
