"""Referring-domain and backlink metrics.

A *referring domain* is the domain that hosts the backlink, i.e. the host of the
source URL. Subdomains are grouped under their registrable root by default so
``blog.example.com`` and ``example.com`` count once.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlsplit

from .url_utils import URLValidationError, comparison_key, normalize_url

# Common second-level public suffixes. This is deliberately a small embedded
# list rather than a network dependency; it covers the markets this tool serves.
MULTI_PART_SUFFIXES: frozenset[str] = frozenset(
    {
        "ac.in",
        "ac.uk",
        "co.id",
        "co.in",
        "co.jp",
        "co.ke",
        "co.kr",
        "co.nz",
        "co.th",
        "co.uk",
        "co.za",
        "com.ar",
        "com.au",
        "com.bd",
        "com.br",
        "com.cn",
        "com.eg",
        "com.hk",
        "com.mx",
        "com.my",
        "com.ph",
        "com.pk",
        "com.sa",
        "com.sg",
        "com.tr",
        "com.tw",
        "com.vn",
        "edu.au",
        "gov.uk",
        "net.au",
        "net.in",
        "net.nz",
        "org.au",
        "org.in",
        "org.uk",
        "org.za",
    }
)


def hosting_host(value: str | None) -> str:
    """Return the lower-case hostname of a URL, or an empty string."""
    if not value:
        return ""
    try:
        parts = urlsplit(normalize_url(value))
    except (URLValidationError, ValueError):
        try:
            parts = urlsplit(str(value))
        except ValueError:
            return ""
    return (parts.hostname or "").rstrip(".").lower()


def registrable_domain(value: str | None) -> str:
    """Return the registrable root domain for a URL or hostname."""
    host = hosting_host(value)
    if not host:
        return ""
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return host
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    suffix = ".".join(labels[-2:])
    if suffix in MULTI_PART_SUFFIXES:
        return ".".join(labels[-3:])
    return suffix


def domain_for_url(value: str | None) -> str | None:
    return registrable_domain(value) or None


def _source_key(value: str) -> str:
    try:
        return comparison_key(value)
    except URLValidationError:
        return (value or "").strip().rstrip("/").casefold()


def _value(item, name: str):
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def placement_metrics(placements: Iterable) -> dict[str, int]:
    """Count distinct referring domains, source pages and target pages."""
    domains: set[str] = set()
    sources: set[str] = set()
    targets: set[str] = set()
    for placement in placements:
        source = _value(placement, "source_page_url")
        target = _value(placement, "target_url")
        if source:
            domain = registrable_domain(source)
            if domain:
                domains.add(domain)
            sources.add(_source_key(source))
        if target:
            targets.add(_source_key(target))
    return {
        "referring_domains": len(domains),
        "source_pages": len(sources),
        "target_pages": len(targets),
    }


def referring_domains(placements: Iterable) -> list[str]:
    return sorted(
        {
            registrable_domain(_value(placement, "source_page_url"))
            for placement in placements
            if _value(placement, "source_page_url")
        }
        - {""}
    )
