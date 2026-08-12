from __future__ import annotations

import json
from textwrap import dedent
from typing import Literal

from fastmcp import FastMCP
from fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations

from .controller import EdenController
from .diagnostics import environment_report
from .errors import EdenControlProtocolError, EdenMcpError, EdenNotRunningError
from .sessions import EdenSessionManager

INSTRUCTIONS = dedent(
    """
    Eden MCP controls a default process plus optional isolated managed sessions.

    Start a game before sending input. Coordinates for eden_touch_screen are pixels in the
    coordinate space returned by eden_take_screenshot or eden_get_screen_size. Never reuse old
    coordinates after the window or screenshot size changes. A separate update file needs an
    Eden build containing the optional eden-control endpoint; upstream Eden currently has no
    non-interactive update installation API. For managed sessions, call eden_create_session with
    application_id and reuse the returned canonical session. Do not request force_new unless a
    separate profile is required for a stated reason.
    """
).strip()

mcp = FastMCP(name="Eden-MCP", instructions=INSTRUCTIONS)
session_manager = EdenSessionManager()
controller = session_manager.default


def _controller(session_id: str | None) -> EdenController:
    return session_manager.controller_for(session_id)


@mcp.tool(
    name="eden_start_game",
    description=(
        "Start Eden and open a base game file. Optionally install/apply a separate update before "
        "booting when the Eden control endpoint is available."
    ),
    annotations=ToolAnnotations(title="Start Eden Game"),
)
def start_game(
    base_path: str,
    update_path: str | None = None,
    eden_path: str | None = None,
    fullscreen: bool = False,
    wait_until: Literal["process_started", "control_ready", "game_ready"] = "game_ready",
    timeout_s: float | None = None,
    keep_running_on_timeout: bool = True,
    application_id: str | None = None,
    expect_patch: bool = False,
    session_id: str | None = None,
) -> dict[str, object]:
    selected = _controller(session_id)
    if session_id not in {None, "default"} and eden_path is not None:
        raise ValueError("eden_path cannot override a managed session's isolated executable")
    if session_id not in {None, "default"}:
        preflight = selected.validate_launch(
            base_path,
            update_path=update_path,
            application_id=application_id,
            expect_patch=expect_patch,
        )
        if preflight["overall"] == "error":
            errors = "; ".join(
                f"{item['name']}: {item['detail']}"
                for item in preflight["checks"]
                if item["status"] == "error"
            )
            raise ValueError(f"Launch preflight failed: {errors}")
        detected_application_id = preflight.get("application_id")
        if not isinstance(detected_application_id, str):
            raise ValueError(
                "application_id is required for a managed session when it cannot be inferred "
                "from the base/update filename"
            )
        session_manager.bind_title(session_id, detected_application_id)
    result = selected.start_game(
        base_path,
        update_path=update_path,
        eden_path=eden_path,
        fullscreen=fullscreen,
        wait_until=wait_until,
        timeout_s=timeout_s,
        keep_running_on_timeout=keep_running_on_timeout,
        application_id=application_id,
        expect_patch=expect_patch,
    )
    session_manager.record_running(session_id)
    return result


@mcp.tool(
    name="eden_wait_for_state",
    description=(
        "Continue waiting for a previously started Eden process to expose control or produce "
        "its first frame. Use this after a retryable eden_start_game timeout; no second process "
        "is started and a separate update load request is never duplicated."
    ),
    annotations=ToolAnnotations(title="Wait for Eden Launch State", readOnlyHint=True),
)
def wait_for_state(
    target: Literal["process_started", "control_ready", "game_ready"] = "game_ready",
    timeout_s: float = 120.0,
    launch_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).wait_for_state(
        target,
        timeout_s=timeout_s,
        launch_id=launch_id,
    )


@mcp.tool(
    name="eden_validate_launch",
    description=(
        "Perform a bounded read-only preflight for base/update paths, sampled fingerprints, "
        "normalized title-ID compatibility, version hints, and optional LayeredFS patch layout."
    ),
    annotations=ToolAnnotations(
        title="Validate Eden Launch", readOnlyHint=True, idempotentHint=True
    ),
)
def validate_launch(
    base_path: str,
    update_path: str | None = None,
    application_id: str | None = None,
    patch_path: str | None = None,
    expect_patch: bool = False,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).validate_launch(
        base_path,
        update_path=update_path,
        application_id=application_id,
        patch_path=patch_path,
        expect_patch=expect_patch,
    )


@mcp.tool(
    name="eden_stop",
    description="Stop the Eden process started by this MCP server.",
    annotations=ToolAnnotations(title="Stop Eden", destructiveHint=True),
)
def stop(session_id: str | None = None) -> dict[str, object]:
    return _controller(session_id).stop()


@mcp.tool(
    name="eden_create_session",
    description=(
        "Get or create the one canonical managed session for application_id, seeded from the "
        "configured default Eden profile including keys and firmware. Repeated calls reuse it. "
        "A separate session requires force_new=true and a recorded reason."
    ),
    annotations=ToolAnnotations(title="Create Isolated Eden Session", destructiveHint=True),
)
def create_session(
    session_id: str | None = None,
    application_id: str | None = None,
    force_new: bool = False,
    reason: str | None = None,
) -> dict[str, object]:
    return session_manager.create(
        session_id,
        application_id=application_id,
        force_new=force_new,
        reason=reason,
    )


@mcp.tool(
    name="eden_list_sessions",
    description="List the default and managed Eden sessions with state, PID, and profile path.",
    annotations=ToolAnnotations(title="List Eden Sessions", readOnlyHint=True),
)
def list_sessions() -> list[dict[str, object]]:
    return session_manager.list()


@mcp.tool(
    name="eden_check_environment",
    description=(
        "Check standalone executable, profile, keys/NAND hints, allowed paths, session storage, "
        "and optionally launch a short authenticated endpoint probe."
    ),
    annotations=ToolAnnotations(title="Check Eden Standalone Environment"),
)
def check_environment(probe_control: bool = False) -> dict[str, object]:
    if probe_control and any(item["state"] == "running" for item in session_manager.list()):
        raise EdenMcpError("Stop MCP-managed Eden sessions before probing the control endpoint")
    return environment_report(session_manager.config, probe_control=probe_control)


@mcp.tool(
    name="eden_stop_session",
    description=(
        "Stop and forget one managed Eden session. Its isolated files are retained unless "
        "remove_profile is true."
    ),
    annotations=ToolAnnotations(title="Stop Managed Eden Session", destructiveHint=True),
)
def stop_session(
    session_id: str,
    remove_profile: bool = False,
    protect_profile: bool = False,
) -> dict[str, object]:
    return session_manager.stop(
        session_id,
        remove_profile=remove_profile,
        protect_profile=protect_profile,
    )


@mcp.tool(
    name="eden_get_session_storage",
    description=(
        "Inventory managed-session disk usage and classify active, reclaimable, protected, "
        "unconfirmed, and legacy directories. This tool never deletes files."
    ),
    annotations=ToolAnnotations(
        title="Get Eden Session Storage", readOnlyHint=True, idempotentHint=True
    ),
)
def get_session_storage() -> dict[str, object]:
    return session_manager.storage_report()


@mcp.tool(
    name="eden_cleanup_sessions",
    description=(
        "Apply retention only to valid, stopped, unprotected Eden MCP session profiles. "
        "Defaults to dry-run and never removes active, protected, unconfirmed, or legacy paths."
    ),
    annotations=ToolAnnotations(title="Clean Eden Sessions", destructiveHint=True),
)
def cleanup_sessions(
    keep_latest: int | None = None,
    older_than_days: int | None = None,
    dry_run: bool = True,
) -> dict[str, object]:
    return session_manager.cleanup_sessions(
        keep_latest=keep_latest,
        older_than_days=older_than_days,
        dry_run=dry_run,
    )


@mcp.tool(
    name="eden_stage_patch",
    description=(
        "Atomically copy an unpacked RomFS/ExeFS/cheat patch into a stopped managed session's "
        "isolated user/load directory. Pass the parent containing romfs/exefs/cheats. A second "
        "different active patch requires allow_multiple=true and a recorded reason. The default "
        "profile cannot be targeted; links and key, firmware, NAND, or save-like roots are "
        "rejected."
    ),
    annotations=ToolAnnotations(title="Stage Eden Session Patch", destructiveHint=True),
)
def stage_patch(
    session_id: str,
    application_id: str,
    patch_path: str,
    label: str | None = None,
    allow_multiple: bool = False,
    reason: str | None = None,
) -> dict[str, object]:
    return session_manager.stage_patch(
        session_id,
        application_id,
        patch_path,
        label=label,
        allow_multiple=allow_multiple,
        reason=reason,
    )


@mcp.tool(
    name="eden_inject_title_key",
    description=(
        "Atomically register one ROM title key by rights ID in a stopped managed session. "
        "The title key is write-only secret input: it is never returned. The default profile "
        "and ROM are not modified, and Eden consumes the mapping on the next session start."
    ),
    annotations=ToolAnnotations(
        title="Inject Eden Session Title Key",
        destructiveHint=True,
        idempotentHint=True,
    ),
)
def inject_title_key(
    session_id: str,
    rights_id: str,
    title_key: str,
    overwrite_existing: bool = False,
) -> dict[str, object]:
    return session_manager.inject_title_key(
        session_id,
        rights_id,
        title_key,
        overwrite_existing=overwrite_existing,
    )


@mcp.tool(
    name="eden_status",
    description="Get the managed Eden process, backend, screen, game paths, and capabilities.",
    annotations=ToolAnnotations(title="Eden Status", readOnlyHint=True),
)
def status(session_id: str | None = None) -> dict[str, object]:
    return _controller(session_id).status()


@mcp.tool(
    name="eden_get_capabilities",
    description=(
        "Return emulator-mcp-capabilities contract 1.0 for the selected session, including "
        "available, conditional, and unavailable launch/input/capture/diagnostic operations."
    ),
    annotations=ToolAnnotations(
        title="Get Eden Capabilities", readOnlyHint=True, idempotentHint=True
    ),
)
def get_capabilities(session_id: str | None = None) -> dict[str, object]:
    identifier = session_id or "default"
    return _controller(session_id).capability_manifest(session_id=identifier)


@mcp.resource(
    "emulator://eden/capabilities",
    name="eden-capabilities",
    title="Eden capability contract",
    description="Default-session emulator-mcp-capabilities contract 1.0",
    mime_type="application/json",
)
def capability_resource() -> str:
    return json.dumps(controller.capability_manifest(), ensure_ascii=False, indent=2)


@mcp.tool(
    name="eden_get_screen_size",
    description=(
        "Get the current Eden render coordinate space in pixels. Use these dimensions for touch "
        "coordinates when no screenshot has just been taken."
    ),
    annotations=ToolAnnotations(title="Eden Screen Size", readOnlyHint=True),
)
def get_screen_size(session_id: str | None = None) -> dict[str, int]:
    width, height = _controller(session_id).screen_size()
    return {"width": width, "height": height}


@mcp.tool(
    name="eden_press_key",
    description=(
        "Send a host keyboard key to Eden. The key is resolved through Eden's active input "
        "profile. Supported names include A-Z, 0-9, F1-F24, arrows, Enter, Escape, Space, Tab, "
        "Backspace, Delete, Home, End, PageUp/PageDown, Shift, Ctrl, Alt, and Meta."
    ),
    annotations=ToolAnnotations(title="Press Eden Key", destructiveHint=True),
)
def press_key(
    key: str,
    action: Literal["tap", "down", "up"] = "tap",
    hold_ms: int = 50,
    modifiers: list[str] | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).press_key(
        key,
        action=action,
        hold_ms=hold_ms,
        modifiers=modifiers,
    )


@mcp.tool(
    name="eden_press_button",
    description=(
        "Send a Nintendo Switch button directly to a player through Eden's virtual gamepad. "
        "Supported buttons are A/B/X/Y, L/R/ZL/ZR, Plus/Minus, D-pad directions, "
        "LStick/RStick, SL/SR, Home, and Capture. Requires the Eden control endpoint."
    ),
    annotations=ToolAnnotations(title="Press Eden Switch Button", destructiveHint=True),
)
def press_button(
    button: str,
    action: Literal["tap", "down", "up"] = "tap",
    hold_ms: int = 50,
    player: int = 0,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).press_button(
        button,
        action=action,
        hold_ms=hold_ms,
        player=player,
    )


@mcp.tool(
    name="eden_run_input_script",
    description=(
        "Run a validated sequence of waits, key/button actions, Switch button chords, touches, "
        "and visual-change checkpoints. Held inputs are released after failures and by default at "
        "normal completion. Analog steps are rejected until the control protocol supports them."
    ),
    annotations=ToolAnnotations(title="Run Eden Input Script", destructiveHint=True),
)
def run_input_script(
    steps: list[dict[str, object]],
    release_at_end: bool = True,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).run_input_script(
        steps,
        release_at_end=release_at_end,
    )


@mcp.tool(
    name="eden_touch_screen",
    description=(
        "Touch Eden at screenshot pixel coordinates. Supports tap, long_press, swipe, down, move, "
        "and up. For swipe, provide end_x and end_y. source_width/source_height should match the "
        "screenshot used to choose coordinates; if omitted, the current render size is used."
    ),
    annotations=ToolAnnotations(title="Touch Eden Screen", destructiveHint=True),
)
def touch_screen(
    x: float,
    y: float,
    action: Literal["tap", "long_press", "swipe", "down", "move", "up"] = "tap",
    end_x: float | None = None,
    end_y: float | None = None,
    duration_ms: int = 100,
    finger_id: int = 0,
    source_width: int | None = None,
    source_height: int | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).touch(
        x,
        y,
        action=action,
        end_x=end_x,
        end_y=end_y,
        duration_ms=duration_ms,
        finger_id=finger_id,
        source_width=source_width,
        source_height=source_height,
    )


@mcp.tool(
    name="eden_take_screenshot",
    description=(
        "Capture the current Eden render surface and return it as a PNG image. Optionally save a "
        "copy to an absolute or relative .png path. Use the returned image's pixel dimensions for "
        "subsequent touch coordinates. Do not cache screenshots."
    ),
    annotations=ToolAnnotations(title="Take Eden Screenshot"),
)
def take_screenshot(save_to: str | None = None, session_id: str | None = None):
    selected = _controller(session_id)
    try:
        data, saved_path = selected.screenshot(save_to=save_to)
        width, height = selected.screen_size()
    except (OSError, TimeoutError, EdenControlProtocolError, EdenNotRunningError) as exc:
        return [
            json.dumps(
                selected.terminal_control_failure("screenshot", exc),
                ensure_ascii=False,
            )
        ]
    metadata = {
        "mime_type": "image/png",
        "width": width,
        "height": height,
        "saved_to": str(saved_path) if saved_path else None,
        "bytes": len(data),
    }
    return [json.dumps(metadata, ensure_ascii=False), Image(data=data, format="PNG")]


@mcp.tool(
    name="eden_capture_sequence",
    description=(
        "Capture 2-12 native frames over time and report perceptual differences, sampled frame "
        "hashes, and frozen/periodic/moving classification for visual loop evidence."
    ),
    annotations=ToolAnnotations(title="Capture Eden Frame Sequence", readOnlyHint=True),
)
def capture_sequence(
    count: int = 4,
    interval_ms: int = 1_000,
    threshold: float = 0.01,
    include_images: bool = True,
    session_id: str | None = None,
):
    metadata, frames = _controller(session_id).capture_sequence(
        count=count,
        interval_ms=interval_ms,
        threshold=threshold,
    )
    total_bytes = sum(len(frame) for frame in frames)
    images_included = include_images and total_bytes <= 24 * 1024 * 1024
    metadata["images_included"] = images_included
    metadata["image_payload_bytes"] = total_bytes if images_included else 0
    return [
        json.dumps(metadata, ensure_ascii=False),
        *([Image(data=frame, format="PNG") for frame in frames] if images_included else []),
    ]


@mcp.tool(
    name="eden_get_logs",
    description=(
        "Read the tail of Eden's eden_log.txt. Optionally return only lines containing a "
        "case-insensitive substring. This also works after Eden exits."
    ),
    annotations=ToolAnnotations(title="Get Eden Logs", readOnlyHint=True),
)
def get_logs(
    tail_lines: int = 200,
    contains: str | None = None,
    cursor: str | None = None,
    minimum_level: Literal[
        "trace", "debug", "info", "notice", "warning", "error", "critical", "unknown"
    ] = "trace",
    max_bytes: int = 1_000_000,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).get_logs(
        tail_lines=tail_lines,
        contains=contains,
        cursor=cursor,
        minimum_level=minimum_level,
        max_bytes=max_bytes,
    )


@mcp.tool(
    name="eden_diagnose_game_issue",
    description=(
        "Collect a bounded, shareable gameplay failure report with process context, detailed "
        "logs, repeated-message analysis, surrounding event context, and heuristic hints for "
        "game load, patch loop, video loop, or missing patch/localization output. Partial results "
        "are returned when status or log flushing fails."
    ),
    annotations=ToolAnnotations(
        title="Diagnose Eden Gameplay Issue", readOnlyHint=True, idempotentHint=True
    ),
)
def diagnose_game_issue(
    focus: Literal[
        "all", "game_load_failure", "patch_loop", "video_loop", "patch_not_applied"
    ] = "all",
    tail_lines: int = 2_000,
    context_lines: int = 2,
    max_events: int = 100,
    max_bytes: int = 2_000_000,
    session_id: str | None = None,
) -> dict[str, object]:
    report = _controller(session_id).diagnose_game_issue(
        focus=focus,
        tail_lines=tail_lines,
        context_lines=context_lines,
        max_events=max_events,
        max_bytes=max_bytes,
    )
    report["sessionId"] = session_id or "default"
    report["runtime"] = {
        "configuredBackend": report.get("status", {}).get("backend")
        if isinstance(report.get("status"), dict)
        else None
    }
    return report


@mcp.tool(
    name="eden_export_diagnostics",
    description=(
        "Export a bounded, path-redacted ZIP containing a diagnostic report, structured log "
        "entries, manifest hashes, and an optional screenshot. Keys, firmware, game content, "
        "patches, saves, configuration, environment variables, and tokens are excluded."
    ),
    annotations=ToolAnnotations(title="Export Eden Diagnostics"),
)
def export_diagnostics(
    focus: Literal[
        "all", "game_load_failure", "patch_loop", "video_loop", "patch_not_applied"
    ] = "all",
    tail_lines: int = 2_000,
    context_lines: int = 2,
    max_events: int = 100,
    max_bytes: int = 2_000_000,
    include_screenshot: bool = False,
    redact_paths: bool = True,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).export_diagnostics(
        focus=focus,
        tail_lines=tail_lines,
        context_lines=context_lines,
        max_events=max_events,
        max_bytes=max_bytes,
        include_screenshot=include_screenshot,
        redact_paths=redact_paths,
    )


@mcp.tool(
    name="eden_get_runtime_metrics",
    description=(
        "Sample control status and summarize bounded FPS, frame-time, shader, and video signals "
        "from current runtime evidence. Unavailable counters are returned as null."
    ),
    annotations=ToolAnnotations(
        title="Get Eden Runtime Metrics", readOnlyHint=True, idempotentHint=True
    ),
)
def get_runtime_metrics(
    sample_ms: int = 1_000,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).runtime_metrics(sample_ms=sample_ms)


@mcp.tool(
    name="eden_advise_compatibility",
    description=(
        "Return ranked, reversible compatibility experiments from current diagnostics and metrics. "
        "This tool never changes emulator settings."
    ),
    annotations=ToolAnnotations(
        title="Advise Eden Compatibility", readOnlyHint=True, idempotentHint=True
    ),
)
def advise_compatibility(
    focus: Literal[
        "all", "game_load_failure", "patch_loop", "video_loop", "patch_not_applied"
    ] = "all",
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).compatibility_advice(focus=focus)


@mcp.tool(
    name="eden_list_artifacts",
    description="List only diagnostic artifacts generated by Eden MCP and their bounded sizes.",
    annotations=ToolAnnotations(
        title="List Eden Diagnostic Artifacts", readOnlyHint=True, idempotentHint=True
    ),
)
def list_artifacts(session_id: str | None = None) -> dict[str, object]:
    return _controller(session_id).list_artifacts()


@mcp.tool(
    name="eden_cleanup_artifacts",
    description=(
        "Apply retention only to Eden MCP diagnostic bundle names. Defaults to dry-run; game, "
        "profile, patch, save, key, firmware, and arbitrary user files are outside scope."
    ),
    annotations=ToolAnnotations(title="Clean Eden Diagnostic Artifacts", destructiveHint=True),
)
def cleanup_artifacts(
    older_than_days: int = 30,
    keep_latest: int = 5,
    dry_run: bool = True,
    session_id: str | None = None,
) -> dict[str, object]:
    return _controller(session_id).cleanup_artifacts(
        older_than_days=older_than_days,
        keep_latest=keep_latest,
        dry_run=dry_run,
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
