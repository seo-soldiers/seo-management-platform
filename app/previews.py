"""Temporary, server-side preview storage.

Previews never touch business tables. A small JSON document is written under the
upload directory and referenced by a random token stored in the signed session.
That keeps the session cookie small even for large imports and lets the admin
walk away and come back to the same preview.
"""

from __future__ import annotations

import json
import secrets
import shutil
from pathlib import Path
from typing import Any

from fastapi import Request

from .config import get_settings

SESSION_KEYS = {
    "submission": "preview_submission_token",
    "pages_import": "preview_pages_import_token",
    "pages_submission": "preview_pages_submission_token",
}


def _preview_dir() -> Path:
    path = Path(get_settings().upload_dir) / "previews"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path_for(token: str) -> Path:
    safe = "".join(ch for ch in token if ch.isalnum() or ch in "-_")
    return _preview_dir() / f"{safe}.json"


def store(request: Request, kind: str, payload: dict[str, Any]) -> str:
    previous = request.session.get(SESSION_KEYS[kind])
    if previous:
        _path_for(str(previous)).unlink(missing_ok=True)
    token = secrets.token_urlsafe(24)
    document = {"kind": kind, "payload": payload}
    _path_for(token).write_text(
        json.dumps(document, default=str, ensure_ascii=False), encoding="utf-8"
    )
    request.session[SESSION_KEYS[kind]] = token
    return token


def load(request: Request, kind: str) -> dict[str, Any] | None:
    token = request.session.get(SESSION_KEYS.get(kind, ""))
    if not token:
        return None
    path = _path_for(str(token))
    if not path.exists():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if document.get("kind") != kind:
        return None
    return document.get("payload") or {}


def clear(request: Request, kind: str) -> None:
    token = request.session.pop(SESSION_KEYS.get(kind, ""), None)
    if token:
        _path_for(str(token)).unlink(missing_ok=True)


def discard_file(path_value: str | None) -> None:
    """Delete a stored upload only when it is inside our upload directory."""
    if not path_value:
        return
    try:
        candidate = Path(path_value).resolve()
        root = Path(get_settings().upload_dir).resolve()
    except (OSError, ValueError):
        return
    if candidate == root or root in candidate.parents:
        try:
            if candidate.is_dir():
                shutil.rmtree(candidate)
            else:
                candidate.unlink(missing_ok=True)
        except OSError:
            pass
