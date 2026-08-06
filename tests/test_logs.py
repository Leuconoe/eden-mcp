from pathlib import Path

import pytest

from eden_mcp.logs import (
    build_game_diagnostic,
    candidate_log_paths,
    parse_log_line,
    read_log_page,
    read_log_tail,
    resolve_log_path,
)


def test_read_log_tail_and_filter(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text(
        "[Info] boot\n[Warning] slow\n[Error] failed\n[Info] exit\n",
        encoding="utf-8",
    )

    result = read_log_tail(log, tail_lines=2)
    assert result.text == "[Error] failed\n[Info] exit"
    assert result.returned_lines == 2
    assert result.truncated is True

    filtered = read_log_tail(log, tail_lines=10, contains="info")
    assert filtered.text == "[Info] boot\n[Info] exit"


def test_read_log_validates_limits(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("ok", encoding="utf-8")
    with pytest.raises(ValueError, match="tail_lines"):
        read_log_tail(log, tail_lines=0)
    with pytest.raises(ValueError, match="max_bytes"):
        read_log_tail(log, max_bytes=100)


def test_opaque_log_cursor_returns_only_new_entries(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Info] first\n[Warning] second\n", encoding="utf-8")

    initial = read_log_page(log, limit=10)
    log.write_text(
        "[Info] first\n[Warning] second\n[Error] third\n",
        encoding="utf-8",
    )
    following = read_log_page(log, cursor=initial["next_cursor"], limit=10)

    assert [entry["message"] for entry in following["entries"]] == ["third"]
    assert following["cursor_reset"] is False
    assert "/" not in following["next_cursor"]


def test_opaque_log_cursor_reports_rotation(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Info] old\n", encoding="utf-8")
    initial = read_log_page(log)
    log.unlink()
    log.write_text("[Error] new\n", encoding="utf-8")

    following = read_log_page(log, cursor=initial["next_cursor"])

    assert following["cursor_reset"] is True
    assert following["cursor_reset_reason"] == "log_rotated"
    assert following["entries"][0]["message"] == "new"


def test_resolve_log_path_prefers_existing_portable_log(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "eden.exe"
    executable.write_bytes(b"")
    portable = tmp_path / "user" / "log" / "eden_log.txt"
    portable.parent.mkdir(parents=True)
    portable.write_text("portable", encoding="utf-8")

    assert resolve_log_path(None, executable) == portable.resolve()
    assert portable in candidate_log_paths(executable)


def test_parse_native_and_simple_log_lines() -> None:
    native = parse_log_line(
        "[   1.317989] Loader <Info> core/file_sys/patch_manager.cpp:694:PatchRomFS: "
        "RomFS: Update applied successfully",
        7,
    )
    assert native.timestamp == "1.317989"
    assert native.category == "Loader"
    assert native.level == "info"
    assert native.source == "core/file_sys/patch_manager.cpp:694:PatchRomFS"
    assert native.message == "RomFS: Update applied successfully"

    simple = parse_log_line("[Error] game failed", 8)
    assert simple.level == "error"
    assert simple.message == "game failed"

    unknown = parse_log_line("unstructured text", 9)
    assert unknown.level == "unknown"
    assert unknown.message == "unstructured text"


def test_diagnostic_classifies_four_common_failures(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text(
        "[ 1.0] Loader <Error> loader.cpp:10:Boot: NCA header is invalid\n"
        "[ 2.0] Loader <Error> patch.cpp:20:Apply: PatchRomFS failed, retrying 1\n"
        "[ 2.1] Loader <Error> patch.cpp:20:Apply: PatchRomFS failed, retrying 2\n"
        "[ 2.2] Loader <Error> patch.cpp:20:Apply: PatchRomFS failed, retrying 3\n"
        "[ 3.0] Video <Warning> video.cpp:30:Decode: NVDEC decoder failed, loop 1\n"
        "[ 3.1] Video <Warning> video.cpp:30:Decode: NVDEC decoder failed, loop 2\n"
        "[ 3.2] Video <Warning> video.cpp:30:Decode: NVDEC decoder failed, loop 3\n"
        "[ 4.0] Loader <Error> patch.cpp:40:Mount: LayeredFS localization mod missing\n",
        encoding="utf-8",
    )

    report = build_game_diagnostic(log, status={"running": True})
    hints = {item["category"]: item for item in report["observations"]["hints"]}

    assert set(hints) == {
        "game_load_failure",
        "patch_loop",
        "video_loop",
        "patch_not_applied",
    }
    assert hints["patch_loop"]["confidence"] == "high"
    assert hints["video_loop"]["confidence"] == "high"
    assert report["observations"]["logSummary"]["errorCount"] == 5
    assert report["observations"]["logSummary"]["warningCount"] == 3
    assert report["observations"]["events"][0]["context"]


def test_successful_patch_repetition_is_not_a_patch_loop(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text(
        "\n".join(
            f"[ {index}.0] Loader <Info> patch.cpp:10:PatchRomFS: "
            f"RomFS Update v0.{index}.0 applied successfully"
            for index in range(1, 5)
        ),
        encoding="utf-8",
    )

    report = build_game_diagnostic(log)
    categories = [item["category"] for item in report["observations"]["hints"]]
    assert "patch_loop" not in categories
    assert "patch_not_applied" not in categories

    focused = build_game_diagnostic(log, focus="patch_not_applied")
    hint = focused["observations"]["hints"][0]
    assert hint["confidence"] == "low"
    assert "rendered Korean" in hint["summary"]


def test_benign_firmware_warning_is_not_a_game_load_failure(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text(
        "[ 1.0] Service <Warning> core.cpp:10:GetFirmware: "
        "called, using hardcoded firmware version 22.5.0\n",
        encoding="utf-8",
    )

    report = build_game_diagnostic(log, status={"running": True})

    assert "game_load_failure" not in {
        item["category"] for item in report["observations"]["hints"]
    }


def test_diagnostic_uses_non_empty_rotated_log(tmp_path: Path) -> None:
    current = tmp_path / "eden_log.txt"
    current.write_text("", encoding="utf-8")
    rotated = tmp_path / "eden_log.txt.old.txt"
    rotated.write_text("[Error] boot failed", encoding="utf-8")

    report = build_game_diagnostic(current, focus="game_load_failure")

    assert report["logs"]["available"] is True
    assert report["logs"]["usedRotated"] is True
    assert report["logs"]["selectedPath"] == str(rotated.resolve())


def test_diagnostic_returns_partial_report_when_log_is_missing(tmp_path: Path) -> None:
    report = build_game_diagnostic(tmp_path / "missing.txt", focus="video_loop")

    assert report["logs"]["available"] is False
    assert "logs" in report["errors"]
    assert report["observations"]["hints"][0]["category"] == "video_loop"


def test_diagnostic_validates_limits(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("ok", encoding="utf-8")
    with pytest.raises(ValueError, match="focus"):
        build_game_diagnostic(log, focus="other")
    with pytest.raises(ValueError, match="context_lines"):
        build_game_diagnostic(log, context_lines=11)
    with pytest.raises(ValueError, match="max_events"):
        build_game_diagnostic(log, max_events=0)


def test_diagnostic_bounds_tail_and_marks_truncation(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("\n".join(f"[Info] line {index}" for index in range(20)), encoding="utf-8")

    report = build_game_diagnostic(log, tail_lines=3)

    assert report["logs"]["returnedLines"] == 3
    assert report["logs"]["truncated"] is True
    assert [entry["message"] for entry in report["logs"]["entries"]] == [
        "line 17",
        "line 18",
        "line 19",
    ]


def test_expected_update_without_mount_evidence_is_reported(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Info] game is running", encoding="utf-8")

    report = build_game_diagnostic(
        log,
        focus="patch_not_applied",
        status={"running": True, "update_path": "D:/games/update.nsp"},
    )
    hint = report["observations"]["hints"][0]

    assert hint["confidence"] == "medium"
    assert hint["evidence"][0] == "update_path=D:/games/update.nsp"
