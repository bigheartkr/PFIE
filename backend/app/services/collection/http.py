"""Guarded HTTP client: allow-listed https hosts, status handling, response validation."""
from __future__ import annotations

import json
import time
from typing import Any, Callable

import httpx

from ...core.security import check_url, redact
from ...providers.financial_data.base import FetchError

MAX_BYTES = 10 * 1024 * 1024
MAX_RETRY_AFTER = 120


class HttpClient:
    def __init__(self, allowed_hosts: set[str], *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, max_retries: int = 3, timeout: float = 20.0):
        self.allowed_hosts = allowed_hosts
        self.sleep = sleep
        self.max_retries = max_retries
        self._client = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False,
                                    headers={"User-Agent": "pfie-local/0.1"})
        self.calls = 0

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        check_url(url, self.allowed_hosts)
        attempt = 0
        while True:
            attempt += 1
            self.calls += 1
            try:
                resp = self._client.get(url, params=params)
            except httpx.HTTPError as e:
                if attempt <= self.max_retries:
                    self.sleep(2 ** (attempt - 1))
                    continue
                raise FetchError("NETWORK", redact(str(e))) from None
            s = resp.status_code
            if s == 429:
                if attempt > self.max_retries:
                    raise FetchError("RATE_LIMIT", "429 after retries", s)
                ra = resp.headers.get("Retry-After", "1")
                wait = min(float(ra) if ra.replace(".", "", 1).isdigit() else 1.0, MAX_RETRY_AFTER)
                self.sleep(wait)
                continue
            if 500 <= s < 600:
                if attempt > self.max_retries:
                    raise FetchError("SERVER", f"{s} after retries", s)
                self.sleep(2 ** (attempt - 1))
                continue
            if s in (401, 403):
                raise FetchError("AUTH", f"{s}: 설정·권한 확인 필요", s)
            if s in (404, 410):
                raise FetchError("GONE", f"{s}: 소스 점검 필요", s)
            if s >= 300:
                raise FetchError("INVALID", f"unexpected status {s}", s)
            body = resp.content
            if len(body) > MAX_BYTES:
                raise FetchError("INVALID", "response too large")
            if not body.strip():
                raise FetchError("INVALID", "empty response")
            ctype = resp.headers.get("content-type", "")
            head = body.lstrip()[:15].lower()
            if "html" in ctype or head.startswith((b"<!doctype", b"<html")):
                raise FetchError("INVALID", "HTML response instead of JSON")
            try:
                return json.loads(body)
            except ValueError:
                raise FetchError("INVALID", "malformed JSON") from None
