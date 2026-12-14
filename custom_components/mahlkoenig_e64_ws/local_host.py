"""Grinder addresses shared by local WSS and Grind-by-Sync."""

from ipaddress import IPv4Address, IPv6Address, ip_address
import re

_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def parse_ip(value: str | None) -> IPv4Address | IPv6Address | None:
    """Compare peer addresses consistently on IPv4 and dual-stack sockets."""
    if not value:
        return None
    try:
        address = ip_address(value)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def sanitize_local_host(raw_host: str) -> str:
    """Extract a single grinder IP or DNS name, accepting pasted local URLs."""
    host = re.sub(r"^(?:https?|wss?)://", "", raw_host.strip(), flags=re.IGNORECASE)
    host = re.split(r"[/#?]", host, maxsplit=1)[0].strip()
    if not host or "@" in host or any(ch.isspace() for ch in host):
        return ""

    if host.startswith("["):
        match = re.fullmatch(r"\[([^\]]+)\](?::[0-9]+)?", host)
        if not match or ":" not in (host := match[1]):
            return ""
    elif host.count(":") == 1:
        host, port = host.rsplit(":", 1)
        if not port.isdecimal():
            return ""

    if address := parse_ip(host):
        if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
            return ""
        return host
    # Do not interpret malformed numeric addresses as DNS names.
    name = host.removesuffix(".")
    if not name or len(name) > 253 or re.fullmatch(r"[0-9.]+", name):
        return ""
    if all(_HOST_LABEL.fullmatch(label) for label in name.split(".")):
        return host.lower()
    return ""


def url_host(host: str) -> str:
    """Bracket a sanitized IPv6 literal when using it in a URL."""
    return f"[{host}]" if ":" in host else host
