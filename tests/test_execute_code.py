#!/usr/bin/env python3
"""Tests for #159: EXECUTE_CODE child environment and process-group timeout.

The tool used to hand the parent's environment to model-provided code, so any
``OPENAI_API_KEY`` in the service environment was readable there, and a timeout
killed only the direct child, leaving grandchildren running. The environment
allow-list is now the fallback; the bwrap boundary is #164 (see
``test_execute_code_sandbox.py``).
"""

import contextlib
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Never read the live config.toml `[tools] sandbox` from a plain-script run.
# A nonexistent override path makes load_config() return an empty config.
os.environ.setdefault(
    "SAKU_CONFIG",
    str(
        Path(tempfile.gettempdir())
        / f"saku-test-config-{os.getpid()}-{time.time_ns()}.toml"
    ),
)

from saku import sandbox
from saku.config import get_sandbox_mode
from saku.tools import execute_code


def _root(tmp: str) -> Path:
    root = Path(tmp) / "memory"
    root.mkdir()
    return root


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


@contextlib.contextmanager
def _sandbox_mode(mode: str):
    """Force a sandbox mode for one test (the getter reads the env live)."""
    previous = os.environ.get("SAKU_SANDBOX")
    os.environ["SAKU_SANDBOX"] = mode
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("SAKU_SANDBOX", None)
        else:
            os.environ["SAKU_SANDBOX"] = previous


def _sandbox_active() -> bool:
    return get_sandbox_mode() != "off" and sandbox.is_available()


def _marker() -> str:
    return f"saku-execute-code-test-{os.getpid()}-{time.time_ns()}"


def _pids_with_marker(marker: str) -> list[int]:
    """Host PIDs whose command line contains ``marker``.

    Inside bwrap the child has a namespace-local PID, so the PID written to a
    file is not a host PID. A unique marker in the grandchild's ``-c`` argument
    can be found from the host side in both modes.
    """
    needle = marker.encode()
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if needle in cmdline:
            found.append(int(entry.name))
    return found


def _wait_for_marker_gone(marker: str, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pids_with_marker(marker):
            return True
        time.sleep(0.05)
    return False


def test_secrets_are_not_passed_to_the_child():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        secret = "sk-test-execute-code-secret-159"
        custom = "custom-value-execute-code-159"
        parent_pythonpath = "/tmp/saku-test-pythonpath-sentinel-159"
        previous = _set_env(
            {
                "OPENAI_API_KEY": secret,
                "SAKU_TEST_CUSTOM_VAR": custom,
                "PYTHONPATH": parent_pythonpath,
            }
        )
        try:
            out = execute_code.run(
                root,
                body=(
                    "import os\n"
                    "print('OPENAI_API_KEY=' + os.environ.get('OPENAI_API_KEY', '<unset>'))\n"
                    "print('SAKU_TEST_CUSTOM_VAR=' + os.environ.get('SAKU_TEST_CUSTOM_VAR', '<unset>'))\n"
                    "print('PYTHONPATH=' + os.environ.get('PYTHONPATH', '<unset>'))\n"
                    "print('PATH_PRESENT=' + str('PATH' in os.environ))\n"
                    "print('HOME_PRESENT=' + str('HOME' in os.environ))\n"
                ),
            )
        finally:
            _restore_env(previous)

        assert secret not in out, out
        assert custom not in out, out
        assert "OPENAI_API_KEY=<unset>" in out, out
        assert parent_pythonpath not in out, out
        assert "PATH_PRESENT=True" in out, out
        assert "HOME_PRESENT=True" in out, out


def test_secret_named_allowlisted_var_is_dropped():
    """The second guard covers names that pass the allow-list (LC_*)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        sentinel = "lc-password-sentinel-159"
        previous = _set_env({"LC_PASSWORD": sentinel, "LC_ALL": "C"})
        try:
            # The sandbox deliberately passes only PATH/HOME/LANG/TMPDIR/
            # PYTHONPATH, so LC_* is a fallback-path test.
            with _sandbox_mode("off"):
                out = execute_code.run(
                    root,
                    body=(
                        "import os\n"
                        "print('LC_PASSWORD=' + os.environ.get('LC_PASSWORD', '<unset>'))\n"
                        "print('LC_ALL=' + os.environ.get('LC_ALL', '<unset>'))\n"
                    ),
                )
        finally:
            _restore_env(previous)

        assert sentinel not in out, out
        assert "LC_PASSWORD=<unset>" in out, out
        assert "LC_ALL=C" in out, out


def test_timeout_kills_the_process_group():
    marker = _marker()
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        try:
            out = execute_code.run(
                root,
                body=(
                    "import pathlib, subprocess, sys, time\n"
                    "child = subprocess.Popen([sys.executable, '-c', "
                    f"'import time; time.sleep(60)  # {marker}'])\n"
                    "pathlib.Path('grandchild.pid').write_text(str(child.pid))\n"
                    "time.sleep(60)\n"
                ),
            )
            assert "[ERROR] Execution timed out" in out, out

            assert (root / "study" / "grandchild.pid").is_file(), out
            assert _wait_for_marker_gone(marker), "the timed-out grandchild survived"
        finally:
            for pid in _pids_with_marker(marker):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_timeout_does_not_hang_on_an_escaped_pipe_holder():
    """A setsid grandchild holding our pipes must not block the timeout path."""
    if not hasattr(os, "setsid"):
        print("    -> SKIP: os.setsid is unavailable")
        return

    sandboxed = _sandbox_active()
    marker = _marker()
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        try:
            started = time.monotonic()
            out = execute_code.run(
                root,
                body=(
                    "import pathlib, subprocess, sys, time\n"
                    "child = subprocess.Popen(\n"
                    "    [sys.executable, '-c', "
                    f"'import time; time.sleep(60)  # {marker}'],\n"
                    "    start_new_session=True,\n"
                    ")\n"
                    "pathlib.Path('escaped.pid').write_text(str(child.pid))\n"
                    "time.sleep(60)\n"
                ),
            )
            elapsed = time.monotonic() - started
            print(f"    [H3] escaped pipe-holder: run() returned in {elapsed:.2f}s")

            assert "[ERROR] Execution timed out" in out, out
            assert elapsed < 15.0, f"run() took {elapsed:.1f}s with an escaped pipe-holder"
            assert (root / "study" / "escaped.pid").is_file(), out

            if sandboxed:
                # bwrap is PID 1 in its namespace: when the group is killed,
                # the whole namespace dies, including a setsid grandchild.
                assert _wait_for_marker_gone(marker), (
                    "the sandboxed escaped grandchild survived"
                )
            else:
                # The fallback path cannot kill a process that left the group;
                # the point of this test is that _reap still returns promptly.
                assert _pids_with_marker(marker), (
                    "the test grandchild did not escape the group"
                )
        finally:
            for pid in _pids_with_marker(marker):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_child_runs_under_the_same_interpreter():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        out = execute_code.run(
            root, body="import os, sys\nprint(os.path.realpath(sys.executable))\n"
        )
        assert os.path.realpath(sys.executable) in out, out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} execute-code tests PASSED!")


if __name__ == "__main__":
    run_tests()
