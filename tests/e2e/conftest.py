"""End-to-end fixtures: the API and the worker as real processes, as in docker compose."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from tests.services import database_url, migrated_database_url, redis_url

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["database_url", "migrated_database_url", "redis_url"]

BIN = Path(sys.executable).parent
ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP_KEY = "pk_e2e_" + "x" * 40


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/e2e/" in str(item.path).replace("\\", "/"):
            item.add_marker(pytest.mark.e2e)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class Stack:
    def __init__(self, url: str, env: dict[str, str]) -> None:
        self.url = url
        self.env = env

    def run(self, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - fixed executable, test-controlled arguments
            [str(BIN / "precedent"), *args],
            env=self.env,
            cwd=ROOT,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )


@pytest.fixture(scope="session")
def stack(database_url: str, redis_url: str) -> Iterator[Stack]:
    port = free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("PRECEDENT_")},
        "PRECEDENT_DATABASE_URL": database_url,
        "PRECEDENT_REDIS_URL": redis_url,
        "PRECEDENT_BOOTSTRAP_WORKSPACE": "e2e",
        "PRECEDENT_BOOTSTRAP_API_KEY": BOOTSTRAP_KEY,
        "PRECEDENT_WORKER_METRICS_PORT": str(free_port()),
        "PRECEDENT_LOG_LEVEL": "WARNING",
        "PRECEDENT_URL": f"http://127.0.0.1:{port}",
        "PRECEDENT_API_KEY": BOOTSTRAP_KEY,
    }
    stack = Stack(env["PRECEDENT_URL"], env)
    migrated = stack.run("db", "upgrade")
    assert migrated.returncode == 0, migrated.stderr

    processes = [
        subprocess.Popen(  # noqa: S603
            [str(BIN / "precedent"), *args], env=env, cwd=ROOT, stderr=subprocess.PIPE, text=True
        )
        for args in (["serve", "--host", "127.0.0.1", "--port", str(port)], ["worker"])
    ]
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx.get(f"{stack.url}/readyz", timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            for process in processes:
                if process.poll() is not None:
                    pytest.fail(
                        f"process exited early: {process.stderr.read() if process.stderr else ''}"
                    )
            if time.monotonic() > deadline:
                pytest.fail("the API did not become ready within 60 seconds")
            time.sleep(0.3)
        yield stack
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
