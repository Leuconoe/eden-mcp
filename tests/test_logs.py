from pathlib import Path

import pytest

from eden_mcp.logs import candidate_log_paths, read_log_tail, resolve_log_path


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
