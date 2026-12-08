"""TLS certificate inspection, TOFU validation, and pinning for Mahlkönig E64 WS local WSS."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import re
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import serialization

_PEM_CERT_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----\s+[\sA-Za-z0-9+/=]+?\s+-----END CERTIFICATE-----",
    re.MULTILINE,
)


class E64CertificateError(Exception):
    """Raised when a local E64 WS TLS certificate cannot be parsed, validated, or loaded."""


@dataclass(frozen=True, slots=True)
class CertificateInfo:
    """Human-readable metadata extracted from a pinned or fetched X.509 certificate."""

    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    fingerprint: str
    san_dns: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FetchedCertificate:
    """A live TLS certificate inspected on a specific grinder port (e.g. 443 or 9997)."""

    port: int
    pem: str
    info: CertificateInfo


def split_pem_certificates(pem_bundle: str) -> list[str]:
    """Extract normalized individual PEM certificates from a single cert or bundle."""
    matches = _PEM_CERT_RE.findall(pem_bundle or "")
    return [m.strip() + "\n" for m in matches]


def parse_certificate_info(pem: str) -> CertificateInfo:
    """Parse X.509 subject, issuer, validity window, and SHA-256 fingerprint from PEM."""
    certs = split_pem_certificates(pem)
    if not certs:
        raise E64CertificateError("No valid PEM certificate block found")
    try:
        cert = x509.load_pem_x509_certificate(certs[0].encode("ascii"))
    except (ValueError, UnicodeEncodeError) as err:
        raise E64CertificateError(f"Could not parse X.509 certificate: {err}") from err

    der = cert.public_bytes(serialization.Encoding.DER)
    digest = hashlib.sha256(der).hexdigest().upper()
    fingerprint = ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))

    san_dns: list[str] = []
    try:
        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san_dns = list(san_ext.value.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        pass

    return CertificateInfo(
        subject=cert.subject.rfc4514_string() or "—",
        issuer=cert.issuer.rfc4514_string() or "—",
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        fingerprint=fingerprint,
        san_dns=tuple(san_dns),
    )


def parse_certificate_bundle(pem_bundle: str) -> list[CertificateInfo]:
    """Parse every certificate in a PEM bundle (deduplicated by SHA-256 fingerprint)."""
    certs = split_pem_certificates(pem_bundle)
    if not certs:
        raise E64CertificateError("No valid PEM certificate block found")
    seen: set[str] = set()
    infos: list[CertificateInfo] = []
    for pem in certs:
        info = parse_certificate_info(pem)
        if info.fingerprint not in seen:
            seen.add(info.fingerprint)
            infos.append(info)
    return infos


def bundle_fingerprints(pem_bundle: str) -> set[str]:
    """Return the set of SHA-256 fingerprints across all certificates in a PEM bundle."""
    if not pem_bundle or not pem_bundle.strip():
        return set()
    try:
        return {info.fingerprint for info in parse_certificate_bundle(pem_bundle)}
    except E64CertificateError:
        return set()


def join_pem_bundle(fetched: list[FetchedCertificate]) -> str:
    """Combine deduplicated fetched certificates into a single PEM bundle string."""
    seen: set[str] = set()
    pems: list[str] = []
    for item in fetched:
        if item.info.fingerprint not in seen:
            seen.add(item.info.fingerprint)
            pems.append(item.pem.strip() + "\n")
    return "".join(pems)


def _sanitize_cert_dn(value: str, *, max_len: int = 160) -> str:
    """Sanitize untrusted X.509 subject/issuer DN strings before Markdown rendering (blocks injection)."""
    # Keep only safe printable ASCII/Latin DN characters; strip newlines, backticks, Markdown syntax
    cleaned = "".join(
        ch if (ch.isprintable() and ch not in "`*_[]()!<>\\|\r\n\t") else " "
        for ch in str(value or "")
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        cleaned = f"{cleaned[: max_len - 1]}…"
    return cleaned or "unknown"


def format_certificate_list(
    fetched: list[FetchedCertificate],
    old_fingerprints: set[str] | None = None,
) -> str:
    """Format every inspected certificate (with port & NEW/unchanged marker) for TOFU UI."""
    if not fetched:
        return "- **Status:** —"
    lines: list[str] = []
    for item in fetched:
        info = item.info
        status_tag = ""
        if old_fingerprints:
            status_tag = (
                " *(unchanged)*" if info.fingerprint in old_fingerprints else " *(NEW)*"
            )
        safe_subject = _sanitize_cert_dn(info.subject)
        safe_issuer = _sanitize_cert_dn(info.issuer)
        lines.append(
            f"- **Port {item.port}{status_tag}**\n"
            f"  - Subject: `{safe_subject}`\n"
            f"  - Issuer: `{safe_issuer}`\n"
            f"  - Valid: `{info.not_before.date().isoformat()}` to `{info.not_after.date().isoformat()}`\n"
            f"  - SHA-256: `{info.fingerprint}`"
        )
    return "\n".join(lines)


def is_certificate_expired(info: CertificateInfo, *, now: datetime | None = None) -> bool:
    """Return True if the certificate is past its not_after timestamp."""
    ref = now or datetime.now(UTC)
    return ref >= info.not_after


def days_until_expiry(info: CertificateInfo, *, now: datetime | None = None) -> int:
    """Return whole days remaining before certificate expiry (negative if already expired)."""
    ref = now or datetime.now(UTC)
    return int((info.not_after - ref).total_seconds() // 86400)


def validate_certificate(info: CertificateInfo, *, now: datetime | None = None) -> None:
    """Ensure a fetched certificate is currently within its X.509 validity window."""
    ref = now or datetime.now(UTC)
    if ref < info.not_before:
        raise E64CertificateError(
            f"Certificate is not valid until {info.not_before.date().isoformat()}"
        )
    if ref >= info.not_after:
        raise E64CertificateError(
            f"Certificate expired on {info.not_after.date().isoformat()}"
        )


def bundle_expiry_summary(
    pem_bundle: str, *, now: datetime | None = None
) -> tuple[CertificateInfo, int]:
    """Return the soonest-expiring certificate in a bundle and its days until expiry."""
    infos = parse_certificate_bundle(pem_bundle)
    soonest = min(infos, key=lambda c: c.not_after)
    return soonest, days_until_expiry(soonest, now=now)


def create_ssl_context(pem_bundle: str) -> ssl.SSLContext:
    """Create a strict pinned TLS SSLContext trusting only the pinned certificate(s)."""
    certs = split_pem_certificates(pem_bundle)
    if not certs:
        raise E64CertificateError("Cannot build pinned SSLContext from empty certificate data")

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    # Allow self-signed embedded IoT certs without strict CA extensions and pinned leaf certs
    ctx.verify_flags = (
        ctx.verify_flags & ~ssl.VERIFY_X509_STRICT
    ) | ssl.VERIFY_X509_PARTIAL_CHAIN
    try:
        ctx.load_verify_locations(cadata="".join(certs))
    except ssl.SSLError as err:
        raise E64CertificateError(f"Failed to load pinned TLS certificate: {err}") from err
    return ctx


def _split_host_and_port(host: str, default_port: int) -> tuple[str, int]:
    cleaned = host.strip()
    if cleaned.startswith("["):
        end = cleaned.find("]")
        if end == -1:
            raise ValueError(f"Invalid IPv6 host: {host}")
        h = cleaned[1:end]
        rest = cleaned[end + 1 :]
        if rest.startswith(":"):
            return h, int(rest[1:])
        return h, default_port
    if cleaned.count(":") == 1:
        h, p = cleaned.rsplit(":", 1)
        return h, int(p)
    return cleaned, default_port


async def async_fetch_server_certificate(
    host: str,
    port: int = 443,
    *,
    timeout_seconds: float = 6.0,
) -> str:
    """Perform a bare TLS handshake (no HTTP/credentials) and return the peer leaf PEM."""
    bare_host, resolved_port = _split_host_and_port(host, port)
    if not bare_host:
        raise ValueError("Host cannot be empty")

    probe_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    probe_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    probe_ctx.check_hostname = False
    probe_ctx.verify_mode = ssl.CERT_NONE

    _, writer = await asyncio.wait_for(
        asyncio.open_connection(bare_host, resolved_port, ssl=probe_ctx),
        timeout=timeout_seconds,
    )
    try:
        ssl_obj = writer.get_extra_info("ssl_object")
        der = ssl_obj.getpeercert(binary_form=True) if ssl_obj is not None else None
        if not der:
            raise E64CertificateError(
                f"Peer {bare_host}:{resolved_port} presented no TLS certificate"
            )
        return ssl.DER_cert_to_PEM_cert(der).strip() + "\n"
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
        except Exception:  # noqa: BLE001
            pass


async def async_fetch_grinder_certificates(
    host: str,
    wss_port: int = 9997,
    *,
    timeout_seconds: float = 6.0,
) -> list[FetchedCertificate]:
    """Fetch leaf PEM(s) from the grinder's HTTPS login port (443) and WSS port.

    Deduplicates when both ports present the identical leaf certificate, and surfaces
    connectivity errors on the WSS port explicitly so setup/repair never fails opaquely later.
    """
    bare_host, login_port = _split_host_and_port(host, 443)
    primary_pem = await async_fetch_server_certificate(
        bare_host, login_port, timeout_seconds=timeout_seconds
    )
    primary_info = parse_certificate_info(primary_pem)
    fetched: list[FetchedCertificate] = [
        FetchedCertificate(port=login_port, pem=primary_pem, info=primary_info)
    ]

    if wss_port and wss_port != login_port:
        wss_pem = await async_fetch_server_certificate(
            bare_host, wss_port, timeout_seconds=timeout_seconds
        )
        wss_info = parse_certificate_info(wss_pem)
        if wss_info.fingerprint != primary_info.fingerprint:
            fetched.append(FetchedCertificate(port=wss_port, pem=wss_pem, info=wss_info))

    return fetched
