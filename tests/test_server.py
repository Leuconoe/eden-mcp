import asyncio

from eden_mcp.server import mcp


def test_diagnostic_tool_contract_is_registered() -> None:
    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == 21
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

    resources = asyncio.run(mcp.list_resources())
    assert [str(resource.uri) for resource in resources] == ["emulator://eden/capabilities"]
