#!/usr/bin/env python3
"""Tests for the structural allowlist in saku.tools.git (#162).

Each test runs the tool against a temporary repository. The tool resolves the
project root as ``base.parent``, so the memory directory is a child of the
repository and is what the real transport passes as ``base``.
"""

import contextlib
import io
import subprocess
import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
if str(CODE_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT.parent))

from saku.tools import git as git_tool


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return res.stdout


class Repo:
    def __init__(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.memory = self.root / "memory"

        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        # The tool denies "-c" on the command line, so identity is configured
        # in the repository itself (equally valid for author and committer).
        _git(self.root, "config", "user.email", "saku@test.local")
        _git(self.root, "config", "user.name", "Saku Test")

        (self.root / "README.md").write_text("init\n", encoding="utf-8")
        _git(self.root, "add", "README.md")
        _git(self.root, "commit", "-q", "-m", "init")
        # Enough history for revision arguments such as "HEAD~3".
        for number in range(3):
            _git(self.root, "commit", "-q", "--allow-empty", "-m", f"empty {number}")
        self.memory.mkdir()

    def run(self, body: str) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            return git_tool.run(base=self.memory, body=body)

    def close(self) -> None:
        self._tmp.cleanup()


def _with_repo(fn):
    repo = Repo()
    try:
        fn(repo)
    finally:
        repo.close()


def _assert_allowed(result: str) -> None:
    assert not result.startswith("[DENY]"), result
    assert not result.startswith("[ERROR]"), result


def _assert_denied(result: str, needle: str | None = None) -> None:
    assert result.startswith("[DENY]"), result
    if needle is not None:
        assert needle in result, result


def test_allowed_commands():
    def check(repo: Repo) -> None:
        _assert_allowed(repo.run("status"))
        _assert_allowed(repo.run("status -s"))
        _assert_allowed(repo.run("status -sb"))
        _assert_allowed(repo.run("log --oneline"))
        _assert_allowed(repo.run("log HEAD~3"))
        _assert_allowed(repo.run("diff --stat"))
        _assert_allowed(repo.run("diff HEAD"))
        _assert_allowed(repo.run("branch -a"))
        _assert_allowed(repo.run("branch --list"))
        _assert_allowed(repo.run("branch --contains HEAD"))

    _with_repo(check)


def test_allowed_add_and_commit():
    def check(repo: Repo) -> None:
        (repo.root / "sample.txt").write_text("sample\n", encoding="utf-8")
        _assert_allowed(repo.run("add sample.txt"))
        status = _git(repo.root, "status", "--porcelain")
        assert "A  sample.txt" in status, status

        (repo.root / "dashed.txt").write_text("dashed\n", encoding="utf-8")
        _assert_allowed(repo.run("add -- dashed.txt"))
        status = _git(repo.root, "status", "--porcelain")
        assert "A  dashed.txt" in status, status

        _assert_allowed(repo.run('commit -m "remote tag" --allow-empty'))
        subject = _git(repo.root, "log", "-1", "--format=%s").strip()
        assert subject == "remote tag", subject

    _with_repo(check)


def test_quoted_message_is_passed_intact():
    def check(repo: Repo) -> None:
        result = repo.run('commit -m "message with spaces" --allow-empty')
        _assert_allowed(result)
        subject = _git(repo.root, "log", "-1", "--format=%s").strip()
        assert subject == "message with spaces", subject

    _with_repo(check)


def test_denied_commands():
    cases = [
        ("branch -D x", "-D"),
        ("branch -m x", "-m"),
        ("diff --output=/tmp/x", "--output"),
        ("diff --output /tmp/x", "--output"),
        ("diff --no-index a b", "--no-index"),
        ("add /abs/path", "absolute path"),
        ("add C:foo", "absolute path"),
        ("add ../outside", "path traversal"),
        ("add -p", "-p"),
        ("commit", "editor"),
        ("commit --amend", "editor"),
        ("commit -m x --no-verify", "--no-verify"),
        ("commit -m x -n", "-n"),
        ("-c core.pager=cat status", "-c"),
        ("-C /tmp status", "-C"),
        ("--git-dir=/tmp status", "--git-dir"),
        ("--work-tree=/tmp status", "--work-tree"),
        ("status --weird", "--weird"),
        ("log --output=x", "--output"),
        ("branch --list --set-upstream-to=origin/main", "--set-upstream-to"),
    ]

    def check(repo: Repo) -> None:
        for body, needle in cases:
            _assert_denied(repo.run(body), needle)

    _with_repo(check)


def test_denied_options_with_arguments():
    def check(repo: Repo) -> None:
        _assert_denied(repo.run("diff --no-index a b"), "--no-index")
        _assert_denied(repo.run("status --ignored"), "--ignored")

    _with_repo(check)


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} git tool tests PASSED!")


if __name__ == "__main__":
    run_tests()
