"""Minimal JSON HTTP client used by verify.py and demo.py (stdlib only)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class ApiError(Exception):
    def __init__(self, status: int, payload: Any):
        self.status = status
        self.payload = payload
        message = "HTTP %s" % status
        if isinstance(payload, dict):
            err = payload.get("error") or {}
            message = f"{err.get('code', 'ERROR')}: {err.get('message', message)}"
        super().__init__(message)

    @property
    def error_code(self) -> str | None:
        if isinstance(self.payload, dict):
            return (self.payload.get("error") or {}).get("code")
        return None

    @property
    def details(self) -> Any:
        if isinstance(self.payload, dict):
            return (self.payload.get("error") or {}).get("details")
        return None


class Client:
    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def request(self, method: str, path: str, body: dict | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                status = resp.status
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            status = exc.code
        except urllib.error.URLError as exc:
            raise ConnectionError(f"cannot reach {url}: {exc.reason}") from exc
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = {"raw": raw}
        if status >= 400:
            raise ApiError(status, payload)
        return payload if isinstance(payload, dict) else {"data": payload}

    def get(self, path: str) -> dict[str, Any]:
        return self.request("GET", path)

    def post(self, path: str, body: dict | None = None) -> dict[str, Any]:
        return self.request("POST", path, body or {})

    def put(self, path: str, body: dict | None = None) -> dict[str, Any]:
        return self.request("PUT", path, body or {})

    def delete(self, path: str) -> dict[str, Any]:
        return self.request("DELETE", path)

    def health_ok(self) -> bool:
        try:
            return bool(self.get("/api/health").get("ok"))
        except Exception:
            return False
