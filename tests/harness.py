"""Start and stop real processes for tests.

The payment provider (and later the worker and the API) run as separate
operating-system processes, the way they do in Compose. That is what lets a
test kill one for real.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

LOGS = Path(tempfile.mkdtemp(prefix="telco-test-"))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Process:
    def __init__(self, name: str, args: list[str], env: dict[str, str] | None = None) -> None:
        self.name = name
        self.log_path = LOGS / f"{name}-{time.time_ns()}.log"
        self._log = open(self.log_path, "w")
        self.proc = subprocess.Popen(args, env={**os.environ, **(env or {})}, stdout=self._log, stderr=subprocess.STDOUT)

    def output(self) -> str:
        return self.log_path.read_text()

    def wait_for_output(self, text: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if text in self.output():
                return
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.name} exited early:\n{self.output()[-3000:]}")
            time.sleep(0.05)
        raise TimeoutError(f"{self.name} never printed {text!r}:\n{self.output()[-3000:]}")

    def kill(self) -> None:
        """SIGKILL: the process gets no chance to clean up, like a power cut."""
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._log.close()


def wait_for_http(url: str, process: Process, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        if process.proc.poll() is not None:
            raise RuntimeError(f"{process.name} exited early:\n{process.output()[-3000:]}")
        time.sleep(0.1)
    raise TimeoutError(f"{process.name} never answered {url}:\n{process.output()[-3000:]}")


def start_provider(base_url: str) -> Process:
    """The mock payment provider on the port in ``base_url``, on its test database."""
    port = base_url.rsplit(":", 1)[1]
    process = Process(
        "provider", [sys.executable, "-m", "uvicorn", "telco.provider_mock.app:app", "--port", port, "--log-level", "warning"]
    )
    wait_for_http(f"{base_url}/health", process)
    return process


def reset_platform() -> None:
    """Empty DBOS's tables and the test Redis database. Our own tables are reset per test by the seed."""
    import psycopg
    import redis

    from telco.config import settings

    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS dbos CASCADE")
    redis.from_url(settings.redis_url).flushdb()


# Fast retries, so a test of "three failed attempts, twice over" takes about a second.
WORKER_ENV = {
    "STEP_MAX_ATTEMPTS": "3",
    "STEP_RETRY_INTERVAL_SECONDS": "0.1",
    "CHARGE_ROUNDS": "2",
    "CHARGE_ROUND_WAIT_SECONDS": "0.3",
    "STRANDED_AFTER_SECONDS": "1",
}


class Workers:
    """The one worker of a test run. A failure test may kill it and start it again, as a deploy or a crash would."""

    EXECUTOR = "test-worker"

    def __init__(self) -> None:
        self.current: Process | None = None
        self.started: list[Process] = []

    def start(self, **env: object) -> Process:
        self.current = Process(
            "worker", [sys.executable, "-m", "telco.worker"],
            {"EXECUTOR_ID": self.EXECUTOR, **WORKER_ENV, **{k: str(v) for k, v in env.items()}},
        )  # fmt: skip
        self.started.append(self.current)
        self.current.wait_for_output("worker ready")
        return self.current

    def kill(self) -> None:
        assert self.current is not None
        self.current.kill()

    def restart(self, **env: object) -> Process:
        """Stop the worker, if it is still running, and start a fresh one with the same executor ID."""
        if self.current is not None:
            self.current.stop()
        return self.start(**env)

    def stop_all(self) -> None:
        for process in self.started:
            process.stop()


def start_api() -> tuple[Process, str]:
    """The API as a real server. Start a worker first: it creates the DBOS tables."""
    port = free_port()
    process = Process("api", [sys.executable, "-m", "uvicorn", "telco.api.app:app", "--port", str(port), "--log-level", "warning"])
    url = f"http://127.0.0.1:{port}"
    wait_for_http(f"{url}/health", process)
    return process, url
