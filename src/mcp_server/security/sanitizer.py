"""Sensitive data and secret anonymization helpers for outgoing tool payloads."""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "private_key",
    "client_secret",
    "auth_token",
)

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_DB_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:/\s]+:)[^@\s]+(@)")
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_OPENAI_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9]{20,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def sanitize_text(value: str) -> str:
    """Redact credentials, tokens, and SSNs from free-form text."""
    redacted = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", value)
    redacted = _DB_CRED_RE.sub(r"\1[REDACTED_PASSWORD]\2", redacted)
    redacted = _AWS_KEY_RE.sub("[REDACTED_AWS_KEY]", redacted)
    redacted = _OPENAI_KEY_RE.sub("[REDACTED_API_KEY]", redacted)
    redacted = _SSN_RE.sub("[REDACTED_SSN]", redacted)
    return redacted


def _is_sensitive_key(key: str) -> bool:
    """Return True if a field/column name indicates secret credential material."""
    normalized = key.strip().lower()
    return any(marker in normalized for marker in SENSITIVE_KEY_MARKERS)


def sanitize_payload(payload: Any) -> Any:
    """Recursively sanitize dicts, lists, and strings before returning to an LLM client."""
    if isinstance(payload, str):
        return sanitize_text(payload)
    if isinstance(payload, list):
        return [sanitize_payload(item) for item in payload]
    if isinstance(payload, dict):
        sanitized: dict[str, Any] = {}
        for key, value in payload.items():
            key_str = str(key)
            if _is_sensitive_key(key_str) and value is not None:
                sanitized[key_str] = "[REDACTED]"
            else:
                sanitized[key_str] = sanitize_payload(value)
        return sanitized
    return payload
