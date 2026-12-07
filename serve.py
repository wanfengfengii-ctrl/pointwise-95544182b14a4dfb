#!/usr/bin/env python3
"""Pointwise local HTTP service entry.

Usage:
    python3 -B serve.py [--host 127.0.0.1] [--port 8765] [--data-dir data]

The service is fully offline: all business state is persisted as JSON files
under --data-dir.  A runtime state file ``server-state.json`` is written into
the data directory so local launchers (verify.py / demo.py) can discover the
bound port when --port 0 is used and restart the same instance.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pointwise.http_server import build_server  # noqa: E402
from pointwise.store import now_iso  # noqa: E402


def write_state(data_dir: Path, host: str, port: int) -> Path:
    state_path = data_dir / "server-state.json"
    state = {
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "base_url": f"http://{host}:{port}",
        "started_at": now_iso(),
    }
    tmp = state_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, state_path)
    return state_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pointwise rehearsal HTTP service")
    parser.add_argument("--host", default=os.environ.get("POINTWISE_HOST", "127.0.0.1"))
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("POINTWISE_PORT", "8765")),
        help="TCP port; 0 asks the OS for an ephemeral port",
    )
    parser.add_argument("--data-dir", default=os.environ.get("POINTWISE_DATA_DIR", "data"))
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir)
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    data_dir.mkdir(parents=True, exist_ok=True)

    try:
        server = build_server(args.host, args.port, str(data_dir))
    except OSError as exc:
        print(f"[serve] failed to bind {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 2

    actual_port = server.server_address[1]
    state_path = write_state(data_dir, args.host, actual_port)
    base_url = f"http://{args.host}:{actual_port}"
    print(f"POINTWISE_SERVER_READY {base_url}", flush=True)
    print(f"[serve] data dir: {data_dir}", flush=True)
    print(f"[serve] state file: {state_path}", flush=True)

    stopping = threading.Event()

    def _shutdown(signum, frame):  # noqa: ARG001
        if stopping.is_set():
            return
        stopping.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        try:
            state_path.unlink(missing_ok=True)
        except OSError:
            pass
        print("[serve] stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
