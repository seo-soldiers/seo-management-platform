"""SSRF-safe HTTP fetching, redirect validation and polite rate limiting.

Every outbound request made by the application goes through :func:`safe_fetch`.
The function validates the scheme, hostname and every resolved IP before the
request, follows redirects manually, validates each redirect target, verifies
the connected peer address where the transport exposes it, and enforces a
maximum download size and timeout.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl

try:
    import certifi
except Exception:  # noqa: BLE001
    certifi = None  # type: ignore[assignment]
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import Settings
from .constants import (
    HTTP_CONNECTION,
    HTTP_DNS,
    HTTP_ERROR,
    HTTP_INVALID,
    HTTP_SSRF,
    HTTP_TIMEOUT,
    HTTP_TLS,
    HTTP_TOO_LARGE,
    HTTP_TOO_MANY_REDIRECTS,
    HTTP_UNSUPPORTED,
)
from .url_utils import URLValidationError, normalize_url

REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "metadata.azure.com",
        "metadata.oraclecloud.com",
    }
)
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


class SSRFBlockedError(ValueError):
    pass


@dataclass
class FetchResult:
    url: str
    final_url: str | None = None
    status_code: int | None = None
    method: str | None = None
    redirect_chain: list[dict[str, Any]] = field(default_factory=list)
    redirect_hops: int = 0
    response_time_ms: int | None = None
    content_type: str | None = None
    content_length: int | None = None
    body: bytes | None = None
    headers: dict[str, str] = field(default_factory=dict)
    error_category: str | None = None
    error_message: str | None = None
    peer_ip: str | None = None
    too_large: bool = False

    @property
    def has_response(self) -> bool:
        return self.status_code is not None

    @property
    def is_html(self) -> bool:
        return (self.content_type or "").lower() in {
            "text/html",
            "application/xhtml+xml",
        }

    @property
    def is_redirect(self) -> bool:
        return self.status_code in REDIRECT_CODES

    @property
    def is_success(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300

    def text(self) -> str:
        if not self.body:
            return ""
        content_type = (self.headers.get("content-type") or "").lower()
        charset = "utf-8"
        if "charset=" in content_type:
            charset = content_type.split("charset=", 1)[1].split(";", 1)[0].strip() or "utf-8"
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "final_url": self.final_url,
            "status_code": self.status_code,
            "method": self.method,
            "redirect_chain": self.redirect_chain,
            "redirect_hops": self.redirect_hops,
            "response_time_ms": self.response_time_ms,
            "content_type": self.content_type,
            "content_length": self.content_length,
            "error_category": self.error_category,
            "error_message": self.error_message,
        }


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    if any(ip in network for network in _BLOCKED_NETWORKS if ip.version == network.version):
        return False
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def resolve_and_validate(
    url: str, settings: Settings, *, allow_private: bool | None = None
) -> tuple[str, list[str]]:
    """Normalize and validate a URL, returning (normalized_url, resolved IPs)."""
    try:
        normalized = normalize_url(url)
    except URLValidationError as exc:
        raise SSRFBlockedError(f"Invalid URL: {exc}") from exc
    parts = urlsplit(normalized)
    host = (parts.hostname or "").lower()
    if not host:
        raise SSRFBlockedError("URL has no hostname")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost"):
        raise SSRFBlockedError("Localhost and metadata hostnames are blocked")

    private_allowed = (
        settings.ssrf_allow_private_networks if allow_private is None else allow_private
    )
    explicitly_allowed = host in settings.ssrf_allowed_host_set
    if private_allowed or explicitly_allowed:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                host, parts.port or (443 if parts.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise SSRFBlockedError(f"DNS resolution failed: {exc}") from exc
        return normalized, sorted({info[4][0] for info in infos})

    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed: {exc}") from exc
    if not infos:
        raise SSRFBlockedError("Hostname did not resolve")

    addresses: list[str] = []
    for info in infos:
        raw_ip = info[4][0]
        addresses.append(raw_ip)
        try:
            ip = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise SSRFBlockedError(f"Invalid resolved address: {raw_ip}") from exc
        if not _ip_is_public(ip):
            raise SSRFBlockedError(
                f"Destination resolves to a private, loopback, link-local, "
                f"multicast or reserved address ({raw_ip})"
            )
    return normalized, sorted(set(addresses))


def validate_url_syntax(url: str) -> str:
    """Cheap syntax-only validation for imports (no DNS request)."""
    return normalize_url(url)


def _peer_address(response: httpx.Response) -> str | None:
    try:
        stream = response.extensions.get("network_stream")
        if stream is None:
            return None
        addr = stream.get_extra_info("server_addr")
        if isinstance(addr, tuple) and addr:
            return str(addr[0])
        if addr:
            return str(addr)
    except Exception:  # noqa: BLE001 - optional transport detail
        return None
    return None


def _check_peer(peer: str | None, settings: Settings) -> None:
    if not peer or settings.ssrf_allow_private_networks:
        return
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return
    if not _ip_is_public(ip):
        raise SSRFBlockedError(f"Connected peer resolved to blocked address ({peer})")


def _classify_exception(exc: BaseException) -> tuple[str, str]:
    text = f"{type(exc).__name__}: {exc}"
    lowered = text.lower()
    cause = exc.__cause__ or exc.__context__
    cause_text = f"{type(cause).__name__}: {cause}".lower() if cause else ""
    combined = lowered + " " + cause_text
    if isinstance(exc, (asyncio.TimeoutError, httpx.TimeoutException)):
        return HTTP_TIMEOUT, "Request timed out"
    if isinstance(exc, ssl.SSLError) or "ssl" in combined or "certificate" in combined:
        return HTTP_TLS, f"TLS/SSL error: {text}"
    if "connection refused" in combined or "actively refused" in combined:
        return HTTP_CONNECTION, f"Connection refused: {text}"
    if (
        isinstance(exc, socket.gaierror)
        or "name or service not known" in combined
        or "getaddrinfo" in combined
        or "nodename nor servname" in combined
        or "no such host" in combined
        or "temporary failure in name resolution" in combined
    ):
        return HTTP_DNS, f"DNS resolution failed: {text}"
    if isinstance(exc, httpx.InvalidURL) or "invalid url" in combined:
        return HTTP_INVALID, f"Invalid URL: {text}"
    if isinstance(exc, SSRFBlockedError) or "ssrfblocked" in combined:
        return HTTP_SSRF, str(exc)
    if isinstance(exc, httpx.ConnectError) or isinstance(exc, OSError):
        return HTTP_CONNECTION, f"Connection error: {text}"
    return HTTP_ERROR, text


def _timeout(settings: Settings, override: float | None = None) -> httpx.Timeout:
    total = override if override is not None else settings.http_timeout_seconds
    return httpx.Timeout(
        total,
        connect=min(settings.http_connect_timeout_seconds, total),
        read=total,
        write=min(settings.http_connect_timeout_seconds, total),
        pool=min(settings.http_connect_timeout_seconds, total),
    )


def _headers(settings: Settings, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": settings.user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
        "Cache-Control": "no-cache",
    }
    if extra:
        headers.update({k: v for k, v in extra.items() if v})
    return headers


async def safe_fetch(
    url: str,
    *,
    settings: Settings,
    method: str = "GET",
    want_body: bool = False,
    max_bytes: int | None = None,
    timeout: float | None = None,
    follow_redirects: bool = True,
    allow_private: bool | None = None,
    extra_headers: dict[str, str] | None = None,
    content_types: set[str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> FetchResult:
    """Fetch a URL with SSRF protection, manual redirects and size limits."""
    limit = max_bytes if max_bytes is not None else settings.http_max_download_bytes
    started = time.perf_counter()
    result = FetchResult(url=url, method=method.upper())
    visited: set[str] = set()

    own_client = client is None
    if settings.http_verify_tls:
        verify = ssl.create_default_context(cafile=certifi.where()) if certifi else ssl.create_default_context()
    else:
        verify = False
    client = client or httpx.AsyncClient(
        verify=verify,
        timeout=_timeout(settings, timeout),
        headers=_headers(settings),
        trust_env=False,
        limits=httpx.Limits(
            max_connections=settings.http_max_concurrency * 2,
            max_keepalive_connections=settings.http_max_concurrency,
        ),
    )
    try:
        current = url
        for hop in range(settings.http_max_redirects + 1):
            try:
                current, addresses = await resolve_and_validate(
                    current, settings, allow_private=allow_private
                )
            except SSRFBlockedError as exc:
                message = str(exc)
                result.error_category = (
                    HTTP_DNS if "dns" in message.lower() else HTTP_SSRF
                )
                result.error_message = message
                result.response_time_ms = int((time.perf_counter() - started) * 1000)
                return result

            if current in visited:
                result.error_category = HTTP_TOO_MANY_REDIRECTS
                result.error_message = "Redirect loop detected"
                result.final_url = current
                result.response_time_ms = int((time.perf_counter() - started) * 1000)
                return result
            visited.add(current)

            request_headers = _headers(settings, extra_headers)
            request_headers["Host"] = urlsplit(current).netloc
            try:
                request = client.build_request(
                    result.method or method.upper(), current, headers=request_headers
                )
                response = await asyncio.wait_for(
                    client.send(request, stream=True, follow_redirects=False),
                    timeout=timeout or settings.http_timeout_seconds,
                )
            except asyncio.CancelledError:
                raise
            except (Exception, asyncio.TimeoutError) as exc:  # noqa: BLE001
                category, message = _classify_exception(exc)
                result.error_category = category
                result.error_message = message
                result.response_time_ms = int((time.perf_counter() - started) * 1000)
                return result

            try:
                peer = _peer_address(response)
                result.peer_ip = peer
                try:
                    _check_peer(peer, settings)
                except SSRFBlockedError as exc:
                    result.error_category = HTTP_SSRF
                    result.error_message = str(exc)
                    result.status_code = response.status_code
                    result.final_url = str(response.url)
                    result.response_time_ms = int(
                        (time.perf_counter() - started) * 1000
                    )
                    return result

                content_type = (
                    (response.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                )
                location = response.headers.get("location")
                resolved_location: str | None = None
                if location:
                    try:
                        resolved_location = normalize_url(location, base=current)
                    except URLValidationError:
                        resolved_location = None
                hop_data: dict[str, Any] = {
                    "url": current,
                    "status": response.status_code,
                    "location": resolved_location,
                }
                result.redirect_chain.append(hop_data)
                result.redirect_hops = max(0, len(result.redirect_chain) - 1)

                if response.status_code in REDIRECT_CODES and follow_redirects:
                    if not location:
                        result.status_code = response.status_code
                        result.final_url = current
                        result.content_type = content_type
                        result.error_message = "Redirect response without Location header"
                        result.response_time_ms = int(
                            (time.perf_counter() - started) * 1000
                        )
                        return result
                    try:
                        next_url = normalize_url(location, base=current)
                    except URLValidationError as exc:
                        result.error_category = HTTP_INVALID
                        result.error_message = f"Invalid redirect target: {exc}"
                        result.response_time_ms = int(
                            (time.perf_counter() - started) * 1000
                        )
                        return result
                    if next_url in visited or hop >= settings.http_max_redirects - 1:
                        result.status_code = response.status_code
                        result.final_url = current
                        result.error_category = HTTP_TOO_MANY_REDIRECTS
                        result.error_message = (
                            "Redirect loop or redirect limit reached"
                        )
                        result.response_time_ms = int(
                            (time.perf_counter() - started) * 1000
                        )
                        return result
                    current = next_url
                    continue

                result.status_code = response.status_code
                result.final_url = str(response.url)
                result.content_type = content_type or None
                result.headers = {
                    k.lower(): v for k, v in response.headers.items()
                }
                declared = response.headers.get("content-length")
                if declared and declared.isdigit():
                    result.content_length = int(declared)

                if want_body and result.method != "HEAD":
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > limit:
                            result.too_large = True
                            result.error_category = HTTP_TOO_LARGE
                            result.error_message = (
                                f"Response exceeded the {limit} byte download limit"
                            )
                            result.body = None
                            result.content_length = len(body)
                            break
                    if not result.too_large:
                        result.body = bytes(body)
                        if result.content_length is None:
                            result.content_length = len(body)
                elif result.content_length is None and response.status_code < 300:
                    # HEAD may omit content-length; do not download a body unless asked.
                    pass

                if (
                    content_types is not None
                    and content_type
                    and content_type.split(";", 1)[0].strip() not in content_types
                ):
                    result.error_category = HTTP_UNSUPPORTED
                    result.error_message = (
                        f"Unsupported content type: {content_type or 'unknown'}"
                    )

                result.response_time_ms = int((time.perf_counter() - started) * 1000)
                return result
            finally:
                await response.aclose()

        result.error_category = HTTP_TOO_MANY_REDIRECTS
        result.error_message = "Redirect limit reached"
        result.response_time_ms = int((time.perf_counter() - started) * 1000)
        return result
    finally:
        if own_client:
            await client.aclose()


async def safe_check(
    url: str,
    *,
    settings: Settings,
    allow_private: bool | None = None,
    timeout: float | None = None,
    prefer_head: bool | None = None,
) -> FetchResult:
    """Check a URL for status/redirects, falling back from HEAD to GET."""
    use_head = settings.http_prefer_head if prefer_head is None else prefer_head
    if use_head:
        head = await safe_fetch(
            url,
            settings=settings,
            method="HEAD",
            want_body=False,
            allow_private=allow_private,
            timeout=timeout,
        )
        retry_codes = {400, 403, 405, 406, 501}
        if head.error_category and head.error_category not in {HTTP_SSRF, HTTP_INVALID}:
            retry = True
        else:
            retry = head.status_code in retry_codes
        if not retry:
            return head
    return await safe_fetch(
        url,
        settings=settings,
        method="GET",
        want_body=False,
        allow_private=allow_private,
        timeout=timeout,
    )


class DomainRateLimiter:
    """Small in-process polite rate limiter, one slot per hostname."""

    def __init__(self, delay_seconds: float) -> None:
        self.delay = max(0.0, delay_seconds)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._last: dict[str, float] = defaultdict(float)

    async def wait(self, url: str) -> None:
        if self.delay <= 0:
            return
        host = (urlsplit(url).hostname or "").lower()
        lock = self._locks[host]
        async with lock:
            now = asyncio.get_running_loop().time()
            wait_for = self._last[host] + self.delay - now
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last[host] = asyncio.get_running_loop().time()
