"""tools/check_delivery.py: is the BigLinux package repository behind the releases?"""

import datetime
import importlib.util
import io
import json
import os
import tarfile

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
spec = importlib.util.spec_from_file_location("check_delivery", os.path.join(ROOT, "tools", "check_delivery.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

UTC = datetime.timezone.utc


def day(text):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=UTC)


def db(*packages):
    """A pacman .db (gzip tar) with one <name>-<ver>-<rel>/desc per package."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, version, built in packages:
            desc = f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n%BUILDDATE%\n{int(built.timestamp())}\n".encode()
            info = tarfile.TarInfo(f"{name}-{version}/desc")
            info.size = len(desc)
            tar.addfile(info, io.BytesIO(desc))
    return buffer.getvalue()


def test_reads_the_package_and_ignores_similar_names():
    data = db(("big-screen-monitor-display-git", "5.6.1.r3-1", day("2026-11-20")),
              ("big-screen-monitor-display", "26.03.28-1921", day("2026-03-28")))
    package = check.read_package(data)
    assert package == {"version": "26.03.28-1921", "builddate": day("2026-03-28")}
    assert check.read_package(db(("other", "1-1", day("2026-01-01")))) is None


RELEASES = [("v5.6.0", day("2026-11-26")), ("v5.5.2", day("2026-11-26")), ("v5.5.1", day("2026-11-22"))]


# biglinux/main: which releases each of its commits holds.
HELD = {"march": (), "older": ("v5.5.1",), "latest": ("v5.5.1", "v5.5.2", "v5.6.0")}


def assess(packages, now, **sources):
    return check.assess(RELEASES, {f"biglinux-{repo}": package for repo, package in packages.items()}, day(now),
                        {f"biglinux-{repo}": commit for repo, commit in sources.items()},
                        holds=lambda commit, tag: tag in HELD[commit])


def test_behind_counts_from_the_first_missed_release():
    old = {"version": "26.03.28-1921", "builddate": day("2026-03-28")}
    report = assess({"testing": old, "stable": old}, "2026-12-30", testing="march", stable="march")
    assert report["repos"]["biglinux-testing"]["state"] == "behind"
    assert "since v5.5.1" in report["repos"]["biglinux-stable"]["detail"] and not report["ok"]


def test_grace_periods_and_up_to_date():
    fresh = {"version": "26.11.27-0900", "builddate": day("2026-11-27")}
    old = {"version": "26.03.28-1921", "builddate": day("2026-03-28")}
    report = assess({"testing": fresh, "stable": old}, "2026-11-28", testing="latest", stable="march")
    assert report["repos"]["biglinux-testing"]["state"] == "ok"
    assert report["repos"]["biglinux-stable"]["state"] == "waiting"      # requested by hand
    assert report["ok"]


def test_only_the_stable_package_is_required():
    fresh = {"version": "26.11.27-0900", "builddate": day("2026-11-27")}
    report = assess({"testing": None, "stable": fresh}, "2026-11-28", stable="latest")
    assert report["repos"]["biglinux-testing"]["state"] == "missing" and report["ok"]
    report = assess({"testing": fresh, "stable": None}, "2026-11-28", testing="latest")
    assert report["repos"]["biglinux-stable"]["state"] == "missing" and not report["ok"]


def test_new_build_of_an_old_source_is_not_a_delivery():
    """The package is built from another repository, which may not have had the release yet."""
    fresh = {"version": "26.12.01-0900", "builddate": day("2026-12-01")}
    report = assess({"testing": fresh, "stable": fresh}, "2026-12-02", testing="older", stable="older")
    assert report["repos"]["biglinux-testing"]["state"] == "behind" and not report["ok"]
    assert "missing 2 release(s) since v5.5.2" in report["repos"]["biglinux-testing"]["detail"]
    assert report["repos"]["biglinux-stable"]["state"] == "waiting"


def test_unknown_source_is_never_ok():
    fresh = {"version": "26.12.10-0900", "builddate": day("2026-12-10")}
    old = {"version": "26.03.28-1921", "builddate": day("2026-03-28")}
    report = assess({"testing": fresh, "stable": old}, "2026-12-20", testing=None, stable=None)
    assert report["repos"]["biglinux-testing"]["state"] == "unknown" and not report["ok"]
    assert report["repos"]["biglinux-stable"]["state"] == "behind"
    alone = assess({"testing": fresh, "stable": fresh}, "2026-12-20", testing=None, stable="latest")
    assert alone["repos"]["biglinux-stable"]["state"] == "ok" and not alone["ok"]


@pytest.mark.parametrize("built, state", [("2026-12-02", "behind"), ("2026-12-04", "ok")])
def test_source_is_the_one_of_the_build(monkeypatch, capsys, built, state):
    """Released on day 1, built from the old source on day 2, source updated on day 3: only a build after that
    carries the release."""
    package = db(("big-screen-monitor-display", "26.12.02-0900", day(built)))
    compared = {"old": "behind", "new": "ahead"}

    def fetch(url, token=None):
        if url.endswith(".db"):
            return package
        if "/releases?" in url:
            return json.dumps([{"tag_name": "v6", "published_at": "2026-12-01T00:00:00Z"}]).encode()
        if "/activity?" in url:
            return json.dumps([{"timestamp": "2026-12-03T00:00:00Z", "before": "old", "after": "new"},
                               {"timestamp": "2026-11-01T00:00:00Z", "before": "older", "after": "old"}]).encode()
        # the commit asked for; the branch itself is where the last push left it
        commit = url.partition("biglinux:")[2].partition("?")[0].replace("main", "new")
        return json.dumps({"status": compared[commit]}).encode()
    monkeypatch.setattr(check, "fetch", fetch)
    status = check.main(["--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["repos"]["biglinux-testing"]["state"] == state
    assert status == (0 if state == "ok" else 1)


def test_build_older_than_the_known_pushes():
    pushes = [{"timestamp": "2026-12-03T00:00:00Z", "after": "new"},
              {"timestamp": "2026-11-01T00:00:00Z", "after": "old"}]
    assert check.source_at(pushes, day("2026-10-01")) is None
    assert check.source_at(pushes, day("2026-12-02")) == "old"


def test_drafts_and_prereleases_are_not_awaited():
    entries = [("v1", "2026-11-01", {}), ("v4", "2026-11-04", {"draft": True}),
               ("v3", "2026-11-03", {"prerelease": True}), ("v2", "2026-11-02", {}), ("v5", None, {})]
    listing = [{"tag_name": tag, "published_at": date and f"{date}T00:00:00Z", **flags} for tag, date, flags in entries]
    assert check.published(listing) == [("v2", day("2026-11-02")), ("v1", day("2026-11-01"))]
