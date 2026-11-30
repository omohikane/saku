#!/usr/bin/env python3
"""Tests for #164: EXECUTE_CODE runs inside a bwrap sandbox.

The #159 environment scrub hid allow-listed variables, but a same-uid child
could still read ``/proc/<daemon-pid>/environ``, the Owner's files, and the
editable ``saku`` checkout. These tests run with bwrap when it is usable and
skip the isolation cases otherwise; the fallback case always runs.
"""

import contextlib
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Keep the plain-script run away from a live config.toml ([tools] sandbox).
# A path that does not exist makes load_config() return an empty config, whose
# default is "auto".
os.environ.setdefault(
    "SAKU_CONFIG",
    str(
        Path(tempfile.gettempdir())
        / f"saku-test-config-{os.getpid()}-{time.time_ns()}.toml"
    ),
)

from saku import sandbox
from saku.tools import execute_code


@contextlib.contextmanager
def _sandbox_mode(mode: str):
    previous = os.environ.get("SAKU_SANDBOX")
    os.environ["SAKU_SANDBOX"] = mode
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("SAKU_SANDBOX", None)
        else:
            os.environ["SAKU_SANDBOX"] = previous


def _set_env(values: dict[str, str]) -> dict[str, str | None]:
    previous = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    return previous


def _restore_env(previous: dict[str, str | None]) -> None:
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def _root(tmp: str) -> Path:
    root = Path(tmp) / "memory"
    root.mkdir()
    return root


class _Skip(Exception):
    """Raised by a test that cannot run because bwrap is unavailable."""


def _require_bwrap() -> None:
    if sandbox.is_available():
        return
    raise _Skip


def _tempdir() -> tempfile.TemporaryDirectory:
    """A temp tree outside /tmp, which the sandbox replaces with a tmpfs."""
    base = "/var/tmp" if Path("/var/tmp").is_dir() else None
    return tempfile.TemporaryDirectory(dir=base)


def test_environment_is_cleared():
    _require_bwrap()
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        sentinel = f"saku-164-env-{os.getpid()}-{time.time_ns()}"
        previous = _set_env({"SAKU_TEST_SENTINEL": sentinel})
        try:
            with _sandbox_mode("auto"):
                out = execute_code.run(
                    root,
                    body=(
                        "import os\n"
                        "print('SENTINEL=' + os.environ.get('SAKU_TEST_SENTINEL', '<unset>'))\n"
                        "print('PATH=' + os.environ.get('PATH', '<unset>'))\n"
                        "print('HOME=' + os.environ.get('HOME', '<unset>'))\n"
                    ),
                )
        finally:
            _restore_env(previous)

        assert sentinel not in out, out
        assert "SENTINEL=<unset>" in out, out
        assert "PATH=/usr/bin:/bin" in out, out
        assert f"HOME={root / 'study'}" in out, out


def test_parent_proc_environ_is_not_visible():
    _require_bwrap()
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        sentinel = f"saku-164-proc-{os.getpid()}-{time.time_ns()}"
        parent_pid = os.getpid()
        previous = _set_env({"SAKU_TEST_PROC_SENTINEL": sentinel})
        try:
            with _sandbox_mode("auto"):
                out = execute_code.run(
                    root,
                    body=(
                        "import pathlib\n"
                        f"try:\n"
                        f"    data = pathlib.Path('/proc/{parent_pid}/environ').read_bytes()\n"
                        f"    print('READ_OK=' + str(b'{sentinel}' in data))\n"
                        f"except Exception as e:\n"
                        f"    print('READ_FAILED=' + type(e).__name__)\n"
                    ),
                )
        finally:
            _restore_env(previous)

        assert sentinel not in out, out
        assert "READ_OK=True" not in out, out
        assert "READ_FAILED=" in out or "READ_OK=False" in out, out


def test_file_outside_study_is_not_readable():
    _require_bwrap()
    # Beside the memory root (its parent), and outside /tmp so the sandbox's
    # own tmpfs cannot be what makes the file invisible.
    with _tempdir() as tmp:
        root = _root(tmp)
        sentinel = f"saku-164-file-{os.getpid()}-{time.time_ns()}"
        outside = Path(tmp) / "outside.txt"
        outside.write_text(sentinel, encoding="utf-8")
        with _sandbox_mode("auto"):
            out = execute_code.run(
                root,
                body=(
                    "import pathlib\n"
                    f"try:\n"
                    f"    print(pathlib.Path({str(outside)!r}).read_text())\n"
                    f"except Exception as e:\n"
                    f"    print('READ_FAILED=' + type(e).__name__)\n"
                ),
            )

        assert sentinel not in out, out
        assert "READ_FAILED=" in out, out


def test_import_saku_fails():
    _require_bwrap()
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        with _sandbox_mode("auto"):
            out = execute_code.run(
                root,
                body=(
                    "try:\n"
                    "    import saku\n"
                    "except ModuleNotFoundError as e:\n"
                    "    print('MODULE_NOT_FOUND=' + str(e))\n"
                    "else:\n"
                    "    print('IMPORTED=' + saku.__file__)\n"
                ),
            )

        assert "IMPORTED=" not in out, out
        assert "MODULE_NOT_FOUND=" in out, out
        assert "No module named 'saku'" in out, out


def test_network_connect_fails_quickly():
    _require_bwrap()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.5)
    port = listener.getsockname()[1]
    accepted = False
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = _root(tmp)
            with _sandbox_mode("auto"):
                started = time.monotonic()
                out = execute_code.run(
                    root,
                    body=(
                        "import socket, time\n"
                        "started = time.monotonic()\n"
                        "try:\n"
                        f"    socket.create_connection(('127.0.0.1', {port}), timeout=2)\n"
                        "    print('CONNECTED')\n"
                        "except Exception as e:\n"
                        "    print('CONNECT_FAILED=' + type(e).__name__)\n"
                        "print('ELAPSED=' + str(round(time.monotonic() - started, 3)))\n"
                    ),
                )
                elapsed = time.monotonic() - started

        # A host-network child would reach the listener; no netns means it
        # cannot even see it.
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            pass
        else:
            accepted = True
            conn.close()
    finally:
        listener.close()

    assert "CONNECTED" not in out, out
    assert "CONNECT_FAILED=" in out, out
    assert not accepted, "the sandboxed child connected to a host listener"
    assert elapsed < 3.0, f"network failure took {elapsed:.2f}s: {out}"


def test_off_keeps_the_159_env_scrub():
    """With the sandbox off, the fallback still hides the daemon env (#159)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        sentinel = f"saku-164-fallback-{os.getpid()}-{time.time_ns()}"
        previous = _set_env(
            {
                "OPENAI_API_KEY": sentinel,
                "SAKU_TEST_CUSTOM_VAR": sentinel,
            }
        )
        try:
            with _sandbox_mode("off"):
                out = execute_code.run(
                    root,
                    body=(
                        "import os\n"
                        "print('OPENAI_API_KEY=' + os.environ.get('OPENAI_API_KEY', '<unset>'))\n"
                        "print('SAKU_TEST_CUSTOM_VAR=' + os.environ.get('SAKU_TEST_CUSTOM_VAR', '<unset>'))\n"
                        "print('PATH_PRESENT=' + str('PATH' in os.environ))\n"
                        "print('HOME_PRESENT=' + str('HOME' in os.environ))\n"
                    ),
                )
        finally:
            _restore_env(previous)

        assert sentinel not in out, out
        assert "OPENAI_API_KEY=<unset>" in out, out
        assert "SAKU_TEST_CUSTOM_VAR=<unset>" in out, out
        assert "PATH_PRESENT=True" in out, out
        assert "HOME_PRESENT=True" in out, out


def test_auto_falls_back_when_bwrap_is_unavailable():
    original = sandbox.is_available
    original_path = sandbox.bwrap_path
    sandbox.is_available = lambda force=None: False
    sandbox.bwrap_path = lambda: None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = _root(tmp)
            with _sandbox_mode("auto"):
                out = execute_code.run(root, body="print('fallback-ran')\n")
    finally:
        sandbox.is_available = original
        sandbox.bwrap_path = original_path

    assert "fallback-ran" in out, out


def test_bwrap_mode_fails_closed_when_unavailable():
    original = sandbox.is_available
    sandbox.is_available = lambda force=None: False
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = _root(tmp)
            with _sandbox_mode("bwrap"):
                out = execute_code.run(root, body="print('must-not-run')\n")
    finally:
        sandbox.is_available = original

    assert "[ERROR] sandbox unavailable" in out, out
    assert "must-not-run" not in out, out


def test_bwrap_setup_error_is_reported_without_retry():
    original_available = sandbox.is_available
    original_wrap = sandbox.wrap_command
    sandbox.is_available = lambda force=None: True

    def failing_wrap(argv, study_dir):
        return [
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('bwrap: simulated setup failure\\n'); sys.exit(1)",
        ]

    sandbox.wrap_command = failing_wrap
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = _root(tmp)
            with _sandbox_mode("bwrap"):
                out = execute_code.run(root, body="print('must-not-run')\n")
    finally:
        sandbox.is_available = original_available
        sandbox.wrap_command = original_wrap

    assert "[ERROR] sandbox failed:" in out, out
    assert "simulated setup failure" in out, out
    assert "must-not-run" not in out, out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    skipped = 0
    for fn in tests:
        try:
            fn()
        except _Skip:
            skipped += 1
            print(f"    -> SKIPPED (bwrap unavailable): {fn.__name__}")
        else:
            print(f"    -> PASS: {fn.__name__}")
    if os.environ.get("SAKU_REQUIRE_BWRAP") == "1" and skipped:
        print(
            f"[!] {skipped} sandbox test(s) skipped but "
            "SAKU_REQUIRE_BWRAP=1 requires bwrap"
        )
        raise SystemExit(1)
    if skipped:
        print(
            f"[*] {len(tests) - skipped} execute-code sandbox tests passed, "
            f"{skipped} skipped (bwrap unavailable)!"
        )
    else:
        print(f"[*] All {len(tests)} execute-code sandbox tests PASSED!")


if __name__ == "__main__":
    run_tests()
