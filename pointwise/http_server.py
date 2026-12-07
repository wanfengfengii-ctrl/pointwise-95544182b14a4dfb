"""Stdlib-only HTTP transport for the Pointwise rehearsal service."""

from __future__ import annotations

import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .geometry import GeometryError
from .service import Service
from .store import Store, StoreError

MAX_BODY_BYTES = 4 * 1024 * 1024


class PointwiseHandler(BaseHTTPRequestHandler):
    server_version = "PointwiseRehearsal/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers -----------------------------------------------------------
    @property
    def service(self) -> Service:
        return self.server.service  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: object) -> None:
        data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_error(self, status: int, code: str, message: str, details=None) -> None:
        body = {"error": {"code": code, "message": message}}
        if details is not None:
            body["error"]["details"] = details
        self._send_json(status, body)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise RequestError(413, "PAYLOAD_TOO_LARGE", "request body exceeds 4 MiB")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RequestError(400, "INVALID_JSON", f"request body is not valid JSON: {exc}")
        if not isinstance(parsed, dict):
            raise RequestError(400, "VALIDATION_ERROR", "request body must be a JSON object")
        return parsed

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - stdlib signature
        sys.stderr.write(f"[pointwise-http] {self.address_string()} - {fmt % args}\n")

    # -- main dispatch -----------------------------------------------------
    def handle_one_request(self):  # noqa: D401
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        try:
            body = self._read_body() if method in ("POST", "PUT") else {}
            status, payload = self._route(method, path, body)
            self._send_json(status, payload)
        except RequestError as exc:
            self._send_error(exc.status, exc.code, exc.message, exc.details)
        except StoreError as exc:
            self._send_error(exc.status, exc.code, exc.message, exc.details)
        except GeometryError as exc:
            self._send_error(400, "VALIDATION_ERROR", str(exc))
        except Exception as exc:  # noqa: BLE001 - last-resort boundary
            traceback.print_exc()
            self._send_error(500, "INTERNAL_ERROR", f"{type(exc).__name__}: {exc}")

    def _route(self, method: str, path: str, body: dict):
        s = self.service
        # Exact / parameter routes, matched in declaration order.
        if path == "/api/health" and method == "GET":
            return 200, s.health()
        if path == "/api/catalog" and method == "GET":
            return 200, s.catalog()
        if path == "/api/policy" and method == "GET":
            return 200, s.policy()
        if path == "/api/policy/events" and method == "GET":
            return 200, {"events": s.events()}
        if path == "/api/admin/reset" and method == "POST":
            return 200, s.reset()

        if path == "/api/venues" and method == "GET":
            return 200, {"venues": s.list_venues()}

        if path == "/api/boards" and method == "GET":
            return 200, {"boards": s.list_boards()}

        if path == "/api/rehearsals" and method == "GET":
            return 200, {"rehearsals": s.list_rehearsals()}
        if path == "/api/rehearsals" and method == "POST":
            return 201, s.create_rehearsal(body)

        if path == "/api/approvals" and method == "GET":
            return 200, {"approvals": s.list_approvals()}

        if path == "/api/replays" and method == "GET":
            return 200, {"replays": s.list_replays()}
        if path == "/api/replays" and method == "POST":
            return 201, s.create_replay(body)

        # /api/venues/{id}...
        if path.startswith("/api/venues/"):
            rest = path[len("/api/venues/"):].split("/")
            vid = rest[0]
            if len(rest) == 1:
                if method == "PUT":
                    return 200, s.register_venue(vid, body)
                if method == "GET":
                    return 200, s.get_venue(vid)
            elif len(rest) == 2 and rest[1] == "curtains":
                if method == "PUT":
                    return 200, s.replace_curtains(vid, body)
            elif len(rest) == 3 and rest[1] == "curtains" and rest[2] == "move":
                if method == "POST":
                    return 200, s.move_curtain(vid, body)
            elif len(rest) == 2 and rest[1] == "locks":
                if method == "GET":
                    return 200, {"locks": s.list_locks(vid)}
                if method == "POST":
                    return 201, s.add_lock(vid, body)
            elif len(rest) == 3 and rest[1] == "locks":
                if method == "DELETE":
                    return 200, s.release_lock(vid, rest[2])

        # /api/boards/{id}...
        if path.startswith("/api/boards/"):
            rest = path[len("/api/boards/"):].split("/")
            bid = rest[0]
            if len(rest) == 1:
                if method == "PUT":
                    return 200, s.put_board(bid, body)
                if method == "GET":
                    return 200, s.get_board(bid)
            elif len(rest) == 2 and rest[1] == "coverage-preview" and method == "POST":
                return 200, s.coverage_preview(bid, body)

        # /api/rehearsals/{id}...
        if path.startswith("/api/rehearsals/"):
            rest = path[len("/api/rehearsals/"):].split("/")
            rid = rest[0]
            if len(rest) == 1 and method == "GET":
                return 200, s.get_rehearsal(rid)
            elif len(rest) == 2 and rest[1] == "actions" and method == "POST":
                return 201, s.add_action(rid, body)
            elif len(rest) == 2 and rest[1] == "approvals":
                if method == "POST":
                    return 201, s.create_approval(rid, body)
                if method == "GET":
                    return 200, {"approvals": s.list_approvals(rid)}

        # /api/approvals/{id}...
        if path.startswith("/api/approvals/"):
            rest = path[len("/api/approvals/"):].split("/")
            aid = rest[0]
            if len(rest) == 1 and method == "GET":
                return 200, s.get_approval(aid)
            elif len(rest) == 2 and rest[1] == "offline-bundle" and method == "GET":
                return 200, s.offline_bundle(aid)

        # /api/replays/{id}...
        if path.startswith("/api/replays/"):
            rest = path[len("/api/replays/"):].split("/")
            rpid = rest[0]
            if len(rest) == 1 and method == "GET":
                return 200, s.get_replay(rpid)
            elif len(rest) == 2 and rest[1] == "steps" and method == "POST":
                return 201, s.add_replay_step(rpid, body)
            elif len(rest) == 2 and rest[1] == "close" and method == "POST":
                return 200, s.close_replay(rpid)

        raise RequestError(404, "NOT_FOUND", f"no route for {method} {path}")


class RequestError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def build_server(host: str, port: int, data_dir: str) -> ThreadingHTTPServer:
    store = Store(data_dir)
    service = Service(store)

    class _Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    server = _Server((host, port), PointwiseHandler)
    server.service = service  # type: ignore[attr-defined]
    return server
