import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from saku import sandbox
from saku.config import get_sandbox_mode

# The fallback child (no bwrap) gets a minimal environment: only what a normal
# Python script needs. This narrows accidental exposure but is not a secret
# boundary: a same-uid child can still read /proc/<ppid>/environ and the
# daemon's files. The bwrap path in saku/sandbox.py is the actual boundary
# (#164).
_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "LANG",
    "TERM",
    "TMPDIR",
    "TZ",
    "NO_PROXY",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)
_ENV_ALLOWLIST_PREFIXES = ("LC_",)

# Second guard for allow-listed prefixes (and any future addition): an
# allow-listed-looking name must still not look secret.
_SECRET_NAME = re.compile(r"_API_KEY$|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)

_REAP_TIMEOUT = 1.0
_warned_fallback = False


def _warn_unsandboxed() -> None:
    """Tell the operator once when auto silently degrades to the fallback."""
    global _warned_fallback
    if _warned_fallback:
        return
    _warned_fallback = True
    print(
        "[saku] EXECUTE_CODE: bwrap unavailable, running unsandboxed (#164)",
        file=sys.stderr,
    )


def _child_env(study_dir: Path) -> dict[str, str]:
    """Build the environment for the child interpreter."""
    env = {
        name: value
        for name, value in os.environ.items()
        if name in _ENV_ALLOWLIST or name.startswith(_ENV_ALLOWLIST_PREFIXES)
    }
    env = {name: value for name, value in env.items() if not _SECRET_NAME.search(name)}

    # sys.path injection: allow both `import foo` (from study/) and
    # `from study.foo import ...` (from memory root) to work. The parent's
    # PYTHONPATH is deliberately not inherited.
    env["PYTHONPATH"] = str(study_dir) + os.pathsep + str(study_dir.parent)
    return env


def _kill_process_group(proc: subprocess.Popen) -> None:
    """Kill the child and any grandchildren in its process group (#159)."""
    if not hasattr(os, "killpg"):
        # Windows has no process groups here; terminate the direct child only.
        try:
            proc.kill()
        except OSError:
            pass
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        # The process group is already gone (or otherwise cannot be signalled).
        pass


def _reap(proc: subprocess.Popen) -> None:
    """Reap a killed child without letting an escaped pipe-holder hang us.

    A grandchild that left the process group (setsid/double-fork) can still
    hold stdout/stderr open, so ``communicate()`` may never return. Close the
    pipes and wait with a bound instead (#159 review H3).
    """
    try:
        proc.communicate(timeout=_REAP_TIMEOUT)
        return
    except subprocess.TimeoutExpired:
        pass

    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=_REAP_TIMEOUT)
    except (subprocess.TimeoutExpired, ProcessLookupError):
        pass


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    """Execute arbitrary Python code block provided by SAKU inside the study directory.

    Expects python code block in the body.
    """
    code_content = body.strip()
    if not code_content:
        return "[ERROR] Code block is empty."

    study_dir = base / "study"
    study_dir.mkdir(exist_ok=True)

    temp_file_path: Path | None = None
    proc: subprocess.Popen | None = None
    try:
        # Resolve the sandbox inside the try: a config error is a tool result,
        # not an exception escaping into the dispatcher. ``auto`` keeps the
        # #159 scrub when bwrap is unusable; ``bwrap`` must not fall back.
        mode = get_sandbox_mode()
        available = sandbox.is_available() if mode != "off" else False
        if mode == "bwrap" and not available:
            return (
                "[ERROR] sandbox unavailable: bwrap is not installed or cannot "
                "create a namespace on this host (set [tools] sandbox = \"auto\" "
                "or \"off\" to allow unsandboxed execution)."
            )
        use_sandbox = mode == "bwrap" or (mode == "auto" and available)
        if mode == "auto" and not use_sandbox:
            _warn_unsandboxed()
        if use_sandbox and not os.access(sys.executable, os.X_OK):
            return f"[ERROR] sandbox unavailable: interpreter is not executable: {sys.executable}"

        # Write code to a temporary python file inside _saku/study/ to keep execution local
        # We use a temp file prefix to avoid collision
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".py",
            dir=study_dir,
            delete=False,
            encoding="utf-8"
        ) as f:
            # Record the path before writing, so a write failure still cleans up.
            temp_file_path = Path(f.name)
            f.write(code_content)

        if use_sandbox:
            try:
                argv = sandbox.wrap_command(
                    [sys.executable, str(temp_file_path)], study_dir
                )
            except sandbox.SandboxUnavailable as exc:
                return f"[ERROR] sandbox unavailable: {exc}"
            # bwrap gets an empty environment of its own; the child environment
            # is set inside the sandbox with --setenv. This keeps even
            # /proc/1/environ (bwrap itself) empty.
            env: dict[str, str] = {}
        else:
            argv = [sys.executable, str(temp_file_path)]
            env = _child_env(study_dir)

        # Run script with a timeout to prevent infinite loops
        # cwd is set to study_dir so files created by SAKU's script stay there
        print(f"[*] Running SAKU script: {temp_file_path.name}")
        proc = subprocess.Popen(
            argv,
            cwd=study_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,  # own process group, so a timeout kills its members
        )
        try:
            stdout_raw, stderr_raw = proc.communicate(timeout=5.0)  # 5-second execution limit
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            _reap(proc)
            return "[ERROR] Execution timed out (limit: 5.0 seconds)."

        stdout = stdout_raw.strip()
        stderr = stderr_raw.strip()
        exit_code = proc.returncode

        # A failed bwrap setup (namespace, bind) is not a child failure. Report
        # it as such and never retry unsandboxed.
        if use_sandbox and sandbox.is_sandbox_error(exit_code, stdout_raw, stderr_raw):
            detail = next(
                (line for line in stderr_raw.splitlines() if line.startswith("bwrap: ")),
                stderr_raw.strip(),
            )
            return f"[ERROR] sandbox failed: {detail}"

        output = []
        if stdout:
            output.append(f"[STDOUT]\n{stdout}")
        if stderr:
            output.append(f"[STDERR]\n{stderr}")

        result_text = "\n".join(output).strip()
        if not result_text:
            result_text = f"(Success with no output, exit code: {exit_code})"
        else:
            result_text = f"{result_text}\n(Exit code: {exit_code})"

        return result_text

    except Exception as e:
        return f"[ERROR] Execution failed: {e}"
    finally:
        try:
            # Every path: kill any surviving group members, then remove the script.
            if proc is not None:
                _kill_process_group(proc)
                try:
                    proc.wait(timeout=_REAP_TIMEOUT)
                except (subprocess.TimeoutExpired, ProcessLookupError):
                    pass
            if temp_file_path is not None and temp_file_path.exists():
                temp_file_path.unlink()
        except OSError:
            # Cleanup must never replace the result string with a traceback.
            pass
