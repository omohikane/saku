"""bubblewrap (bwrap) sandbox for EXECUTE_CODE (#164).

``EXECUTE_CODE`` used to run model-provided Python as the daemon's own uid with
the daemon's filesystem view. The environment scrub in #159 only hid the
allow-listed variables; a same-uid child could still read ``/proc/<ppid>/environ``,
the Owner's ``~/.ssh``, ``config.toml`` or the editable ``saku`` checkout.

This module builds a bubblewrap command line that gives the child its own PID,
network, IPC, UTS, cgroup and user namespaces, a read-only system view, and a
read-write bind of ``study/`` only. The repository and the memory root are not
bound, so ``import saku`` fails inside the sandbox.

It is a containment boundary, not a complete one: the host kernel is shared,
hard links cannot be detected, and the explicitly bound system files (``/usr``,
the narrow ``/etc`` allow-list, the interpreter prefixes) remain readable.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_BWRAP: str | None = None
_AVAILABLE: bool | None = None

_PROBE_TIMEOUT = 10.0
_PROBE_CODE = "import encodings"

# System paths a normal Python process needs. ``/usr`` must exist; the others
# are symlinks on many distributions (``/bin -> usr/bin``), so bind-try makes
# the composition work without assuming one layout.
_SYSTEM_BINDS = ("/lib", "/lib64", "/bin", "/sbin")

# Do not bind all of /etc: it can hold host secrets the sandbox has no business
# reading. These are the files a normal dynamic Python process actually needs.
# Missing entries are simply absent inside (the caller skips them; bind-try also
# tolerates a path disappearing between the check and the mount).
_ETC_BINDS = (
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/nsswitch.conf",
    "/etc/passwd",
    "/etc/group",
    "/etc/hosts",
    "/etc/resolv.conf",
    "/etc/ssl",
    "/etc/ca-certificates",
    "/etc/localtime",
)

# bwrap writes setup errors to stderr with this prefix. Distinguishing them
# from ordinary child stderr lets the caller fail closed with a clear message
# instead of pretending the child ran.
_BWRAP_ERROR = re.compile(r"^bwrap: ", re.MULTILINE)


class SandboxUnavailable(RuntimeError):
    """Raised when a sandbox was requested but bwrap cannot be used."""


def bwrap_path() -> str | None:
    """Return the bwrap executable path, or None when it is not installed."""
    global _BWRAP
    if _BWRAP is None:
        _BWRAP = shutil.which("bwrap")
    return _BWRAP


def _probe() -> bool:
    """Run the real wrapper once to prove namespaces, binds and interpreter.

    The probe deliberately goes through :func:`wrap_command` with the actual
    interpreter and a real study directory. A ``/bin/true`` probe passed even
    when ``--new-session`` conflicted with the parent's ``setsid`` or when the
    venv interpreter could not start inside the bind set.
    """
    if bwrap_path() is None:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="saku-bwrap-probe-") as tmp:
            argv = wrap_command([sys.executable, "-c", _PROBE_CODE], Path(tmp))
            result = subprocess.run(
                argv,
                cwd=tmp,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={},
                timeout=_PROBE_TIMEOUT,
                start_new_session=True,
            )
    except (OSError, subprocess.SubprocessError, SandboxUnavailable):
        return False
    return result.returncode == 0


def is_available(force: bool | None = None) -> bool:
    """Whether bwrap works on this host (one probe, then cached).

    ``force=True`` re-runs the probe and updates the cache. ``force=False``
    answers "unavailable" for this call only and leaves the cache untouched, so
    a test override does not permanently poison later callers.
    """
    global _AVAILABLE
    if force is False:
        return False
    if force is True or _AVAILABLE is None:
        _AVAILABLE = _probe()
    return bool(_AVAILABLE)


def _base_args() -> list[str]:
    """Namespace, /proc, /dev, /tmp and read-only system mounts.

    The same composition is used for the probe and for real runs. The root
    filesystem is deliberately empty: only what is listed here (plus the
    interpreter paths and the study directory) exists inside.
    """
    args = [
        "--unshare-all",  # user, pid, net, ipc, uts, cgroup
        "--die-with-parent",
        "--new-session",
        "--cap-drop", "ALL",
        "--clearenv",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", "/usr", "/usr",
    ]
    for path in _SYSTEM_BINDS:
        args += ["--ro-bind-try", path, path]
    for path in _ETC_BINDS:
        if os.path.exists(path):
            args += ["--ro-bind-try", path, path]
    return args


def _covered_by_system_bind(path: Path) -> bool:
    text = str(path)
    if text == "/":
        # Never bind the host root into the sandbox to satisfy a system-python
        # prefix; the system paths below are already bound.
        return True
    roots = ("/usr", *_SYSTEM_BINDS)
    return any(text == root or text.startswith(root + "/") for root in roots)


def _add_ro_bind(args: list[str], covered: list[str], path: Path) -> None:
    """Add one read-only bind unless an existing bind already covers it."""
    text = os.path.abspath(str(path))
    candidate = Path(text)
    if _covered_by_system_bind(candidate):
        return
    if any(text == root or text.startswith(root + "/") for root in covered):
        return
    args += ["--ro-bind-try", text, text]
    covered.append(text)


def wrap_command(argv: list[str], study_dir: Path) -> list[str]:
    """Wrap ``argv`` so it runs inside the bwrap sandbox.

    Only ``study_dir`` is writable. The interpreter's ``sys.prefix``,
    ``sys.base_prefix`` and real executable are bound read-only so venv, pyenv
    and uv installs all keep working; the repository root is not bound, so the
    editable install's ``.pth`` points at a path that does not exist inside.
    """
    path = bwrap_path()
    if path is None:
        raise SandboxUnavailable("bwrap not found on PATH")

    # Keep the path the caller used (the temp script's absolute path), but
    # normalize any ``..``; resolving symlinks would make the bound path and
    # the script argument disagree inside the sandbox.
    study = Path(os.path.abspath(study_dir))
    lang = os.environ.get("LANG") or "C.UTF-8"

    args = [path, *_base_args()]
    interpreter_binds: list[str] = []
    _add_ro_bind(args, interpreter_binds, Path(sys.prefix))
    _add_ro_bind(args, interpreter_binds, Path(sys.base_prefix))
    _add_ro_bind(args, interpreter_binds, Path(sys.executable).resolve())
    args += [
        "--bind", str(study), str(study),
        "--chdir", str(study),
        "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "HOME", str(study),
        "--setenv", "LANG", lang,
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "PYTHONPATH", str(study),
        "--",
        *argv,
    ]
    return args


def is_sandbox_error(exit_code: int, stdout: str, stderr: str) -> bool:
    """Whether bwrap itself failed to set up the sandbox.

    This is a heuristic because bwrap propagates the child's exit status. A
    failed setup exits 1, writes a ``bwrap: ...`` diagnostic, and produces no
    child output. A child that exits 1 and itself writes such a line is
    therefore indistinguishable; the probe catches the common setup failures
    before the child runs, and this check makes a rare post-probe failure fail
    closed instead of being reported as ordinary child stderr.
    """
    return (
        exit_code == 1
        and not (stdout or "").strip()
        and bool(_BWRAP_ERROR.search(stderr or ""))
    )
