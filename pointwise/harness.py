"""Process supervision helpers for verify.py / demo.py.

Boots the real ``serve.py`` entry as a subprocess on an ephemeral port with a
local data directory, waits for /api/health, and supports a real stop/start
restart against the same persisted data (used to prove reopen persistence).
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_health(client_factory, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    last_exc: Exception | None = None
    while time.time() < deadline:
        client = client_factory()
        if client.health_ok():
            return
        time.sleep(0.15)
    raise TimeoutError(f"service did not become healthy within {timeout}s: {last_exc}")


class ManagedServer:
    def __init__(
        self,
        data_dir: str | Path,
        port: int | None = None,
        host: str = "127.0.0.1",
        extra_args: list[str] | None = None,
    ):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.host = host
        self.port = port or free_port()
        self.extra_args = extra_args or []
        self.proc: subprocess.Popen | None = None
        self.log_handle = None
        self.log_path = self.data_dir / "server.log"

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _command(self) -> list[str]:
        return [
            sys.executable,
            "-B",
            str(ROOT / "serve.py"),
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--data-dir",
            str(self.data_dir),
            *self.extra_args,
        ]

    def start(self, timeout: float = 25.0) -> None:
        self.log_handle = open(self.log_path, "ab")  # noqa: SIM115
        self.proc = subprocess.Popen(
            self._command(),
            cwd=str(ROOT),
            stdout=self.log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                log_tail = self._read_log_tail()
                raise RuntimeError(
                    f"serve.py exited early with code {self.proc.returncode}\n{log_tail}"
                )
            state = self._read_state()
            if state and state.get("port") == self.port:
                try:
                    from .httpclient import Client

                    if Client(self.base_url, timeout=2).health_ok():
                        return
                except Exception:
                    pass
            time.sleep(0.15)
        raise TimeoutError(f"server at {self.base_url} did not start; see {self.log_path}")

    def _read_state(self) -> dict | None:
        path = self.data_dir / "server-state.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def _read_log_tail(self, bytes_n: int = 4000) -> str:
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - bytes_n))
                return fh.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    def stop(self, timeout: float = 10.0) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                self.proc.terminate()
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    self.proc.kill()
                self.proc.wait(timeout=timeout)
        self.proc = None
        if self.log_handle is not None:
            try:
                self.log_handle.close()
            except OSError:
                pass
            self.log_handle = None
        # Give the port a moment to release.
        time.sleep(0.2)

    def restart(self) -> None:
        self.stop()
        self.start()

    def __enter__(self) -> "ManagedServer":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


def launch_argv(argv: list[str], cwd: Path, data_dir: Path, timeout: float = 25.0):
    """Launch an arbitrary manifest-style argv (used to check the ``start`` array).

    The registered start argv already contains ``--port 8765 --data-dir data``;
    callers append overrides so argparse keeps the last value.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    log = open(data_dir / "manifest-start.log", "ab")  # noqa: SIM115
    proc = subprocess.Popen(
        argv, cwd=str(cwd), stdout=log, stderr=subprocess.STDOUT, start_new_session=True
    )
    try:
        deadline = time.time() + timeout
        state_path = data_dir / "server-state.json"
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"manifest start argv exited {proc.returncode}; "
                    f"see {data_dir / 'manifest-start.log'}"
                )
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                from .httpclient import Client

                if Client(state["base_url"], timeout=2).health_ok():
                    return proc, state, log
            except Exception:
                time.sleep(0.15)
        raise TimeoutError("manifest start argv did not become healthy")
    except Exception:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            proc.kill()
        proc.wait()
        log.close()
        raise
