"""Shared status vocabularies and helpers.

The vocabulary deliberately separates confirmed problems, successful checks,
pending checks and inconclusive results so that inaccessible pages are never
reported as confirmed missing backlinks.
"""

from __future__ import annotations

# Backlink verification statuses ------------------------------------------------
NEEDS_SOURCE_URL = "Needs Source URL"
PENDING_VERIFICATION = "Pending Verification"
LINK_FOUND = "Link Found"
LINK_MISSING = "Link Missing"
WRONG_DESTINATION = "Wrong Destination"
WRONG_DESTINATION_UNRELATED = "Wrong Destination (Unrelated)"
ANCHOR_TEXT_MISMATCH = "Anchor Text Mismatch"
NOFOLLOW = "Nofollow"
SPONSORED = "Sponsored"
UGC = "UGC"
SOURCE_PAGE_REDIRECT = "Source Page Redirect"
SOURCE_PAGE_404 = "Source Page 404"
SOURCE_PAGE_410 = "Source Page 410"
SOURCE_PAGE_SERVER_ERROR = "Source Page Server Error"
TARGET_PAGE_ERROR = "Target Page Error"
TIMEOUT = "Timeout"
ACCESS_BLOCKED = "Access Blocked"
PARSING_ERROR = "Parsing Error"
VERIFICATION_INCONCLUSIVE = "Verification Inconclusive"
DNS_FAILURE = "DNS Failure"
TLS_ERROR = "TLS/SSL Error"
CONNECTION_ERROR = "Connection Error"
INVALID_URL = "Invalid URL"
SSRF_BLOCKED = "Blocked by SSRF Protection"
UNSUPPORTED_CONTENT = "Unsupported Content Type"
RESPONSE_TOO_LARGE = "Response Too Large"

PLACEMENT_STATUSES: tuple[str, ...] = (
    NEEDS_SOURCE_URL,
    PENDING_VERIFICATION,
    LINK_FOUND,
    NOFOLLOW,
    SPONSORED,
    UGC,
    ANCHOR_TEXT_MISMATCH,
    WRONG_DESTINATION,
    WRONG_DESTINATION_UNRELATED,
    LINK_MISSING,
    SOURCE_PAGE_REDIRECT,
    SOURCE_PAGE_404,
    SOURCE_PAGE_410,
    SOURCE_PAGE_SERVER_ERROR,
    TARGET_PAGE_ERROR,
    TIMEOUT,
    ACCESS_BLOCKED,
    PARSING_ERROR,
    VERIFICATION_INCONCLUSIVE,
    DNS_FAILURE,
    TLS_ERROR,
    CONNECTION_ERROR,
    INVALID_URL,
    SSRF_BLOCKED,
    UNSUPPORTED_CONTENT,
    RESPONSE_TOO_LARGE,
)

VERIFIED_STATUSES: frozenset[str] = frozenset(
    {LINK_FOUND, NOFOLLOW, SPONSORED, UGC}
)
MISSING_STATUSES: frozenset[str] = frozenset({LINK_MISSING})
PENDING_STATUSES: frozenset[str] = frozenset(
    {NEEDS_SOURCE_URL, PENDING_VERIFICATION}
)
CONFIRMED_PROBLEM_STATUSES: frozenset[str] = frozenset(
    {
        LINK_MISSING,
        WRONG_DESTINATION,
        WRONG_DESTINATION_UNRELATED,
        ANCHOR_TEXT_MISMATCH,
        SOURCE_PAGE_404,
        SOURCE_PAGE_410,
        SOURCE_PAGE_SERVER_ERROR,
        TARGET_PAGE_ERROR,
    }
)
INCONCLUSIVE_STATUSES: frozenset[str] = frozenset(
    {
        TIMEOUT,
        ACCESS_BLOCKED,
        PARSING_ERROR,
        VERIFICATION_INCONCLUSIVE,
        DNS_FAILURE,
        TLS_ERROR,
        CONNECTION_ERROR,
        INVALID_URL,
        SSRF_BLOCKED,
        UNSUPPORTED_CONTENT,
        RESPONSE_TOO_LARGE,
        SOURCE_PAGE_REDIRECT,
    }
)
ATTENTION_STATUSES: frozenset[str] = frozenset(
    set(CONFIRMED_PROBLEM_STATUSES)
    | set(INCONCLUSIVE_STATUSES)
    | {NOFOLLOW, SPONSORED, UGC}
)


def status_category(status: str | None) -> str:
    """Return a UI category: success, pending, problem, attention, inconclusive."""
    if status in VERIFIED_STATUSES:
        return "success"
    if status in MISSING_STATUSES:
        return "problem"
    if status in CONFIRMED_PROBLEM_STATUSES:
        return "problem"
    if status in PENDING_STATUSES:
        return "pending"
    if status in INCONCLUSIVE_STATUSES:
        return "inconclusive"
    if status in ATTENTION_STATUSES:
        return "attention"
    return "unknown"


# HTTP result categories ---------------------------------------------------------
HTTP_SUCCESS = "success"
HTTP_REDIRECT = "redirect"
HTTP_CLIENT_ERROR = "client_error"
HTTP_SERVER_ERROR = "server_error"
HTTP_ACCESS_RESTRICTED = "access_restricted"
HTTP_TIMEOUT = "timeout"
HTTP_DNS = "dns_failure"
HTTP_TLS = "tls_error"
HTTP_CONNECTION = "connection_error"
HTTP_INVALID = "invalid_url"
HTTP_SSRF = "ssrf_blocked"
HTTP_TOO_LARGE = "response_too_large"
HTTP_TOO_MANY_REDIRECTS = "too_many_redirects"
HTTP_UNSUPPORTED = "unsupported_content_type"
HTTP_ERROR = "other_error"

HTTP_ERROR_LABELS: dict[str, str] = {
    HTTP_TIMEOUT: "Timeout",
    HTTP_DNS: "DNS failure",
    HTTP_TLS: "TLS/SSL failure",
    HTTP_CONNECTION: "Connection failure",
    HTTP_INVALID: "Invalid URL",
    HTTP_SSRF: "Blocked by SSRF protection",
    HTTP_TOO_LARGE: "Response too large",
    HTTP_TOO_MANY_REDIRECTS: "Too many redirects",
    HTTP_UNSUPPORTED: "Unsupported content type",
    HTTP_ERROR: "Other connection failure",
    HTTP_ACCESS_RESTRICTED: "Access restricted (not confirmed broken)",
}

ACCESS_RESTRICTED_CODES = frozenset({401, 403, 429})


def http_category(status: int | None, error_category: str | None) -> str:
    if status is not None:
        if 200 <= status < 300:
            return HTTP_SUCCESS
        if 300 <= status < 400:
            return HTTP_REDIRECT
        if status in ACCESS_RESTRICTED_CODES:
            return HTTP_ACCESS_RESTRICTED
        if 400 <= status < 500:
            return HTTP_CLIENT_ERROR
        if 500 <= status < 600:
            return HTTP_SERVER_ERROR
        return HTTP_ERROR
    if error_category in HTTP_ERROR_LABELS:
        return error_category
    return HTTP_ERROR


def is_confirmed_broken(status: int | None, error_category: str | None) -> bool:
    """403/429 and transport errors are not counted as confirmed broken."""
    if status is None:
        return False
    if status in ACCESS_RESTRICTED_CODES:
        return False
    return status >= 400


# Change types -------------------------------------------------------------------
CHANGE_NEW = "new"
CHANGE_UNCHANGED = "unchanged"
CHANGE_STATUS_CHANGED = "status_changed"
CHANGE_NEWLY_FOUND = "link_newly_found"
CHANGE_NEWLY_MISSING = "link_newly_missing"
CHANGE_RECOVERED = "previously_inaccessible_recovered"
CHANGE_ANCHOR_CHANGED = "anchor_text_changed"
CHANGE_REL_CHANGED = "rel_attributes_changed"
CHANGE_TARGET_STATUS = "target_status_changed"
CHANGE_SOURCE_STATUS = "source_status_changed"
CHANGE_REDIRECT_CHAIN = "redirect_chain_changed"

RUN_STATUSES = ("pending", "running", "completed", "completed_with_errors", "failed", "cancelled")
ACTIVE_RUN_STATUSES = ("pending", "running")

# Link-impact scorecard ----------------------------------------------------------
ANCHOR_TYPES: tuple[str, ...] = (
    "exact",
    "partial",
    "brand",
    "naked_url",
    "generic",
    "other",
    "unknown",
)
ANCHOR_TYPE_LABELS: dict[str, str] = {
    "exact": "Exact match",
    "partial": "Partial match",
    "brand": "Brand",
    "naked_url": "Naked URL",
    "generic": "Generic",
    "other": "Other",
    "unknown": "Unknown",
}

INDEX_STATUSES: tuple[str, ...] = ("unknown", "indexed", "not_indexed", "inconclusive")
INDEX_STATUS_LABELS: dict[str, str] = {
    "unknown": "Not checked",
    "indexed": "Indexed",
    "not_indexed": "Not indexed",
    "inconclusive": "Inconclusive",
}

GSC_LINK_STATUSES: tuple[str, ...] = (
    "unknown",
    "appears",
    "absent",
    "not_applicable",
)
GSC_LINK_STATUS_LABELS: dict[str, str] = {
    "unknown": "Not checked",
    "appears": "Appears in GSC Links",
    "absent": "Absent from GSC Links",
    "not_applicable": "Not applicable",
}

LINK_IMPACT_VERDICTS: tuple[str, ...] = ("keep", "watch", "kill", "pending", "not_live")
