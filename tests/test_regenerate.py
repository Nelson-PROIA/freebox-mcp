"""The nightly release job, run for real against a throwaway repository.

It works unattended on another machine, where a release that silently goes nowhere would be
noticed months later.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

FAKE_UV = """#!/bin/sh
LOSSY_SPEC='{"lost": true}'
echo "resolved elsewhere" >> uv.lock
case "$*" in
  *tools.build*) [ -z "$NEW_SPEC" ] || echo "$NEW_SPEC" > spec/freebox-openapi.json ;;
  *tools.compare*) [ "$(cat)" = "{}" ] && [ "$NEW_SPEC" != "$LOSSY_SPEC" ] ;;
  *tools.bump*) echo bumped >> pyproject.toml; echo 9.9.9 ;;
esac
"""


@pytest.fixture
def clone(tmp_path, repo) -> Path:
    """A clone of a small project whose ``uv`` only pretends, with its origin next to it."""
    fake_uv = tmp_path / ".local" / "bin" / "uv"
    fake_uv.parent.mkdir(parents=True)
    fake_uv.write_text(FAKE_UV)
    fake_uv.chmod(0o755)
    git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", "origin.git")
    git(tmp_path, "clone", "--quiet", "origin.git", "clone")
    folder = tmp_path / "clone"
    git(folder, "checkout", "--quiet", "-B", "main")
    script = (repo / "scripts" / "regenerate.sh").read_text()
    for name, content in {
        "scripts/regenerate.sh": script,
        "spec/freebox-openapi.json": "{}\n",
        "src/freebox_mcp/__init__.py": "version\n",
        "tools/cache/ir.json": "{}\n",
        "pyproject.toml": "version\n",
        "uv.lock": "locked\n",
    }.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(content)
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", "start")
    git(folder, "push", "--quiet", "--set-upstream", "origin", "main")
    return folder


def environment(folder: Path, **extra: str) -> dict[str, str]:
    identity = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com"}
    identity |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    isolated = {"HOME": str(folder), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return {"PATH": os.environ["PATH"]} | identity | isolated | extra


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=folder,
        env=environment(folder),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def regenerate(folder: Path, new_spec: str = "") -> str:
    return subprocess.run(
        ["bash", "scripts/regenerate.sh"],
        cwd=folder,
        env=environment(folder.parent, NEW_SPEC=new_spec),
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def test_a_changed_spec_is_pushed_with_the_tag_that_publishes_it(clone):
    assert "released v9.9.9" in regenerate(clone, new_spec='{"changed": true}')

    released = git(clone, "rev-parse", "HEAD")
    remote = git(clone, "ls-remote", "origin")
    assert f"{released}\trefs/heads/main" in remote
    assert f"{released}\trefs/tags/v9.9.9" in remote
    assert git(clone, "status", "--porcelain") == ""


def test_a_spec_that_lost_something_is_not_released(clone):
    with pytest.raises(subprocess.CalledProcessError):
        regenerate(clone, new_spec='{"lost": true}')

    assert "refs/tags" not in git(clone, "ls-remote", "origin")
    assert "released v9.9.9" in regenerate(clone, new_spec='{"changed": true}')


def test_an_unchanged_spec_releases_nothing_and_leaves_no_trace(clone):
    assert "no API change" in regenerate(clone)

    assert "refs/tags" not in git(clone, "ls-remote", "origin")
    assert git(clone, "status", "--porcelain") == ""


def somebody_else_pushes(clone: Path) -> str:
    """Move main on from another clone, and return its new commit."""
    other = clone.parent / "other"
    git(clone.parent, "clone", "--quiet", "origin.git", "other")
    (other / "tools" / "cache" / "new.html").write_text("a new page\n")
    (other / "uv.lock").write_text("locked again\n")
    (other / "pyproject.toml").write_text("another version\n")
    git(other, "add", "--all")
    git(other, "commit", "--quiet", "--message", "somebody else's work")
    git(other, "push", "--quiet")
    return git(other, "rev-parse", "HEAD")


def test_files_that_a_stopped_run_left_behind_do_not_block_the_next_one(clone):
    pushed = somebody_else_pushes(clone)
    (clone / "tools" / "cache" / "new.html").write_text("the same page, never committed\n")
    (clone / "uv.lock").write_text("rewritten by uv\n")
    (clone / "pyproject.toml").write_text("bumped, never released\n")

    assert "no API change" in regenerate(clone)
    assert git(clone, "rev-parse", "HEAD") == pushed


def test_a_release_that_could_not_be_pushed_goes_out_the_next_night(clone):
    refusal = clone.parent / "origin.git" / "hooks" / "pre-receive"
    refusal.write_text("#!/bin/sh\nexit 1\n")
    refusal.chmod(0o755)
    with pytest.raises(subprocess.CalledProcessError):
        regenerate(clone, new_spec='{"changed": true}')
    refusal.unlink()
    pushed = somebody_else_pushes(clone)

    assert "released v9.9.9" in regenerate(clone, new_spec='{"changed": true}')
    released = git(clone, "rev-parse", "HEAD")
    assert git(clone, "rev-parse", "HEAD~1") == pushed
    assert f"{released}\trefs/tags/v9.9.9" in git(clone, "ls-remote", "origin")


def test_work_that_only_exists_in_this_checkout_is_never_thrown_away(clone):
    script = clone / "scripts" / "regenerate.sh"
    script.write_text(script.read_text() + "# an idea\n")
    with pytest.raises(subprocess.CalledProcessError):
        regenerate(clone)
    assert script.read_text().endswith("# an idea\n")

    git(clone, "commit", "--quiet", "--all", "--message", "an idea")
    with pytest.raises(subprocess.CalledProcessError):
        regenerate(clone)
    assert git(clone, "log", "-1", "--format=%s") == "an idea"
