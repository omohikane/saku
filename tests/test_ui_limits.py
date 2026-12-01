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


def _raw_post(server, headers: str) -> bytes:
    with socket.create_connection(("127.0.0.1", server._test_port), timeout=5) as sock:
        sock.sendall(
            b"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
            + headers.encode("ascii")
            + b"\r\n"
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


def test_session_map_is_bounded():
    saved = dict(ui._sessions)
    try:
        ui._sessions.clear()
        for i in range(ui.MAX_SESSIONS + 5):
            ui._remember_session(f"c{i}", [{"role": "user", "content": str(i)}])
        assert len(ui._sessions) == ui.MAX_SESSIONS, len(ui._sessions)
        assert "c0" not in ui._sessions
        assert f"c{ui.MAX_SESSIONS + 4}" in ui._sessions
        # Re-using an old session refreshes it instead of letting the oldest
        # insertion be evicted unconditionally.
        oldest = next(iter(ui._sessions))
        _ = ui._load_session(oldest)
        ui._remember_session("newest", [])
        assert oldest in ui._sessions
    finally:
        ui._sessions.clear()
        ui._sessions.update(saved)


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
