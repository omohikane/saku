#!/usr/bin/env python3
"""Tests for #159: EXECUTE_CODE child environment and process-group timeout.

The tool used to hand the parent's environment to model-provided code, so any
``OPENAI_API_KEY`` in the service environment was readable there, and a timeout
killed only the direct child, leaving grandchildren running. The environment
allow-list narrows accidental exposure only; same-uid boundaries are #164.
"""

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


def _pid_running(pid: int) -> bool:
    """True while the PID is a live (non-zombie) process."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        state = stat.rsplit(")", 1)[1].split()[0]
        return state != "Z"
    except (FileNotFoundError, IndexError):
        return True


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
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        out = execute_code.run(
            root,
            body=(
                "import pathlib, subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                "pathlib.Path('grandchild.pid').write_text(str(child.pid))\n"
                "time.sleep(60)\n"
            ),
        )
        assert "[ERROR] Execution timed out" in out, out

        pid_file = root / "study" / "grandchild.pid"
        assert pid_file.is_file(), out
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        try:
            deadline = time.monotonic() + 5.0
            while _pid_running(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not _pid_running(pid), f"grandchild {pid} survived the timeout"
        finally:
            if _pid_running(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_timeout_does_not_hang_on_an_escaped_pipe_holder():
    """A setsid grandchild holding our pipes must not block the timeout path."""
    if not hasattr(os, "setsid"):
        print("    -> SKIP: os.setsid is unavailable")
        return

    with tempfile.TemporaryDirectory() as tmp:
        root = _root(tmp)
        escaped_pid: int | None = None
        try:
            started = time.monotonic()
            out = execute_code.run(
                root,
                body=(
                    "import pathlib, subprocess, sys, time\n"
                    "child = subprocess.Popen(\n"
                    "    [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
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

            pid_file = root / "study" / "escaped.pid"
            assert pid_file.is_file(), out
            escaped_pid = int(pid_file.read_text(encoding="utf-8").strip())
            assert _pid_running(escaped_pid), "the test grandchild did not escape the group"
        finally:
            if escaped_pid is not None and _pid_running(escaped_pid):
                try:
                    os.kill(escaped_pid, signal.SIGKILL)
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
