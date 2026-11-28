"""Start/stop the chaind.mjs service for integration tests."""

from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import time

import httpx

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
CHAIN_DIR = REPO_ROOT / "backend" / "chain"
CHAIND = CHAIN_DIR / "chaind.mjs"

DESK = os.environ.get("NR_DESK_WALLET", "DxFVATgaJg2LqnGurns5E7wJaghWZjhUAXyeeVYXH72u")
PAYER = "2GxwQwJBdCt3Nze1aqLjexb9GqVY7i4BYoBeHKUNFuN3"
RECIPIENT = "8xkLDrX6h6wG8qa6sBS6r3b2aXCZ36aEFnSLfK9JjgNv"
RPC = os.environ.get("NR_RPC", "https://api.devnet.solana.com")


def free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def rpc_reachable(timeout: float = 8.0) -> bool:
    try:
        response = httpx.post(
            RPC,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "getHealth",
                "params": [],
            },
            timeout=timeout,
        )
        return response.status_code == 200 and "result" in response.json()
    except Exception:
        return False


class ChaindProcess:
    def __init__(self, extra_env: dict | None = None):
        self.port = free_port()
        self.stderr_path = pathlib.Path(f"/tmp/nr-chaind-test-{self.port}.log")
        self.stderr_handle = None
        self.proc = None
        self.env = {
            **os.environ,
            "NR_CHAIN_HOST": "127.0.0.1",
            "NR_CHAIN_PORT": str(self.port),
            "NR_CLUSTER": "devnet",
            "NR_RPC": RPC,
            "NR_DESK_KEYPAIR": "/tmp/giro-recipient.json",
            "NR_DESK_WALLET": DESK,
            "NR_TEST_PAYER_KEYPAIR": "/tmp/giro-test.json",
            "NR_DEV_MODE": "1",
        }
        # The repo .env may be in os.environ; a payer-mode test must not inherit
        # a funded vault from the developer's shell or .env file.
        for key in (
            "NR_AGENT_MODE",
            "NR_MANDATE",
            "NR_AGENT_KEYPAIR",
            "NR_VAULT_TOKEN",
            "NR_TRACKER",
            "NR_ATTESTATION",
            "NR_OWNER",
            "NR_MANDATE_POLICY_VERSION",
        ):
            self.env.pop(key, None)
        self.env["NR_AGENT_MODE"] = "payer"
        if extra_env:
            self.env.update(extra_env)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, timeout: float = 30.0) -> "ChaindProcess":
        self.stderr_handle = self.stderr_path.open("w", encoding="utf8")
        self.proc = subprocess.Popen(
            ["node", str(CHAIND)],
            cwd=str(REPO_ROOT),
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=self.stderr_handle,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"chaind exited with {self.proc.returncode}: {self.read_stderr()}"
                )
            try:
                response = httpx.get(f"{self.base_url}/health", timeout=1.0)
                if response.status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.15)
        raise RuntimeError(f"chaind did not come up: {self.read_stderr()}")

    def read_stderr(self) -> str:
        try:
            return self.stderr_path.read_text(encoding="utf8")[-4000:]
        except OSError:
            return ""

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.stderr_handle is not None:
            self.stderr_handle.close()
            self.stderr_handle = None

    def __enter__(self) -> "ChaindProcess":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def post(url: str, path: str, body: dict, timeout: float = 90.0) -> httpx.Response:
    return httpx.post(f"{url}{path}", json=body, timeout=timeout)


def get(url: str, path: str, timeout: float = 30.0) -> httpx.Response:
    return httpx.get(f"{url}{path}", timeout=timeout)


def probe_tampered_tx(mode: str = "extra") -> dict:
    proc = subprocess.run(
        ["node", str(HERE / "fill_probe.mjs"), "tamper-tx", "--mode", mode],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if proc.returncode != 0 or not lines:
        raise RuntimeError(f"probe failed: {proc.stderr}")
    return json.loads(lines[-1])
