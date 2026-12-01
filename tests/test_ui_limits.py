#!/usr/bin/env python3
"""DoS guards for the Web UI (#169): bounded bodies and a bounded session map.

No LLM and no real network beyond loopback: the Content-Length checks happen
before authentication or chat handling, so raw requests are enough.
"""

import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

CODE_ROOT = Path(__file__).parent
if str(CODE_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT.parent))

from saku import ui

os.environ.setdefault(
    "SAKU_AUDIT_FILE", str(Path(tempfile.mkdtemp(prefix="saku-test-audit-")) / "audit.log")
)
os.environ.setdefault(
    "SAKU_CONVERSATION_FILE",
    str(Path(tempfile.mkdtemp(prefix="saku-test-conv-")) / "conversation.jsonl"),
)


def _start_server():
    server = ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.Handler)
    server._test_port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _stop(server):
    server.shutdown()
    server.server_close()


def _raw_post(server, headers: str, body: bytes = b"") -> bytes:
    with socket.create_connection(("127.0.0.1", server._test_port), timeout=5) as sock:
        sock.sendall(
            b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
            + headers.encode("ascii")
            + b"\r\n"
            + body
        )
        chunks = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    return b"".join(chunks)


def _status(response: bytes) -> int:
    return int(response.split(b" ", 2)[1])


def test_missing_content_length_is_400():
    server = _start_server()
    try:
        response = _raw_post(server, "")
        assert _status(response) == 400, response
        assert b"Content-Length" in response
    finally:
        _stop(server)


def test_malformed_content_length_is_400():
    server = _start_server()
    try:
        for value in ("abc", "-1", "1.5", ""):
            response = _raw_post(server, f"Content-Length: {value}\r\n")
            assert _status(response) == 400, (value, response)
    finally:
        _stop(server)


def test_oversized_content_length_is_400():
    server = _start_server()
    try:
        response = _raw_post(server, f"Content-Length: {ui.MAX_REQUEST_BYTES + 1}\r\n")
        assert _status(response) == 400, response
    finally:
        _stop(server)


def test_exact_request_size_is_accepted():
    """The cap is inclusive; only one byte over is refused."""
    server = _start_server()
    try:
        body = b"x" * ui.MAX_REQUEST_BYTES
        response = _raw_post(server, f"Content-Length: {len(body)}\r\n", body)
        # Not 400: the body was read past the length check (the path/auth
        # outcome is irrelevant here).
        assert _status(response) != 400, response[:200]
    finally:
        _stop(server)


def test_slow_body_times_out_and_closes():
    """A stalled body must not pin a handler thread."""
    original_timeout = ui.Handler.timeout
    ui.Handler.timeout = 1
    server = _start_server()
    started = time.monotonic()
    try:
        with socket.create_connection(("127.0.0.1", server._test_port), timeout=8) as sock:
            # Announce a 10-byte body, then send nothing.
            sock.sendall(
                b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                b"Content-Length: 10\r\nConnection: close\r\n\r\n"
            )
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        elapsed = time.monotonic() - started
        response = b"".join(chunks)
        assert elapsed < 5, elapsed
        assert b" 408 " in response or response == b"", response
        # The server still answers after the stalled connection.
        assert _status(_raw_post(server, "")) == 400
    finally:
        ui.Handler.timeout = original_timeout
        _stop(server)
    print(f"    -> slow body closed after {elapsed:.2f}s")


def test_session_map_and_locks_are_bounded():
    saved_sessions = dict(ui._sessions)
    saved_locks = dict(ui._session_locks)
    try:
        ui._sessions.clear()
        ui._session_locks.clear()
        for i in range(ui.MAX_SESSIONS * 3):
            ui._remember_session(f"c{i}", [{"role": "user", "content": str(i)}])
        assert len(ui._sessions) == ui.MAX_SESSIONS, len(ui._sessions)
        assert "c0" not in ui._sessions
        assert f"c{ui.MAX_SESSIONS * 3 - 1}" in ui._sessions

        # Locks are bounded too, including ids whose turn never stored a
        # session (an empty message still takes the per-session lock).
        for i in range(ui.MAX_SESSION_LOCKS * 3):
            ui._session_lock(f"lock-{i}")
        assert len(ui._session_locks) <= ui.MAX_SESSION_LOCKS, len(ui._session_locks)

        # Evicting a session drops its lock instead of leaking it.
        ui._session_lock("gone")
        ui._remember_session("gone", [])
        for i in range(ui.MAX_SESSIONS):
            ui._remember_session(f"new-{i}", [])
        assert "gone" not in ui._sessions
        assert "gone" not in ui._session_locks

        # Re-using an old session refreshes it instead of letting the oldest
        # insertion be evicted unconditionally.
        oldest = next(iter(ui._sessions))
        _ = ui._load_session(oldest)
        ui._remember_session("newest", [])
        assert oldest in ui._sessions
    finally:
        ui._sessions.clear()
        ui._sessions.update(saved_sessions)
        ui._session_locks.clear()
        ui._session_locks.update(saved_locks)


def test_client_id_length_and_type_are_bounded():
    assert ui._safe_client_id("abc") == "abc"
    assert len(ui._safe_client_id("x" * ui.MAX_CLIENT_ID_CHARS)) == ui.MAX_CLIENT_ID_CHARS
    assert ui._safe_client_id("x" * (ui.MAX_CLIENT_ID_CHARS + 1)) == "default"
    assert ui._safe_client_id(None) == "default"
    assert ui._safe_client_id(123) == "default"
    assert ui._safe_client_id("") == "default"


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} UI limit tests PASSED!")


if __name__ == "__main__":
    run_tests()
