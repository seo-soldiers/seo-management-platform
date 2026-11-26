"""Lightweight multilingual-ish text matching for list filters.

The application runs on SQLite. Instead of requiring an external search service
we register a small deterministic SQL function and use it from SQLAlchemy. This
keeps prefix, related-word and typo matching consistent on every screen while
remaining a normal SQL query (so pagination and select-all stay correct).

The same token matcher is exposed as :func:`matches` for in-memory lists such as
Trash and scan history.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.orm import Session

TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "the",
    "to",
    "was",
    "with",
}

# Related words are deliberately small and domain specific. They are expanded
# in both directions at match time (for example "seo" finds "search engine
# optimization" and "adwords" finds "google ads").
SYNONYMS: dict[str, tuple[str, ...]] = {
    "seo": ("search engine optimization", "search engine optimisation", "organic search"),
    "search": ("seo", "query", "find"),
    "optimization": ("optimisation", "seo"),
    "optimisation": ("optimization", "seo"),
    "ads": ("advertising", "adwords", "ppc", "google ads", "paid search"),
    "ad": ("advertising", "advert", "advertisement"),
    "advertising": ("ads", "adwords", "ppc", "google ads"),
    "adwords": ("google ads", "advertising", "ppc"),
    "ppc": ("pay per click", "google ads", "advertising"),
    "backlink": ("back link", "inbound link", "link building", "link"),
    "backlinks": ("backlink", "back link", "inbound link", "link building"),
    "link": ("backlink", "hyperlink", "url"),
    "links": ("link", "backlinks", "urls"),
    "publisher": ("user", "vendor", "partner", "writer", "submitter"),
    "user": ("publisher", "account", "member"),
    "payment": ("payout", "invoice", "paid", "due"),
    "payments": ("payment", "payout", "payouts", "invoices"),
    "payout": ("payment", "invoice", "paid"),
    "payouts": ("payout", "payment", "payments"),
    "invoice": ("payment", "payout", "bill"),
    "deadline": ("due", "due date", "overdue"),
    "due": ("deadline", "unpaid", "pending"),
    "recrawl": ("recheck", "rescan", "scan"),
    "recheck": ("recrawl", "rescan", "review"),
    "coverage": ("targets", "approved", "links"),
    "project": ("campaign", "site", "website"),
    "website": ("site", "domain", "project"),
    "domain": ("website", "site", "host"),
    "keyword": ("anchor", "term", "query"),
    "anchor": ("keyword", "link text"),
    "trash": ("deleted", "removed", "bin"),
    "import": ("upload", "workbook", "sheet"),
    "imports": ("import", "uploads", "workbooks"),
    "submission": ("upload", "entry", "claim"),
    "submissions": ("submission", "uploads", "entries"),
    "draft": ("pending", "unsubmitted", "planned"),
    "approved": ("accepted", "live", "paid"),
    "pending": ("waiting", "review", "draft"),
    "returned": ("rejected", "correction", "needs correction"),
    "paid": ("payment", "settled", "complete"),
    "failed": ("error", "broken", "unavailable"),
    "redirect": ("301", "302", "moved"),
    "http": ("status", "response", "code"),
}

# Common transpositions/typos that a similarity ratio alone can miss on short
# words. The matcher also uses SequenceMatcher for everything else.
TYPO_HINTS = {
    "gogle": "google",
    "googel": "google",
    "goolge": "google",
    "adwords": "adwords",
    "publiser": "publisher",
    "publisherr": "publisher",
    "submision": "submission",
    "submisson": "submission",
    "paymnt": "payment",
    "payement": "payment",
    "recrawll": "recrawl",
    "backlnk": "backlink",
    "backlnks": "backlinks",
    "keywrod": "keyword",
    "keywrd": "keyword",
    "websie": "website",
    "websit": "website",
    "projet": "project",
    "projct": "project",
}


def normalize(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return text.casefold()


def tokens(value: Any) -> list[str]:
    return TOKEN_RE.findall(normalize(value))


def query_tokens(value: str | None) -> list[str]:
    found = tokens(value)
    meaningful = [token for token in found if token not in STOPWORDS]
    if meaningful:
        return list(dict.fromkeys(meaningful))
    # A query containing only stop words is unusual but should not silently
    # return everything.
    return list(dict.fromkeys(found))


def _similar(left: str, right: str) -> bool:
    if left == right:
        return True
    if min(len(left), len(right)) < 4:
        return False
    # One inserted/deleted character is a plausible typo; two or more usually
    # means a different word ("carpet" must not match "care").
    if abs(len(left) - len(right)) > 1:
        return False
    return SequenceMatcher(None, left, right).ratio() >= 0.80


def _variant_matches(candidate: str, hay_tokens: list[str], hay_text: str) -> bool:
    candidate = normalize(candidate).strip()
    if not candidate:
        return False
    if " " in candidate:
        if candidate in hay_text:
            return True
        parts = tokens(candidate)
        return bool(parts) and all(
            any(_similar(part, hay) or hay.startswith(part) for hay in hay_tokens)
            for part in parts
        )
    hints = [candidate]
    hint = TYPO_HINTS.get(candidate)
    if hint:
        hints.append(hint)
    for term in hints:
        for hay in hay_tokens:
            if hay == term or hay.startswith(term):
                return True
            if len(term) >= 4 and term in hay:
                return True
            if _similar(term, hay):
                return True
    return False


def candidate_terms(token: str) -> list[str]:
    """Plural/singular, synonym and related-word variants for one token.

    Shared by the in-memory matcher and the PostgreSQL fallback so both keep
    the same related-word behaviour.
    """

    token = normalize(token).strip()
    if not token:
        return []
    candidates: list[str] = [token]
    candidates.extend(SYNONYMS.get(token, ()))
    for key, values in SYNONYMS.items():
        if token in values:
            candidates.append(key)
    if token.endswith("s") and len(token) > 3:
        candidates.append(token[:-1])
    else:
        candidates.append(token + "s")

    found: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        candidate = normalize(candidate).strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            found.append(candidate)
    return found


def token_matches(haystack: Any, token: str) -> bool:
    """Return whether one query token matches a field.

    Matching order: exact, prefix, substring, name-aware typo similarity and a
    few common spelling hints. Related words are expanded from both sides.
    """

    token = normalize(token).strip()
    if not token:
        return False
    hay_text = " ".join(tokens(haystack))
    if not hay_text:
        return False
    hay_tokens = hay_text.split()

    for candidate in candidate_terms(token):
        if _variant_matches(candidate, hay_tokens, hay_text):
            return True
    return False


def matches(query: str | None, *values: Any) -> bool:
    """In-memory equivalent used by Python-built list rows."""

    needles = query_tokens(query)
    if not needles:
        return True
    haystack = " ".join(str(value or "") for value in values)
    return all(token_matches(haystack, needle) for needle in needles)


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def text_clause(db: Session, query: str | None, columns: Iterable[Any]):
    """Build an SQL clause matching every meaningful query token.

    Each token may match any supplied column. This lets a search such as
    ``john seo`` find the publisher name in one column and the keyword in
    another, while still requiring both words to be present.
    """

    needles = query_tokens(query)
    if not needles:
        return None
    dialect = db.get_bind().dialect.name
    clauses = []
    for needle in needles:
        if dialect == "sqlite":
            clauses.append(
                or_(
                    *(
                        func.search_token_match(
                            func.coalesce(cast(column, String), ""), needle
                        )
                        for column in columns
                    )
                )
            )
        else:
            # PostgreSQL has no SequenceMatcher equivalent, but related words,
            # plurals and the common spelling hints can still be expanded so
            # production search keeps most of the SQLite behaviour.
            terms = candidate_terms(needle)
            clauses.append(
                or_(
                    *(
                        cast(column, String).ilike(f"%{_like_escape(term)}%")
                        for term in terms
                        for column in columns
                    )
                )
            )
    return and_(*clauses) if clauses else None
