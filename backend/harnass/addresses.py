"""One spelling for the name of a computer, and which addresses belong to this computer or its own network."""

from __future__ import annotations

import ipaddress
import re
import socket

#: Names that lead to this computer, or to what a cloud tells only its own computers
BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal", "169.254.169.254"})
_LABEL_RE = re.compile(r"[a-z0-9_-]{1,63}")
_NUMBER_RE = re.compile(r"[0-9]+|0x[0-9a-f]*")


def is_blocked_ip(address: str) -> bool:
    """Whether an address belongs to this computer, to its own network, or to nobody."""
    try:
        addr = ipaddress.ip_address(address)
    except ValueError:
        return False
    if inner := getattr(addr, "ipv4_mapped", None):
        return is_blocked_ip(str(inner))
    return (
        not addr.is_global  # also what is shared inside of a network, such as the addresses of Tailscale
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or getattr(addr, "is_site_local", False)  # the private addresses of old IPv6 networks
    )


def is_own_network(address: str) -> bool:
    """Whether a public address is this computer's own, or that of a neighbour. With IPv6 each device at home has one.

    The system is asked which address it would use to get there. Nothing is sent for that.
    """
    newer = ":" in address
    try:
        with socket.socket(socket.AF_INET6 if newer else socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((address, 9))
            source = probe.getsockname()[0]
    except OSError:
        return False  # no way leads there
    return _same_network(address, source)


def _same_network(address: str, source: str) -> bool:
    return ipaddress.ip_address(address) in ipaddress.ip_network((source, 64 if ":" in source else 32), strict=False)


def plain_host(raw: str) -> str:
    """Write a host one way, whatever way it came: `LOCALHOST.`, `[::1]`, `0x7f.1` and `::ffff:127.0.0.1` too.

    Returns an empty text for what is no host. Numbers are read as browsers read them.
    """
    text = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    if ":" in text:
        try:
            found = ipaddress.IPv6Address(text)
        except ValueError:
            return ""
        return "" if found.scope_id is not None else str(found.ipv4_mapped or found)
    labels = raw.lower().removesuffix(".").split(".")
    if not raw.isascii() or len(raw) > 253 or not all(_LABEL_RE.fullmatch(label) for label in labels):
        return ""
    return _ipv4(labels) if _NUMBER_RE.fullmatch(labels[-1]) else ".".join(labels)


def _ipv4(parts: list[str]) -> str:
    """`127.1`, `2130706433` and `0177.0.0.1` are all ways to write 127.0.0.1. The last part fills what is left."""
    try:
        numbers = [int(part[2:] or "0", 16) if part.startswith("0x") else int(part, 8 if part[0] == "0" else 10) for part in parts]
    except ValueError:
        return ""
    *first, last = numbers
    if len(numbers) > 4 or any(number > 255 for number in first) or last >= 256 ** (4 - len(first)):
        return ""
    return str(ipaddress.IPv4Address(int.from_bytes(bytes(first).ljust(4, b"\0")) + last))


def is_this_computer(host: str) -> bool:
    """Whether a host in its one spelling is this computer, by the three names that dev servers listen on.

    `app.localhost` is one too: browsers never look up what ends in `.localhost`. All other addresses that only lead to
    this computer, such as 127.0.0.2 and 0.0.0.0, are not: another program can listen there.
    """
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
