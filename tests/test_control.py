from __future__ import annotations

import json
import socket
import threading
from pathlib import Path

import pytest

from eden_mcp.control import ControlClient, control_process_environment
from eden_mcp.errors import EdenControlProtocolError


def _serve_once(response_factory):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def worker() -> None:
        try:
            connection, _ = listener.accept()
            with connection:
                request = json.loads(connection.makefile("rb").readline())
                response = response_factory(request)
                connection.sendall(json.dumps(response).encode("utf-8") + b"\n")
        finally:
            listener.close()

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return port, thread


def test_control_client_round_trip() -> None:
    def response(request):
        assert request["token"] == "secret"
        assert request["method"] == "status"
        return {"id": request["id"], "ok": True, "result": {"running": True}}

    port, thread = _serve_once(response)
    client = ControlClient(port=port, token="secret", timeout_s=1)
    assert client.request("status") == {"running": True}
    thread.join(timeout=1)


def test_control_client_surfaces_remote_error() -> None:
    def response(request):
        return {"id": request["id"], "ok": False, "error": "bad input"}

    port, thread = _serve_once(response)
    client = ControlClient(port=port, token="secret", timeout_s=1)
    with pytest.raises(EdenControlProtocolError, match="bad input"):
        client.request("key")
    thread.join(timeout=1)


def test_child_environment_keeps_mcp_config_external(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("EDEN_EXECUTABLE", "external-eden.exe")
    monkeypatch.setenv("EDEN_ALLOWED_GAME_DIRS", "external-games")
    monkeypatch.setenv("eden_mcp_token", "stale-token")
    monkeypatch.setenv("EDEN_USER_DIR", "emulator-owned-user-dir")
    monkeypatch.setenv("UNRELATED_HOST_SETTING", "preserved")

    environment = control_process_environment(49152, "one-time-token")

    assert "EDEN_EXECUTABLE" not in environment
    assert "EDEN_ALLOWED_GAME_DIRS" not in environment
    assert "eden_mcp_token" not in environment
    assert environment["EDEN_USER_DIR"] == "emulator-owned-user-dir"
    assert environment["UNRELATED_HOST_SETTING"] == "preserved"
    assert environment["EDEN_MCP_PORT"] == "49152"
    assert environment["EDEN_MCP_TOKEN"] == "one-time-token"

    managed_profile = tmp_path / "managed-user"
    managed = control_process_environment(
        49153,
        "managed-token",
        profile_root=managed_profile,
    )
    assert managed["EDEN_USER_DIR"] == str(managed_profile)
