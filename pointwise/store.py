"""Offline, self-contained JSON persistence for the rehearsal service.

All business data lives as plain JSON files under one local data directory;
no database or network service is required.  Writes are atomic
(temp file + os.replace) and guarded by a process-wide re-entrant lock so the
threaded HTTP server cannot interleave updates.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

COLLECTIONS = (
    "venues",
    "boards",
    "rehearsals",
    "approvals",
    "replays",
    "locks",
    "events",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class Store:
    def __init__(self, data_dir: str | os.PathLike[str]):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data: dict[str, dict[str, dict[str, Any]]] = {
            name: {} for name in COLLECTIONS
        }
        for name in COLLECTIONS:
            path = self._path(name)
            if path.exists():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        self._data[name] = loaded
                except (json.JSONDecodeError, OSError):
                    # A corrupt file must not silently destroy data; surface it.
                    raise RuntimeError(f"corrupt store file: {path}") from None

    def _path(self, collection: str) -> Path:
        return self.data_dir / f"{collection}.json"

    def _persist(self, collection: str) -> None:
        path = self._path(collection)
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = json.dumps(self._data[collection], ensure_ascii=False, indent=2, sort_keys=True)
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)

    # ---- generic collection access -------------------------------------
    def put(self, collection: str, item_id: str, item: dict[str, Any]) -> dict[str, Any]:
        if collection not in self._data:
            raise KeyError(f"unknown collection {collection}")
        with self._lock:
            self._data[collection][item_id] = item
            self._persist(collection)
            return item

    def get(self, collection: str, item_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._data[collection].get(item_id)

    def require(self, collection: str, item_id: str, label: str | None = None) -> dict[str, Any]:
        item = self.get(collection, item_id)
        if item is None:
            raise NotFoundError(f"{label or collection} {item_id!r} not found")
        return item

    def list(self, collection: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._data[collection].values()]

    def delete(self, collection: str, item_id: str) -> bool:
        with self._lock:
            if item_id not in self._data[collection]:
                return False
            del self._data[collection][item_id]
            self._persist(collection)
            return True

    def reset(self) -> None:
        """Wipe every business collection (local demo/verify maintenance)."""
        with self._lock:
            for name in COLLECTIONS:
                self._data[name] = {}
                self._persist(name)

    def append_event(self, event: dict[str, Any]) -> dict[str, Any]:
        event = dict(event)
        event.setdefault("id", new_id("ev"))
        event.setdefault("created_at", now_iso())
        with self._lock:
            self._data["events"][event["id"]] = event
            self._persist("events")
            return event

    def list_events(self) -> list[dict[str, Any]]:
        events = self.list("events")
        events.sort(key=lambda e: e.get("created_at", ""))
        return events


class StoreError(Exception):
    status = 400
    code = "STORE_ERROR"

    def __init__(self, message: str = "", details: dict[str, Any] | None = None):
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details = details or None


class NotFoundError(StoreError):
    status = 404
    code = "NOT_FOUND"


class ValidationError(StoreError):
    status = 400
    code = "VALIDATION_ERROR"


class ConflictError(StoreError):
    status = 409
    code = "CONFLICT"


class BusinessRuleError(StoreError):
    status = 422
    code = "BUSINESS_RULE_VIOLATION"
