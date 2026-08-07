from __future__ import annotations

import json
import os
import socket
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import EdenControlProtocolError

MAX_RESPONSE_BYTES = 32 * 1024 * 1024
CONTROL_PROTOCOL_VERSION = 2
MCP_CONFIG_ENV_NAMES = frozenset(
    {
        "EDEN_CONFIG_FILE",
        "EDEN_PORTABLE_ROOT",
        "EDEN_EXECUTABLE",
        "EDEN_LOG_PATH",
        "EDEN_STARTUP_TIMEOUT",
        "EDEN_CONTROL_TIMEOUT",
        "EDEN_REQUEST_TIMEOUT",
        "EDEN_UPDATE_TIMEOUT",
        "EDEN_ALLOWED_GAME_DIRS",
        "EDEN_PROFILE_TEMPLATE",
        "EDEN_SESSION_ROOT",
        "EDEN_MAX_SESSIONS",
        "EDEN_SESSION_MIN_FREE_MB",
        "EDEN_REQUIRE_CONTROL",
        "EDEN_MCP_PORT",
        "EDEN_MCP_TOKEN",
    }
)


def control_process_environment(
    port: int, token: str, *, profile_root: Path | None = None
) -> dict[str, str]:
    """Build an Eden child environment without forwarding MCP-only configuration."""
    environment = os.environ.copy()
    blocked = {name.casefold() for name in MCP_CONFIG_ENV_NAMES}
    environment = {
        name: value for name, value in environment.items() if name.casefold() not in blocked
    }
    environment["EDEN_MCP_PORT"] = str(port)
    environment["EDEN_MCP_TOKEN"] = token
    if profile_root is not None:
        # Keep managed sessions from falling back to an operator's roaming
        # profile when EDEN_USER_DIR was injected into the MCP host.
        environment["EDEN_USER_DIR"] = str(profile_root)
    return environment


def reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


@dataclass(frozen=True, slots=True)
class ControlClient:
    port: int
    token: str
    timeout_s: float = 30.0
    host: str = "127.0.0.1"

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        request_id = uuid.uuid4().hex
        payload = {
            "id": request_id,
            "token": self.token,
            "method": method,
            "params": params or {},
        }
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        timeout = timeout_s if timeout_s is not None else self.timeout_s

        with socket.create_connection((self.host, self.port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(encoded)
            raw = self._read_line(connection)

        try:
            response = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise EdenControlProtocolError("Eden control endpoint returned invalid JSON") from exc
        if not isinstance(response, dict):
            raise EdenControlProtocolError("Eden control response must be a JSON object")
        if response.get("id") != request_id:
            raise EdenControlProtocolError("Eden control response id did not match the request")
        if response.get("ok") is not True:
            message = response.get("error") or f"Eden control method {method!r} failed"
            raise EdenControlProtocolError(str(message))
        result = response.get("result", {})
        if result is None:
            return {}
        if not isinstance(result, dict):
            return {"value": result}
        return result

    def ping(self, *, timeout_s: float = 0.25) -> bool:
        try:
            result = self.request("ping", timeout_s=timeout_s)
        except (OSError, TimeoutError, EdenControlProtocolError):
            return False
        return (
            result.get("service") == "eden-control"
            and result.get("version") == CONTROL_PROTOCOL_VERSION
        )

    @staticmethod
    def _read_line(connection: socket.socket) -> str:
        chunks: list[bytes] = []
        length = 0
        while True:
            chunk = connection.recv(min(64 * 1024, MAX_RESPONSE_BYTES - length + 1))
            if not chunk:
                raise EdenControlProtocolError("Eden control endpoint closed without a response")
            newline = chunk.find(b"\n")
            if newline >= 0:
                chunks.append(chunk[:newline])
                break
            chunks.append(chunk)
            length += len(chunk)
            if length > MAX_RESPONSE_BYTES:
                raise EdenControlProtocolError("Eden control response exceeded 32 MiB")
        return b"".join(chunks).decode("utf-8")
