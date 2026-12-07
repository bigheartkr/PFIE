"""Secret handling, redaction, URL allow-listing, CSV-injection defence."""
from __future__ import annotations

import os
import re
from urllib.parse import urlparse


class SecretStr:
    """Holds a secret; never prints it."""

    __slots__ = ("_v",)

    def __init__(self, value: str):
        self._v = value

    def get(self) -> str:
        return self._v

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return "SecretStr('****')"

    __str__ = __repr__


_known_secrets: set[str] = set()


def read_secret(env_name: str) -> SecretStr | None:
    """Read an API key from the environment only (never from DB or config)."""
    val = os.environ.get(env_name)
    if not val:
        return None
    _known_secrets.add(val)
    return SecretStr(val)


_KEY_PATTERNS = [
    re.compile(r"(auth=)[^&\s]+", re.I),
    re.compile(r"(apikey=)[^&\s]+", re.I),
    re.compile(r"(serviceKey=)[^&\s]+", re.I),
]


def redact(text: str) -> str:
    """Mask known secrets and key-looking query params in logs/errors."""
    if not text:
        return text
    out = text
    for s in _known_secrets:
        if s and len(s) >= 4:
            out = out.replace(s, "****")
    for p in _KEY_PATTERNS:
        out = p.sub(r"\1****", out)
    return out


class UrlNotAllowed(ValueError):
    pass


def check_url(url: str, allowed_hosts: set[str]) -> str:
    """SSRF guard: https only, host must be registered."""
    u = urlparse(url)
    if u.scheme != "https":
        raise UrlNotAllowed(f"scheme not allowed: {u.scheme}")
    host = (u.hostname or "").lower()
    if host not in {h.lower() for h in allowed_hosts}:
        raise UrlNotAllowed(f"host not in source registry: {host}")
    if u.username or u.password:
        raise UrlNotAllowed("credentials in URL not allowed")
    return url


_FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value: object) -> object:
    """Neutralise spreadsheet formula injection for exported text cells."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIX):
        return "'" + value
    return value
