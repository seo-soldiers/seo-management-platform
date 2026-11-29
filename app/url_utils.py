"""URL parsing, normalization and matching helpers.

Normalization is deliberately conservative: path case, path segments and query
strings are preserved because they can identify different pages. Only the
scheme/host case, default ports, fragments (for matching) and accidental
whitespace are normalized.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

_WHITESPACE_RE = re.compile(r"\s+")
_ZERO_WIDTH_RE = re.compile("[\u200b\u200c\u200d\ufeff]")
_UNRESERVED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)
_SAFE_PATH = "/%:@!$&'()*+,;=-._~"
_SAFE_QUERY = "/?%:@!$&'()*+,;=-._~[]"


class URLValidationError(ValueError):
    """Raised when a value is not a usable public HTTP(S) URL."""


def clean_text(value: object | None) -> str:
    if value is None:
        return ""
    return _ZERO_WIDTH_RE.sub("", str(value)).strip()


def normalize_whitespace(value: object | None) -> str:
    return _WHITESPACE_RE.sub(" ", html.unescape(clean_text(value))).strip()


def normalize_percent_encoding(value: str) -> str:
    """Decode only unreserved percent escapes and uppercase remaining escapes."""
    out: list[str] = []
    i = 0
    while i < len(value):
        char = value[i]
        if char == "%" and i + 2 < len(value) + 1:
            hex_part = value[i + 1 : i + 3]
            if len(hex_part) == 2 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                decoded = chr(int(hex_part, 16))
                if decoded in _UNRESERVED:
                    out.append(decoded)
                else:
                    out.append("%" + hex_part.upper())
                i += 3
                continue
        out.append(char)
        i += 1
    return "".join(out)


def normalize_url(
    raw: object | None,
    *,
    base: str | None = None,
    strip_fragment: bool = True,
    default_path: bool = True,
) -> str:
    """Return a normalized absolute HTTP(S) URL.

    Raises URLValidationError for unsupported schemes or malformed URLs.
    """
    value = normalize_whitespace(raw)
    if not value:
        raise URLValidationError("URL is empty")
    # Excel and HTML sometimes wrap URLs in quotes or angle brackets.
    if (value.startswith("<") and value.endswith(">")) or (
        value.startswith('"') and value.endswith('"')
    ):
        value = value[1:-1].strip()
    if not value:
        raise URLValidationError("URL is empty")

    if base:
        try:
            value = urljoin(base, value)
        except ValueError as exc:
            raise URLValidationError(f"Could not resolve relative URL: {exc}") from exc

    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise URLValidationError(f"Malformed URL: {exc}") from exc

    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise URLValidationError("URL must start with http:// or https://")
    if not parts.hostname:
        raise URLValidationError("URL has no hostname")
    if parts.username or parts.password:
        raise URLValidationError("URLs containing embedded credentials are not allowed")

    try:
        host = parts.hostname.rstrip(".").lower()
        host_ascii = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError) as exc:
        raise URLValidationError("Invalid hostname") from exc
    if not host_ascii or " " in host_ascii:
        raise URLValidationError("Invalid hostname")

    try:
        port = parts.port
    except ValueError as exc:
        raise URLValidationError("Invalid port") from exc
    if port is not None and not (1 <= port <= 65535):
        raise URLValidationError("Invalid port")

    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = host_ascii if port is None else f"{host_ascii}:{port}"

    path = parts.path or ("/" if default_path else "")
    # `%` is marked safe so existing percent escapes are preserved rather than
    # double-encoded. Spaces and non-ASCII characters are encoded once.
    path = quote(path, safe=_SAFE_PATH)
    if default_path and not path.startswith("/"):
        path = "/" + path
    query = quote(parts.query, safe=_SAFE_QUERY) if parts.query else ""

    fragment = "" if strip_fragment else parts.fragment
    return urlunsplit((scheme, netloc, path or "/", query, fragment))


def comparison_key(url: str, *, normalize_trailing_slash: bool = True) -> str:
    """Stable key used to compare two destinations."""
    normalized = normalize_url(url)
    parts = urlsplit(normalized)
    path = normalize_percent_encoding(parts.path or "/")
    if normalize_trailing_slash and path != "/":
        path = path.rstrip("/") or "/"
    query = normalize_percent_encoding(parts.query)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


@dataclass(frozen=True)
class MatchResult:
    matched: bool
    method: str
    reason: str


def destination_match(actual: str | None, expected: str | None) -> MatchResult:
    """Compare a discovered href with the expected target URL.

    Query strings are always compared; fragments never are. A `www.` host
    variation and a trailing-slash difference are accepted but explicitly
    recorded in ``method`` so evidence always says how a match was determined.
    """
    if not actual or not expected:
        return MatchResult(False, "none", "Missing destination URL")
    try:
        actual_norm = normalize_url(actual)
        expected_norm = normalize_url(expected)
    except URLValidationError as exc:
        return MatchResult(False, "invalid", str(exc))

    actual_parts = urlsplit(actual_norm)
    expected_parts = urlsplit(expected_norm)

    if actual_parts.scheme != expected_parts.scheme:
        return MatchResult(False, "scheme_mismatch", "Scheme differs")

    method_parts: list[str] = []
    actual_host = actual_parts.netloc.lower()
    expected_host = expected_parts.netloc.lower()
    if actual_host != expected_host:
        if actual_host.removeprefix("www.") == expected_host.removeprefix("www."):
            method_parts.append("www_variant")
        else:
            return MatchResult(False, "host_mismatch", "Hostname differs")

    actual_path = normalize_percent_encoding(actual_parts.path or "/")
    expected_path = normalize_percent_encoding(expected_parts.path or "/")
    if actual_path != expected_path:
        if actual_path.rstrip("/") == expected_path.rstrip("/"):
            method_parts.append("trailing_slash_normalized")
        else:
            return MatchResult(False, "path_mismatch", "Path differs")

    actual_query = normalize_percent_encoding(actual_parts.query)
    expected_query = normalize_percent_encoding(expected_parts.query)
    if actual_query != expected_query:
        return MatchResult(
            False,
            "query_mismatch",
            "Query string differs; query parameters are never removed silently",
        )

    if actual_norm == expected_norm:
        method = "exact"
        reason = "Destination matches exactly (fragment ignored)"
    else:
        method = "+".join(method_parts) if method_parts else "normalized"
        reason = "Destination matches after safe normalization: " + method
    return MatchResult(True, method, reason)


def anchor_match(
    actual: str | None, expected: str | None, mode: str = "strict"
) -> tuple[bool, str]:
    """Compare anchor text. Returns (matched, method).

    strict: exact text after whitespace normalization and HTML entity decoding.
    relaxed: additionally case-insensitive.
    """
    expected_text = normalize_whitespace(expected)
    actual_text = normalize_whitespace(actual)
    if not expected_text:
        return True, "no_expected_anchor"
    if not actual_text:
        return False, "empty_anchor"
    if actual_text == expected_text:
        return True, "exact_anchor"
    if mode == "relaxed" and actual_text.casefold() == expected_text.casefold():
        return True, "case_insensitive_anchor"
    if mode == "contains" and expected_text.casefold() in actual_text.casefold():
        return True, "keyword_in_anchor"
    return False, "anchor_mismatch"


def is_same_host(url: str, other: str) -> bool:
    return urlsplit(url).hostname == urlsplit(other).hostname


def host_in_scope(url: str, allowed_hosts: set[str], include_subdomains: bool) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    if host in allowed_hosts:
        return True
    if include_subdomains:
        return any(host.endswith("." + allowed) for allowed in allowed_hosts)
    return False


def safe_next_path(value: str | None, fallback: str = "/seo-reports/overview") -> str:
    """Only allow local absolute paths for post-login redirects."""
    if not value:
        return fallback
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return fallback
    if ":" in value.split("?", 1)[0]:
        return fallback
    return value
