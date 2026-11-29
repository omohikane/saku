"""SSRF guard shared by the outbound HTTP tools (FETCH_URL / API_CALL).

The guard rejects a URL unless every address it can reach is public:

- the scheme must be ``http`` or ``https``;
- ``localhost`` / ``localhost.localdomain``, ``*.localhost`` and ``*.local``
  are rejected before any lookup, so a broken resolver cannot turn them into a
  public address;
- a literal IP is parsed directly, and a hostname is resolved with
  :func:`socket.getaddrinfo`; *every* returned address must be globally routable
  (``is_global``), which also covers loopback, private, link-local, reserved,
  unspecified and CGNAT (100.64.0.0/10); multicast is checked separately because
  ``is_global`` reports it as global. IPv4 addresses embedded in IPv4-mapped,
  6to4, Teredo and NAT64 IPv6 forms are checked as well;
- each redirect is checked again through :class:`GuardedRedirectHandler`.

Proxy environment variables (``HTTP_PROXY`` / ``HTTPS_PROXY`` etc.) are ignored:
:func:`build_opener` builds the opener with an empty
:class:`urllib.request.ProxyHandler`, so the checked target and the actual
connection are both direct. If a deployment needs a proxy, it must be supported
explicitly later (and then the proxy itself must be the thing checked).

Known limit: the check runs at request time, then urllib resolves the hostname
again when it connects. A malicious resolver could answer with a public address
for the check and a private one for the connection (DNS rebinding, a TOCTOU
race). Closing that would require pinning the checked address for the connect
step; it is deliberately not done here.

Resolution failures are treated as blocked (fail closed): an unreachable host
must not become an allowed one just because the lookup failed.
"""

import ipaddress
import socket
import urllib.request
from urllib.parse import urlsplit

_ALLOWED_SCHEMES = ("http", "https")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_BLOCKED_HOSTNAMES = ("localhost", "localhost.localdomain")
_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
_AMBIGUOUS_CHARS = (" ", "\\")


class BlockedURL(ValueError):
    """Raised when a URL points at a local or otherwise non-public address."""


def _embedded_ipv4(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    """Return an IPv4 address tunneled inside an IPv6 address, if any."""
    if not isinstance(addr, ipaddress.IPv6Address):
        return None
    for candidate in (addr.sixtofour, addr.teredo[1] if addr.teredo else None):
        if candidate is not None:
            return candidate
    if addr in _NAT64_NETWORK:
        return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
    return None


def _address_is_blocked(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        return _address_is_blocked(mapped)
    # is_global is False for loopback, private, link-local, reserved,
    # unspecified and shared CGNAT space (100.64.0.0/10), which is_private and
    # is_reserved both miss. Multicast reports is_global=True, so check it too.
    if not addr.is_global or addr.is_multicast:
        return True
    # A globally routable IPv6 form can still tunnel a private IPv4 target.
    embedded = _embedded_ipv4(addr)
    return embedded is not None and _address_is_blocked(embedded)


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return the literal address, or None when *host* is a DNS name.

    IPv6 zone suffixes (``fe80::1%eth0``) are stripped: the zone only selects a
    local interface and does not change whether the address is public.
    """
    try:
        return ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return None


def _check_address(address: str, host: str) -> None:
    addr = _parse_ip(address)
    if addr is None:
        # getaddrinfo normally returns numeric addresses; refuse anything else.
        raise BlockedURL(f"cannot interpret resolved address for {host}: {address!r}")
    if _address_is_blocked(addr):
        raise BlockedURL(f"{host} resolves to a non-public address ({address})")


def check_url(url: str) -> None:
    """Raise :class:`BlockedURL` unless *url* can only reach a public address."""
    if not isinstance(url, str):
        raise BlockedURL("URL must be a string")
    if any(ord(ch) < 0x20 or ch in _AMBIGUOUS_CHARS for ch in url):
        raise BlockedURL("URL contains whitespace, control characters or a backslash")

    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError) as exc:
        raise BlockedURL(f"invalid URL: {exc}") from exc

    if "%" in parsed.netloc:
        # Percent-encoded hostnames (e.g. 127%2e0%2e0%2e1) are not legitimate
        # and could reach a literal the guard would otherwise see as a name.
        raise BlockedURL("percent-encoded hostnames are not allowed")

    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise BlockedURL(f"unsupported scheme: {parsed.scheme}")

    host = parsed.hostname
    if not host:
        raise BlockedURL("URL has no hostname")

    host = host.rstrip(".")
    lowered = host.lower()
    if (
        lowered in _BLOCKED_HOSTNAMES
        or lowered.endswith(".localhost")
        or lowered.endswith(".local")
    ):
        raise BlockedURL(f"{host} is a local hostname")

    try:
        port = parsed.port or _DEFAULT_PORTS[scheme]
    except ValueError as exc:
        raise BlockedURL(f"invalid port: {exc}") from exc

    literal = _parse_ip(host)
    if literal is not None:
        if _address_is_blocked(literal):
            raise BlockedURL(f"{host} is a non-public address")
        return

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, OSError, UnicodeError, ValueError) as exc:
        raise BlockedURL(f"cannot resolve {host}: {exc}") from exc

    if not infos:
        raise BlockedURL(f"cannot resolve {host}")

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            raise BlockedURL(f"cannot resolve {host}")
        _check_address(str(sockaddr[0]), host)


class GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTP redirect handler that applies :func:`check_url` to every hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_opener() -> urllib.request.OpenerDirector:
    """Build a direct, redirect-checking opener (proxy env vars are ignored)."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        GuardedRedirectHandler(),
    )
