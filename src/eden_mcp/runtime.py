from __future__ import annotations

import re
from typing import Any

_FPS = re.compile(r"\b(?:fps|frames per second)\s*[:=]?\s*(\d+(?:\.\d+)?)", re.I)
_FRAME_TIME = re.compile(
    r"\b(?:frame\s*time|frametime)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*ms\b", re.I
)
_SHADER = re.compile(r"\b(?:shader|pipeline)\b.*\b(?:compil|build|cache|warm)", re.I)
_VIDEO = re.compile(r"\b(?:video|nvdec|ffmpeg|decoder|codec|demux)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:fail|error|invalid|timeout|stall|loop|unsupported)\w*\b", re.I)


def extract_runtime_metrics(text: str) -> dict[str, Any]:
    fps = [float(value) for value in _FPS.findall(text)]
    frame_times = [float(value) for value in _FRAME_TIME.findall(text)]
    lines = text.splitlines()
    shader_lines = [line for line in lines if _SHADER.search(line)]
    video_failures = [line for line in lines if _VIDEO.search(line) and _NEGATIVE.search(line)]
    return {
        "fps_samples": fps[-100:],
        "fps": _summary(fps),
        "frame_time_ms_samples": frame_times[-100:],
        "frame_time_ms": _summary(frame_times),
        "shader_event_count": len(shader_lines),
        "video_failure_count": len(video_failures),
        "shader_evidence": shader_lines[-5:],
        "video_evidence": video_failures[-5:],
    }


def build_compatibility_advice(
    report: dict[str, Any], runtime_metrics: dict[str, Any]
) -> dict[str, Any]:
    hints = report.get("observations", {}).get("hints", [])
    categories = {
        item.get("category")
        for item in hints
        if isinstance(item, dict) and item.get("confidence") != "low"
    }
    experiments: list[dict[str, Any]] = []
    log_metrics = runtime_metrics.get("logs", {})
    if "video_loop" in categories or log_metrics.get("video_failure_count", 0) > 0:
        experiments.append(
            _experiment(
                "video-decoder-fallback",
                "Try the emulator's software/video-decoder fallback for one isolated run.",
                "Video decoder errors or loop evidence were observed.",
                "May increase CPU usage and reduce playback performance.",
                "Restore the prior decoder setting after the comparison capture.",
            )
        )
    if log_metrics.get("shader_event_count", 0) >= 3:
        experiments.append(
            _experiment(
                "shader-warmup",
                "Allow a longer first-frame wait and compare a second launch after shader warm-up.",
                "Multiple shader or pipeline compilation/cache events were observed.",
                "The first run takes longer and cache behavior is game/driver specific.",
                "Remove only the test cache created for the isolated profile if a clean run "
                "is needed.",
            )
        )
    if "patch_loop" in categories:
        experiments.append(
            _experiment(
                "single-patch-candidate",
                "Use a fresh managed session and stage exactly one patch candidate.",
                "Patch retry/loop evidence was observed.",
                "Disabling other mods can change unrelated behavior.",
                "Return to the retained original session profile.",
            )
        )
    if "patch_not_applied" in categories:
        experiments.append(
            _experiment(
                "patch-title-and-language-check",
                "Validate normalized title ID, patch layout, language slot, and font glyph "
                "coverage.",
                "The expected patch/localization output was not proven.",
                "A successful mount still does not prove rendered Korean text.",
                "No setting is changed by this check.",
            )
        )
    if "game_load_failure" in categories:
        experiments.append(
            _experiment(
                "environment-before-overrides",
                "Run environment and content preflight before changing graphics compatibility "
                "options.",
                "A loader/startup failure is more likely than a rendering override issue.",
                "Changing graphics settings may hide the original evidence without fixing "
                "content setup.",
                "No setting is changed by this check.",
            )
        )
    if not experiments:
        experiments.append(
            _experiment(
                "collect-more-evidence",
                "Capture a frame sequence and a fresh diagnostic report at the failure point.",
                "No high-confidence rule matched the bounded evidence.",
                "Short captures may miss intermittent failures.",
                "No setting is changed by this check.",
            )
        )
    return {
        "advisor_version": "1.0",
        "automatic_changes": False,
        "evidence_categories": sorted(item for item in categories if isinstance(item, str)),
        "experiments": experiments,
        "disclaimer": (
            "Setting names and availability vary by emulator build. Verify each suggested control "
            "in the active build and change one variable per isolated comparison."
        ),
    }


def _summary(values: list[float]) -> dict[str, float | int] | None:
    if not values:
        return None
    return {
        "minimum": min(values),
        "maximum": max(values),
        "average": sum(values) / len(values),
        "samples": len(values),
    }


def _experiment(
    identifier: str,
    action: str,
    reason: str,
    tradeoff: str,
    rollback: str,
) -> dict[str, str]:
    return {
        "id": identifier,
        "action": action,
        "reason": reason,
        "tradeoff": tradeoff,
        "rollback": rollback,
    }
