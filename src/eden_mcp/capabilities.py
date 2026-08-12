from __future__ import annotations

from typing import Any

CONTRACT_NAME = "emulator-mcp-capabilities"
CONTRACT_VERSION = "1.0"


def eden_capabilities(
    *,
    backend: str | None,
    running: bool,
    require_control: bool,
    session_id: str = "default",
) -> dict[str, Any]:
    control = backend == "eden-control"
    desktop = backend == "windows-desktop"
    control_state = "available" if control else "conditional" if require_control else "conditional"
    visual_state = "available" if control or desktop else "conditional"
    return {
        "contract": {"name": CONTRACT_NAME, "version": CONTRACT_VERSION},
        "emulator": {"id": "eden", "displayName": "Eden"},
        "session": {"id": session_id, "running": running},
        "backend": backend or ("eden-control-required" if require_control else "auto"),
        "operations": {
            "launch": {
                "base": "available",
                "update": control_state,
                "preflight": "available",
                "retryableLifecycle": "available",
            },
            "input": {
                "keyboard": visual_state,
                "buttons": control_state,
                "buttonChords": control_state,
                "analog": "unavailable",
                "touch": visual_state,
                "multiTouch": control_state,
                "scripts": control_state,
                "visualCheckpoints": control_state,
            },
            "capture": {
                "screenshot": visual_state,
                "sequence": visual_state,
                "visualLoopDetection": visual_state,
                "terminalFailureEvidence": "available",
            },
            "diagnostics": {
                "logs": "available",
                "opaqueLogCursor": "available",
                "gameIssueHeuristics": "available",
                "evidenceBundle": "available",
                "patchInspection": "available",
                "managedPatchStaging": "available",
                "singleActivePatchDefault": "available",
                "metrics": "available",
                "compatibilityAdvisor": "available",
                "artifactRetention": "available",
            },
            "sessions": {
                "managed": "available",
                "isolatedProfile": "available",
                "titleScopedReuse": "available",
                "defaultProfileSeeding": "available",
                "managedTitleKeyInjection": "available",
                "ownedProcessOnly": "available",
                "inactiveRetention": "available",
                "explicitRetentionApply": "available",
                "protectedProfiles": "available",
                "storageInventory": "available",
            },
        },
        "tools": {
            "createSession": "eden_create_session",
            "launch": "eden_start_game",
            "waitForState": "eden_wait_for_state",
            "preflight": "eden_validate_launch",
            "inputScript": "eden_run_input_script",
            "screenshot": "eden_take_screenshot",
            "captureSequence": "eden_capture_sequence",
            "logs": "eden_get_logs",
            "diagnostics": "eden_diagnose_game_issue",
            "evidenceBundle": "eden_export_diagnostics",
            "stagePatch": "eden_stage_patch",
            "injectTitleKey": "eden_inject_title_key",
            "runtimeMetrics": "eden_get_runtime_metrics",
            "compatibilityAdvisor": "eden_advise_compatibility",
            "sessionStorage": "eden_get_session_storage",
            "cleanupSessions": "eden_cleanup_sessions",
        },
        "limitations": [
            {
                "code": "analog_unavailable",
                "detail": "Analog-stick control is not present in Eden control protocol 2.",
            },
            {
                "code": "custom_build_for_full_control",
                "detail": "Update, direct Switch input, multi-touch, and native capture require "
                "the matching eden-control build.",
            },
        ],
    }
