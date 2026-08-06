from eden_mcp.runtime import build_compatibility_advice, extract_runtime_metrics


def test_runtime_metrics_extracts_performance_and_failure_signals() -> None:
    result = extract_runtime_metrics(
        "Render FPS: 59.8\n"
        "Render frametime=16.7 ms\n"
        "Shader pipeline compilation started\n"
        "Video NVDEC decoder failed\n"
    )

    assert result["fps"]["average"] == 59.8
    assert result["frame_time_ms"]["average"] == 16.7
    assert result["shader_event_count"] == 1
    assert result["video_failure_count"] == 1


def test_advisor_returns_reversible_video_and_patch_experiments() -> None:
    report = {
        "observations": {
            "hints": [
                {"category": "video_loop", "confidence": "high"},
                {"category": "patch_loop", "confidence": "medium"},
            ]
        }
    }
    metrics = {"logs": {"video_failure_count": 2, "shader_event_count": 0}}

    result = build_compatibility_advice(report, metrics)

    assert result["automatic_changes"] is False
    assert [item["id"] for item in result["experiments"]] == [
        "video-decoder-fallback",
        "single-patch-candidate",
    ]
    assert all(item["rollback"] for item in result["experiments"])
