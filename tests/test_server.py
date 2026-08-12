import asyncio
import json

from eden_mcp import server

mcp = server.mcp


def test_diagnostic_tool_contract_is_registered() -> None:
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == 28
    diagnostic = next(tool for tool in tools if tool.name == "eden_diagnose_game_issue")

    assert diagnostic.parameters["properties"]["focus"]["enum"] == [
        "all",
        "game_load_failure",
        "patch_loop",
        "video_loop",
        "patch_not_applied",
    ]
    assert diagnostic.annotations.readOnlyHint is True
    assert diagnostic.annotations.idempotentHint is True

    capabilities = next(tool for tool in tools if tool.name == "eden_get_capabilities")
    assert capabilities.annotations.readOnlyHint is True

    create = next(tool for tool in tools if tool.name == "eden_create_session")
    assert create.parameters["properties"]["force_new"]["default"] is False
    assert create.parameters["properties"]["application_id"]["default"] is None
    assert create.parameters["properties"]["reason"]["default"] is None

    storage = next(tool for tool in tools if tool.name == "eden_get_session_storage")
    assert storage.annotations.readOnlyHint is True
    cleanup = next(tool for tool in tools if tool.name == "eden_cleanup_sessions")
    assert cleanup.annotations.destructiveHint is True

    title_key = next(tool for tool in tools if tool.name == "eden_inject_title_key")
    assert title_key.parameters["properties"]["overwrite_existing"]["default"] is False
    assert title_key.annotations.destructiveHint is True
    assert title_key.annotations.idempotentHint is True

    stage_patch = next(tool for tool in tools if tool.name == "eden_stage_patch")
    assert stage_patch.parameters["properties"]["allow_multiple"]["default"] is False
    assert stage_patch.parameters["properties"]["reason"]["default"] is None

    resources = asyncio.run(mcp.list_resources())
    assert [str(resource.uri) for resource in resources] == ["emulator://eden/capabilities"]


def test_managed_start_binds_preflight_title_before_launch(
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []

    class Controller:
        def validate_launch(self, *_args, **_kwargs):
            return {
                "overall": "ok",
                "application_id": "0100071022110000",
                "checks": [],
            }

        def start_game(self, *_args, **_kwargs):
            assert events == [("bind", "0100071022110000")]
            events.append(("start", "0100071022110000"))
            return {"started": True}

    class Manager:
        def __init__(self) -> None:
            self.selected = Controller()

        def controller_for(self, _session_id):
            return self.selected

        def bind_title(self, _session_id, application_id):
            events.append(("bind", application_id))

        def record_running(self, _session_id):
            events.append(("record", "0100071022110000"))

    monkeypatch.setattr(server, "session_manager", Manager())

    result = server.start_game("game.nsp", session_id="qa-title")

    assert result == {"started": True}
    assert events == [
        ("bind", "0100071022110000"),
        ("start", "0100071022110000"),
        ("record", "0100071022110000"),
    ]


def test_screenshot_returns_structured_terminal_control_failure(monkeypatch) -> None:
    class Controller:
        @staticmethod
        def screenshot(*, save_to=None):
            raise ConnectionRefusedError("endpoint vanished")

        @staticmethod
        def terminal_control_failure(operation, exc):
            return {
                "ok": False,
                "operation": operation,
                "terminal": True,
                "return_code": 9,
                "shutdown_attribution": "unresolved",
                "error": f"{type(exc).__name__}: {exc}",
            }

    class Manager:
        @staticmethod
        def controller_for(_session_id):
            return Controller()

    monkeypatch.setattr(server, "session_manager", Manager())

    result = server.take_screenshot(session_id="qa-title")
    terminal = json.loads(result[0])

    assert terminal["operation"] == "screenshot"
    assert terminal["terminal"] is True
    assert terminal["return_code"] == 9
    assert terminal["shutdown_attribution"] == "unresolved"
