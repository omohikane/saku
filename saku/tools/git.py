"""Run limited git commands in the project root.

The command body is parsed with :mod:`shlex` and checked against a structural
allowlist: one subcommand, a fixed set of flags per subcommand, and paths that
must stay relative to the project root. This is intentionally not a substring
blocklist -- quoted commit messages may contain words like "remote" or "tag",
while destructive flags such as ``branch -D`` must be refused.
"""

import os
import re
import shlex
import subprocess
from pathlib import Path

ALLOWED_COMMANDS = {
    "status",
    "diff",
    "add",
    "commit",
    "log",
    "branch",
}

# Global options that must appear before the subcommand, and can redirect git
# at another repository, another work tree, another config, or another pager.
GLOBAL_OPTIONS = {
    "-c",
    "-C",
    "--git-dir",
    "--work-tree",
    "--exec-path",
    "--config-env",
}

STATUS_FLAGS = {
    "-s",
    "--short",
    "--porcelain",
    "--porcelain=v1",
    "-b",
    "--branch",
    "--long",
    "-uno",
    "--untracked-files=no",
    "--ignored=no",
}

DIFF_FLAGS = {
    "--stat",
    "--numstat",
    "--name-only",
    "--name-status",
    "--cached",
    "--staged",
    "--check",
    "--no-color",
    "--color=never",
}
DIFF_DENIED = {"--output", "-o", "--ext-diff", "--no-index"}

ADD_FLAGS = {
    "-A",
    "--all",
    "-u",
    "--update",
    "-n",
    "--dry-run",
}

COMMIT_FLAGS = {
    "-a",
    "--all",
    "--allow-empty",
    "--amend",
    "--no-edit",
}
COMMIT_MESSAGE_FLAGS = {"-m", "--message"}

LOG_FLAGS = {
    "--oneline",
    "--stat",
    "--graph",
    "--decorate",
    "--all",
    "-p",
    "--patch",
}

BRANCH_FLAGS = {
    "-a",
    "--all",
    "-r",
    "--remotes",
    "-v",
    "-vv",
    "--list",
    "--show-current",
}
BRANCH_VALUE_OPTIONS = {
    "--contains",
    "--merged",
    "--no-merged",
    "--points-at",
}
BRANCH_DENIED = {
    "-d",
    "-D",
    "-m",
    "-M",
    "-c",
    "-C",
    "-f",
    "--set-upstream-to",
    "--unset-upstream",
    "--edit-description",
    "--track",
}

_TIMEOUT = 15

_DRIVE_PATH = re.compile(r"^[A-Za-z]:")


def _deny(message: str) -> str:
    return f"[DENY] {message}"


def _validate_paths(paths: list[str]) -> str | None:
    """Refuse paths that could escape the project root."""
    for path in paths:
        if not path:
            return _deny("empty path is not allowed")
        if path.startswith(("/", "\\")) or Path(path).is_absolute() or _DRIVE_PATH.match(path):
            return _deny(f"absolute path not allowed: {path}")
        if ".." in re.split(r"[\\/]+", path):
            return _deny(f"path traversal not allowed: {path}")
    return None


def _validate_status(args: list[str]) -> str | None:
    for token in args:
        if token in STATUS_FLAGS or re.fullmatch(r"-[sb]+", token):
            continue
        return _deny(f"git status option not allowed: {token}")
    return None


def _validate_diff(args: list[str]) -> str | None:
    paths: list[str] = []
    after_separator = False
    for token in args:
        if after_separator:
            paths.append(token)
            continue
        if token == "--":
            after_separator = True
            continue
        if token in DIFF_DENIED or token.startswith("--output="):
            return _deny(f"git diff option not allowed: {token}")
        if token in DIFF_FLAGS or re.fullmatch(r"-U\d+", token):
            continue
        if token.startswith("-"):
            return _deny(f"git diff option not allowed: {token}")
        # A plain token before "--" is a revision (HEAD, main..dev, ...).
    return _validate_paths(paths)


def _validate_add(args: list[str]) -> str | None:
    paths: list[str] = []
    after_separator = False
    for token in args:
        if after_separator:
            paths.append(token)
            continue
        if token == "--":
            after_separator = True
            continue
        if token in ADD_FLAGS:
            continue
        if token.startswith("-"):
            return _deny(f"git add option not allowed: {token}")
        paths.append(token)
    return _validate_paths(paths)


def _validate_commit(args: list[str]) -> str | None:
    index = 0
    message_seen = False
    while index < len(args):
        token = args[index]
        if token in COMMIT_MESSAGE_FLAGS:
            if index + 1 >= len(args):
                return _deny(f"git commit {token} requires a message")
            message_seen = True
            index += 2  # the message is free-form and is not interpreted
            continue
        if token in COMMIT_FLAGS:
            index += 1
            continue
        return _deny(f"git commit option not allowed: {token}")
    if not message_seen:
        return _deny("git commit without -m/--message would open an editor")
    return None


def _validate_log(args: list[str]) -> str | None:
    paths: list[str] = []
    after_separator = False
    index = 0
    while index < len(args):
        token = args[index]
        if after_separator:
            paths.append(token)
            index += 1
            continue
        if token == "--":
            after_separator = True
            index += 1
            continue
        if token in LOG_FLAGS:
            index += 1
            continue
        if token == "-n":
            if index + 1 >= len(args) or not args[index + 1].isdigit():
                return _deny("git log -n requires an integer")
            index += 2
            continue
        if re.fullmatch(r"--max-count=\d+", token):
            index += 1
            continue
        if token.startswith("-"):
            return _deny(f"git log option not allowed: {token}")
        index += 1  # a plain token before "--" is a revision
    return _validate_paths(paths)


def _validate_branch(args: list[str]) -> str | None:
    listing = False
    patterns: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in BRANCH_DENIED:
            return _deny(f"git branch option not allowed: {token}")
        if token in BRANCH_VALUE_OPTIONS:
            listing = True
            # The value (e.g. HEAD) is optional; leave a following flag alone.
            if index + 1 < len(args) and not args[index + 1].startswith("-"):
                index += 2
            else:
                index += 1
            continue
        if any(token.startswith(option + "=") for option in BRANCH_VALUE_OPTIONS):
            listing = True
            index += 1
            continue
        if token in BRANCH_FLAGS:
            if token == "--list":
                listing = True
            index += 1
            continue
        if token.startswith("-"):
            return _deny(f"git branch option not allowed: {token}")
        patterns.append(token)
        index += 1
    if patterns and not listing:
        return _deny(
            f"git branch is read-only; a pattern requires --list or a value option: {patterns[0]}"
        )
    return None


_VALIDATORS = {
    "status": _validate_status,
    "diff": _validate_diff,
    "add": _validate_add,
    "commit": _validate_commit,
    "log": _validate_log,
    "branch": _validate_branch,
}


def _validate_command(cmd_parts: list[str]) -> str | None:
    """Return a denial message, or ``None`` when the command is allowed."""
    if not cmd_parts:
        return _deny("git command is required")
    subcommand = cmd_parts[0]
    if subcommand.startswith("-"):
        option_name = subcommand.split("=", 1)[0]
        if option_name in GLOBAL_OPTIONS:
            return _deny(f"git global option not allowed: {subcommand}")
        return _deny(f"git option not allowed before the subcommand: {subcommand}")
    validator = _VALIDATORS.get(subcommand)
    if validator is None:
        return _deny(f"git subcommand not allowed: {subcommand}")
    return validator(cmd_parts[1:])


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    git_args = body.strip()
    if not git_args:
        return "[ERROR] git command is required (put in body, e.g. status)"

    try:
        cmd_parts = shlex.split(git_args)
    except ValueError:
        return f"[DENY] git command not allowed (unbalanced quoting): {git_args}"

    denial = _validate_command(cmd_parts)
    if denial:
        return denial

    project_root = base.parent.resolve()
    git_root = project_root / ".git"

    if not git_root.exists():
        return "[ERROR] not a git repository"

    full_cmd = ["git"] + cmd_parts
    print(f"[*] git {' '.join(cmd_parts)}")

    try:
        proc = subprocess.run(
            full_cmd,
            cwd=str(project_root),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_EDITOR": "true", "GIT_TERMINAL_PROMPT": "0"},
            timeout=_TIMEOUT,
        )
        output = []
        if proc.stdout:
            output.append(proc.stdout.strip())
        if proc.stderr:
            output.append(f"[STDERR]\n{proc.stderr.strip()}")
        result = "\n".join(output).strip()
        if proc.returncode != 0:
            result = f"[exit: {proc.returncode}]\n{result}"
        return result or f"(git {git_args} completed with no output)"

    except subprocess.TimeoutExpired:
        return "[ERROR] git command timed out"
    except FileNotFoundError:
        return "[ERROR] git executable not found"
    except Exception as e:
        return f"[ERROR] git failed: {e}"
