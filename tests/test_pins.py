"""Upstream sources are built only from full 40-character commit SHAs.

A short id can match another object (a commit pushed to a pull request) or be
shadowed by a tag with the same name, so the build scripts refuse it and check
the resolved commit before building anything.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILDS = [ROOT / "benchmarks/open-saas/build.sh", ROOT / "benchmarks/speedpy/build.sh"]
FULL = re.compile(r"^[0-9a-f]{40}$")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.example",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.example",
           "PATH": "/usr/bin:/bin"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=GIT_ENV).stdout.strip()


def make_repo(path: Path) -> tuple[str, str]:
    """A repo with two commits; returns (first, second) full SHAs."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    (path / "a").write_text("1")
    git(path, "add", "a")
    git(path, "commit", "-qm", "one")
    first = git(path, "rev-parse", "HEAD")
    (path / "a").write_text("2")
    git(path, "commit", "-qam", "two")
    return first, git(path, "rev-parse", "HEAD")


def run_build(script: Path, commit: str, work: Path):
    env = dict(GIT_ENV, PAR_BUILD_VERIFY_ONLY="1", HOME=str(work))
    return subprocess.run(["bash", str(script), commit, str(work)], capture_output=True,
                          text=True, env=env)


def upstream_dir(script: Path, work: Path) -> Path:
    return work / ("open-saas" if "open-saas" in str(script) else "speedpy")


@pytest.mark.parametrize("script", BUILDS, ids=["open-saas", "speedpy"])
def test_short_id_is_refused(script, tmp_path):
    r = run_build(script, "754e3fb", tmp_path)
    assert r.returncode == 2
    assert "full 40-character" in r.stderr
    assert not upstream_dir(script, tmp_path).exists()  # refused before any clone


@pytest.mark.parametrize("script", BUILDS, ids=["open-saas", "speedpy"])
def test_full_sha_resolves_to_itself_even_with_a_shadowing_tag(script, tmp_path):
    first, second = make_repo(upstream_dir(script, tmp_path))
    # A tag named like the pinned commit's short id and its full SHA, on the other commit.
    git(upstream_dir(script, tmp_path), "tag", first[:7], second)
    r = run_build(script, first, tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == first


@pytest.mark.parametrize("script", BUILDS, ids=["open-saas", "speedpy"])
def test_missing_commit_stops_the_build(script, tmp_path):
    make_repo(upstream_dir(script, tmp_path))  # no origin remote, so the fetch fails
    r = run_build(script, "0" * 40, tmp_path)
    assert r.returncode != 0
    assert "built" not in r.stdout


def test_open_saas_build_fetches_no_pull_request_heads():
    assert "refs/pull" not in (ROOT / "benchmarks/open-saas/build.sh").read_text()


def test_gate_pins_are_full_and_match_their_names():
    sys.path.insert(0, str(ROOT / "benchmarks/open-saas"))
    import gate  # noqa: PLC0415
    for short, full in gate.PINS.items():
        assert FULL.match(full) and full.startswith(short)
    for issue in gate.ISSUES:
        assert issue["before"] in gate.PINS and issue["after"] in gate.PINS


def test_callers_pass_full_shas():
    demo = (ROOT / "scripts/demo.sh").read_text()
    calls = re.findall(r"build\.sh\s+(\S+)", demo)
    assert calls and all(FULL.match(c) for c in calls)
    assert "gate.py pins" in (ROOT / ".github/workflows/full.yml").read_text()
    default = re.search(r'FULL="\$\{1:-([0-9a-f]+)\}"', BUILDS[1].read_text()).group(1)
    assert FULL.match(default)
