#!/usr/bin/env python3
"""
Unit tests for saku.netguard (SSRF guard shared by FETCH_URL / API_CALL).

No network: hostname checks use a fake ``socket.getaddrinfo`` and the tools are
asserted never to open a connection for a blocked URL.
"""

import contextlib
import os
import socket
import sys
import tempfile
import urllib.request
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku import netguard
from saku.tools import api_call, fetch_url


def _sockaddr(address, port):
    if ":" in address.split("%", 1)[0]:
        return (address, port, 0, 0)
    return (address, port)


def _url_for(host):
    return f"http://[{host}]/" if ":" in host else f"http://{host}/"


@contextlib.contextmanager
def fake_getaddrinfo(*addresses, fail=False):
    """Replace socket.getaddrinfo for the duration of the block."""
    original = socket.getaddrinfo
    calls = []

    def fake(host, port, *args, **kwargs):
        calls.append((host, port))
        if fail:
            raise socket.gaierror("fake failure")
        return [
            (socket.AF_INET6 if ":" in a.split("%", 1)[0] else socket.AF_INET,
             socket.SOCK_STREAM, 6, "", _sockaddr(a, port))
            for a in addresses
        ]

    netguard.socket.getaddrinfo = fake
    try:
        yield calls
    finally:
        netguard.socket.getaddrinfo = original


@contextlib.contextmanager
def no_network_open():
    """Fail loudly if anything actually opens a connection."""
    original = urllib.request.OpenerDirector.open

    def fail(*args, **kwargs):
        raise AssertionError("a connection was opened for a blocked URL")

    urllib.request.OpenerDirector.open = fail
    try:
        yield
    finally:
        urllib.request.OpenerDirector.open = original


def _assert_blocked(url, *addresses):
    with fake_getaddrinfo(*addresses):
        try:
            netguard.check_url(url)
        except netguard.BlockedURL:
            return
    raise AssertionError(f"expected BlockedURL for {url!r}")


def test_literal_private_addresses_rejected():
    for host in (
        "127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1",
        "169.254.169.254", "0.0.0.0", "100.64.0.1", "100.100.100.200",
        "198.18.0.1", "::1", "fe80::1", "2002:c0a8:0101::1",
        "64:ff9b::7f00:1", "::ffff:127.0.0.1", "224.0.0.1", "ff02::1",
    ):
        _assert_blocked(_url_for(host))


def test_bracketed_ipv6_and_zone_suffix_rejected():
    _assert_blocked("http://[::1]/")
    _assert_blocked("http://[fe80::1%25eth0]/")


def test_public_literal_accepted():
    netguard.check_url("http://93.184.216.34/")
    netguard.check_url("http://[2001:4860:4860::8888]/")


def test_percent_encoding_in_path_is_allowed():
    netguard.check_url("http://93.184.216.34/a%20b")


def test_ambiguous_raw_input_rejected():
    for url in (
        "http://127%2e0%2e0%2e1/",
        "http://exa mple.com/",
        "http://example.com\\@127.0.0.1/",
        "http://example.com/\x00",
        "http://example.com/\n",
    ):
        try:
            netguard.check_url(url)
        except netguard.BlockedURL:
            continue
        raise AssertionError(f"expected BlockedURL for {url!r}")


def test_local_hostnames_rejected_without_dns():
    # A resolver failure must not be the reason these are rejected: they are
    # refused before any lookup happens.
    with fake_getaddrinfo(fail=True) as calls:
        for url in (
            "http://localhost/",
            "http://localhost.localdomain/",
            "http://foo.localhost/",
            "http://foo.local/",
        ):
            try:
                netguard.check_url(url)
            except netguard.BlockedURL:
                pass
            else:
                raise AssertionError(f"expected BlockedURL for {url!r}")
    assert calls == [], f"local names were resolved: {calls}"



def test_hostname_resolving_to_loopback_rejected():
    _assert_blocked("http://evil.example/", "127.0.0.1")


def test_hostname_resolving_to_public_accepted():
    with fake_getaddrinfo("93.184.216.34") as calls:
        netguard.check_url("https://example.com/path")
    assert calls and calls[0][1] == 443


def test_any_resolved_address_private_rejected():
    _assert_blocked("http://mixed.example/", "93.184.216.34", "10.0.0.1")


def test_resolution_failure_fails_closed():
    with fake_getaddrinfo(fail=True):
        try:
            netguard.check_url("http://unresolvable.example/")
        except netguard.BlockedURL:
            return
    raise AssertionError("resolution failure should be a BlockedURL")


def test_resolution_valueerror_fails_closed():
    # getaddrinfo raises ValueError for e.g. an embedded null byte.
    original = socket.getaddrinfo

    def fake(*args, **kwargs):
        raise ValueError("embedded null byte")

    netguard.socket.getaddrinfo = fake
    try:
        try:
            netguard.check_url("http://example.com/")
        except netguard.BlockedURL:
            return
    finally:
        netguard.socket.getaddrinfo = original
    raise AssertionError("ValueError from getaddrinfo should be a BlockedURL")


def test_build_opener_ignores_proxy_environment():
    names = (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy",
    )
    saved = {name: os.environ.get(name) for name in names}
    try:
        for name in names:
            os.environ[name] = "http://127.0.0.1:9"
        opener = netguard.build_opener()
        netguard.check_url("http://93.184.216.34/")
        try:
            netguard.check_url("http://127.0.0.1/")
        except netguard.BlockedURL:
            pass
        else:
            raise AssertionError("private address was not blocked")
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    proxy_handlers = [
        h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)
    ]
    # An empty ProxyHandler registers no ``*_open`` method, so urllib may not
    # keep it in ``opener.handlers`` at all; absence is equally direct. Either
    # way no non-empty proxy mapping may survive.
    assert all(h.proxies == {} for h in proxy_handlers), [
        h.proxies for h in proxy_handlers
    ]
    assert all(
        not getattr(h, "proxies", None) for h in opener.handlers
    ), [getattr(h, "proxies", None) for h in opener.handlers]


def test_non_http_schemes_rejected():
    for url in ("file:///etc/passwd", "ftp://example.com/", "gopher://example.com/"):
        try:
            netguard.check_url(url)
        except netguard.BlockedURL:
            continue
        raise AssertionError(f"expected BlockedURL for {url!r}")


def test_userinfo_trick_rejected():
    # urlsplit's hostname is 127.0.0.1, not evil.com.
    _assert_blocked("http://evil.com@127.0.0.1/")


def test_guarded_redirect_blocks_private_target():
    handler = netguard.GuardedRedirectHandler()
    req = urllib.request.Request("http://example.com/start")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/")
    except netguard.BlockedURL:
        return
    raise AssertionError("redirect to loopback was not blocked")


def test_guarded_redirect_delegates_public_target():
    handler = netguard.GuardedRedirectHandler()
    req = urllib.request.Request("http://example.com/start")
    with fake_getaddrinfo("93.184.216.34"):
        new_req = handler.redirect_request(
            req, None, 302, "Found", {}, "http://example.com/next"
        )
    assert isinstance(new_req, urllib.request.Request)
    assert new_req.full_url == "http://example.com/next"


def test_fetch_url_blocks_before_opening():
    with tempfile.TemporaryDirectory() as tmp:
        with no_network_open():
            out = fetch_url.run(Path(tmp), url="http://127.0.0.1:8080/")
    assert isinstance(out, str) and out.startswith("[ERROR] blocked URL:"), out


def test_api_call_blocks_before_opening():
    with tempfile.TemporaryDirectory() as tmp:
        with no_network_open():
            out = api_call.run(Path(tmp), url="http://169.254.169.254/")
    assert isinstance(out, str) and out.startswith("[ERROR] blocked URL:"), out


def test_tools_report_redirect_rejection_like_initial_rejection():
    original = urllib.request.OpenerDirector.open

    def fail(*args, **kwargs):
        raise netguard.BlockedURL("redirect target is non-public")

    urllib.request.OpenerDirector.open = fail
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out_fetch = fetch_url.run(Path(tmp), url="http://93.184.216.34/")
            out_api = api_call.run(Path(tmp), url="http://93.184.216.34/")
    finally:
        urllib.request.OpenerDirector.open = original
    for out in (out_fetch, out_api):
        assert isinstance(out, str), out
        assert out.startswith("[ERROR] blocked URL:"), out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} netguard tests PASSED!")


if __name__ == "__main__":
    run_tests()
