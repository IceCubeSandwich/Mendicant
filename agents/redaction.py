"""Secret redaction for logs, UI text, reports and exports (FR-7.19).

Every operator-visible string that may transit untrusted or sensitive
content (tool output, imported documents, config, errors) passes through
redact(). Patterns cover the credential shapes Mendicant handles: API keys,
bearer tokens, passwords in DSNs and config dumps, AWS-style access keys,
and private key blocks. This is a last-line defense, not a policy check.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_PLACEHOLDER = "<redacted>"


def _kv_replacer(match: re.Match[str]) -> str:
    return f"{match.group(1)}{match.group(2)}{_PLACEHOLDER}"


def _auth_header_replacer(match: re.Match[str]) -> str:
    return f"{match.group(1)}{_PLACEHOLDER}"


#: (name, pattern, replacer). Replacers keep the key label so logs stay
#: debuggable without exposing the value.
_PATTERNS: list[tuple[str, re.Pattern[str], Any]] = [
    (
        "kv_credential",
        re.compile(
            r"(?i)(api[_-]?key|apikey|secret|token|password|passwd|pwd)(\s*[=:]\s*)([^\s,;]+)"
        ),
        _kv_replacer,
    ),
    ("bearer_token", re.compile(r"(?i)bearer\s+([A-Za-z0-9._\-+/=]{8,})"), f"Bearer {_PLACEHOLDER}"),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}"), _PLACEHOLDER),
    # Provider-style raw keys (OpenAI sk-…, Anthropic sk-ant-…, etc.)
    # appearing without a key= label, e.g. pasted into an agent name.
    ("provider_key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{16,}\b"), _PLACEHOLDER),
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
        _PLACEHOLDER,
    ),
    (
        "authorization_header",
        re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9._\-+/=]{8,})"),
        _auth_header_replacer,
    ),
]


def redact(text: str) -> str:
    """Return ``text`` with credential-shaped substrings replaced."""
    for _, pattern, replacer in _PATTERNS:
        text = pattern.sub(replacer, text)
    return text


def redact_url(url: str) -> str:
    """Strip any password from a DSN/URL, keep host and database name."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return redact(url)
    if not parts.password:
        return url
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, parts.query, parts.fragment))


_SENSITIVE_KEY = re.compile(r"(?i)(key|token|secret|password|passwd|pwd)$")


def redact_obj(value: Any) -> Any:
    """Redact every string in a nested JSON-ish structure (for exports)."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.search(key) and item:
                out[key] = _PLACEHOLDER
            else:
                out[key] = redact_obj(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_obj(item) for item in value]
    return value


def scan(text: str) -> list[str]:
    """Return the pattern names that matched (diagnostic bundles, FR-8.05)."""
    return [name for name, pattern, _ in _PATTERNS if pattern.search(text)]
