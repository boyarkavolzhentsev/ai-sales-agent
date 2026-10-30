"""Callback target safety (SSRF). Pure except for the resolver the caller passes in.

The callback URL is configuration, but a hostname is not an address: it can point at a private
service, and it can change between the check and the connection. So there are three layers:

1. ``validate_callback_url``: the URL itself, at configuration time, without any lookup. Only
   ``https``; no credentials or fragment; no IP literal or hostname that is not public.
2. ``check_resolved_addresses``: every address the hostname resolves to, right before a request.
3. The connection guard (``client.py``): the address actually connected to, so a DNS answer that
   changes after step 2 is still refused. Redirects are never followed at all.

``allow_internal`` is the explicit opt-in for a callback inside the deployment's own network: it
allows private and loopback targets (and plain http outside production). It never allows another
scheme, and it is not needed for any public host.
"""

import ipaddress
import re
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

_HOSTNAME_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_INTERNAL_SUFFIXES = (".localhost", ".local", ".localdomain", ".internal", ".intranet", ".lan", ".home", ".corp", ".home.arpa")
_INTERNAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})

Resolver = Callable[[str, int], Iterable[str]]


class CallbackTargetError(ValueError):
    """``code`` is stable and safe to record; the URL is never part of it."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def is_public_address(address: str) -> bool:
    """A globally routable unicast address. IPv4-mapped IPv6 is judged by its IPv4 address (the
    usual way past a naive check), and an unparsable address is not public."""
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return parsed.is_global and not (parsed.is_multicast or parsed.is_reserved or parsed.is_unspecified)


def _ip_literal(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.split("%", 1)[0]))
    except ValueError:
        return None


def validate_callback_url(url: str, *, allow_internal: bool, production: bool = False) -> None:
    """Raises CallbackTargetError. No lookup is made."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise CallbackTargetError("CALLBACK_URL_MALFORMED") from None
    if url != url.strip() or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise CallbackTargetError("CALLBACK_URL_MALFORMED")
    if parts.scheme not in ("https", "http"):
        raise CallbackTargetError("CALLBACK_SCHEME_NOT_ALLOWED")
    if parts.scheme == "http" and (production or not allow_internal):
        raise CallbackTargetError("CALLBACK_HTTPS_REQUIRED")
    if parts.username is not None or parts.password is not None or parts.fragment or not host:
        raise CallbackTargetError("CALLBACK_URL_MALFORMED")
    if port == 0:
        raise CallbackTargetError("CALLBACK_URL_MALFORMED")
    if allow_internal:
        return
    host = host.lower()
    literal = _ip_literal(host)
    if literal is not None:
        if not is_public_address(literal):
            raise CallbackTargetError("CALLBACK_HOST_NOT_PUBLIC")
        return
    labels = host.split(".")
    if host in _INTERNAL_NAMES or host.endswith(_INTERNAL_SUFFIXES) or len(labels) < 2:
        raise CallbackTargetError("CALLBACK_HOST_NOT_PUBLIC")
    # A numeric last label is not a DNS name: "2130706433", "0x7f.1" and "127.1" are all forms
    # of 127.0.0.1 that a resolver accepts and an IP parser does not.
    if not all(_HOSTNAME_LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit() or labels[-1].startswith("0x"):
        raise CallbackTargetError("CALLBACK_HOST_NOT_PUBLIC")


def check_resolved_addresses(addresses: Iterable[str]) -> None:
    """Every address must be public: one bad record among good ones is still a way in."""
    found = list(addresses)
    if not found:
        raise CallbackTargetError("CALLBACK_HOST_UNRESOLVED")
    if not all(is_public_address(address) for address in found):
        raise CallbackTargetError("CALLBACK_HOST_NOT_PUBLIC")


def validate_origin(origin: str) -> None:
    """A browser origin for CORS: scheme and host only. ``*`` is never accepted."""
    try:
        parts = urlsplit(origin)
        host = parts.hostname
        _ = parts.port
    except ValueError:
        raise CallbackTargetError("ORIGIN_MALFORMED") from None
    if parts.scheme not in ("https", "http") or not host or "*" in origin or parts.path or parts.query or parts.fragment:
        raise CallbackTargetError("ORIGIN_MALFORMED")
    if parts.username is not None or parts.password is not None:
        raise CallbackTargetError("ORIGIN_MALFORMED")
