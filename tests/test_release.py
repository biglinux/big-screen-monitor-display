"""tools/release.sh: what stops a release, with stand-ins for git, gh and python3.

The script runs in a throwaway tree and finds only the stand-ins, so nothing is
tagged or sent.
"""

import os
import re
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


# ---------------------------------------- the step that publishes the APK

def workflow_step(name, workflow="android.yml"):
    """The shell text of one step of a workflow."""
    with open(os.path.join(ROOT, ".github", "workflows", workflow), encoding="utf-8") as fh:
        step = fh.read().partition(f"- name: {name}\n")[2]
    body = []
    for line in step.partition("        run: |\n")[2].splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:])
    return step, "\n".join(body)


OFFICIAL = "de6c5e6452185cba9c8b60aa75b3708ad3d5a2db84ace7bc60b9dcdc8778cf73"
OTHER = "0" * 64
BUILD_TOOLS_36 = "Signer #1 certificate DN: CN=Someone\nSigner #1 certificate SHA-256 digest: {}\n"
BUILD_TOOLS_37 = "V2 Signer: certificate DN: CN=Someone\nV2 Signer: certificate SHA-256 digest: {}\n"


@pytest.fixture
def publish(tmp_path):
    step, script = workflow_step("Publish the APK on the release of this tag")
    certificate = re.search(r"CERTIFICATE: (\w+)", step)
    (tmp_path / "android/app").mkdir(parents=True)
    (tmp_path / "android/app/build.gradle.kts").write_text('versionName = "1.2.3"\n')
    (tmp_path / "CHANGELOG.md").write_text("## [1.2.3]\n")
    apk = tmp_path / "built/outputs/apk/release/app-release.apk"
    apk.parent.mkdir(parents=True)
    apk.write_bytes(b"apk")
    tools = tmp_path / "sdk/build-tools"
    for version, body in (("9.0.0", "exit 9"), ("37.0.0", 'printf "%s" "$SIGNATURE"; exit "$VERIFIED"')):
        (tools / version).mkdir(parents=True)
        (tools / version / "apksigner").write_text(f"#!/bin/sh\n{body}\n")
        (tools / version / "apksigner").chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/gh").write_text('#!/bin/sh\necho "$*" >> gh.log\n')
    (tmp_path / "bin/gh").chmod(0o755)

    def run(signature, verified=0, tag="v1.2.3"):
        env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "TAG": tag, "SIGNATURE": signature,
               "ANDROID_HOME": str(tmp_path / "sdk"), "VERIFIED": str(verified),
               "CERTIFICATE": certificate.group(1) if certificate else ""}
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=False,
                                capture_output=True, text=True, timeout=30)
        log = tmp_path / "gh.log"
        return result, log.read_text().splitlines() if log.exists() else []
    run.apk = apk
    return run


@pytest.mark.parametrize("printed", [BUILD_TOOLS_36, BUILD_TOOLS_37])
def test_officially_signed_apk_is_published(publish, printed):
    result, calls = publish(printed.format(OFFICIAL))
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[-1] == "release edit v1.2.3 --draft=false"


@pytest.mark.parametrize("signature, verified", [
    (BUILD_TOOLS_36.format(OTHER), 0), (BUILD_TOOLS_37.format(OTHER), 0),
    (BUILD_TOOLS_36.format(OFFICIAL) + BUILD_TOOLS_36.format(OTHER), 0),
    ("", 0), (BUILD_TOOLS_37.format(OFFICIAL), 1)],
    ids=["other key", "other key, build-tools 37", "a second signer", "no certificate", "broken signature"])
def test_apk_of_another_key_is_refused(publish, signature, verified):
    result, calls = publish(signature, verified)
    assert result.returncode != 0 and calls == []


def test_release_that_does_not_match_its_tag_is_refused(publish):
    signature = BUILD_TOOLS_37.format(OFFICIAL)
    result, calls = publish(signature, tag="v1.2.4")
    assert result.returncode != 0 and calls == []
    publish.apk.rename(publish.apk.with_name("app-release-unsigned.apk"))      # built without the signing secrets
    result, calls = publish(signature)
    assert result.returncode != 0 and calls == [] and "no signed release APK" in result.stdout


@pytest.fixture
def mirror(tmp_path):
    """run(token, on_main) -> (result, git commands) of the step that updates the BigLinux repository."""
    _step, script = workflow_step("Fast-forward biglinux/main", "mirror-biglinux.yml")
    (tmp_path / "git").write_text('#!/bin/sh\necho "$*" >> git.log\n'
                                  '[ "$1" != merge-base ] || [ "$*" = "merge-base --is-ancestor HEAD $MAIN" ]\n')
    (tmp_path / "git").chmod(0o755)

    def run(token, on_main=True):
        env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "TOKEN": token, "GITHUB_REF_NAME": "v1.2.3",
               "MAIN": "origin/main" if on_main else "nothing"}
        result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, check=False,
                                capture_output=True, text=True, timeout=30)
        log = tmp_path / "git.log"
        return result, log.read_text().splitlines() if log.exists() else []
    return run


def test_mirror_only_moves_forward_along_main(mirror):
    result, commands = mirror("secret", on_main=False)
    assert result.returncode != 0 and not any(line.startswith("push") for line in commands)
    result, commands = mirror("secret")
    assert result.returncode == 0, result.stdout + result.stderr
    assert [line for line in commands if line.startswith("push")] == [
        "push https://x-access-token:secret@github.com/biglinux/big-screen-monitor-display.git HEAD:refs/heads/main"]


def test_mirror_without_a_token_does_nothing(mirror):
    result, commands = mirror("")
    assert result.returncode == 0 and commands == [] and "BIGLINUX_SYNC_TOKEN" in result.stdout


def test_certificate_is_the_documented_one():
    step, _script = workflow_step("Publish the APK on the release of this tag")
    with open(os.path.join(ROOT, "docs", "android", "12-instalacao-e-apk.md"), encoding="utf-8") as fh:
        documented = re.search(r"SHA-256 `([0-9A-F:]+)`", fh.read()).group(1)
    assert f"CERTIFICATE: {documented.replace(':', '').lower()}\n" in step
