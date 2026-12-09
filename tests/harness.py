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
