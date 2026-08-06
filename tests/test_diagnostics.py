from pathlib import Path

from eden_mcp.config import EdenConfig
from eden_mcp.diagnostics import environment_report


def test_environment_report_for_ready_standalone_layout(tmp_path: Path) -> None:
    executable = tmp_path / "eden" / "eden.exe"
    profile = executable.parent / "user"
    (profile / "config").mkdir(parents=True)
    (profile / "keys").mkdir()
    (profile / "nand").mkdir()
    executable.write_bytes(b"eden")
    (profile / "config" / "qt-config.ini").write_text("[Data Storage]", encoding="utf-8")
    (profile / "keys" / "prod.keys").write_text("key", encoding="utf-8")
    games = tmp_path / "games"
    games.mkdir()

    report = environment_report(
        EdenConfig(
            executable=executable,
            profile_template=profile,
            session_root=tmp_path / "sessions",
            allowed_game_dirs=(games,),
        )
    )

    assert report["overall"] == "ok"
    assert report["control"] == {"probed": False, "required": False}
    statuses = {item["name"]: item["status"] for item in report["checks"]}
    assert statuses["executable"] == "ok"
    assert statuses["profile_keys"] == "ok"
    assert statuses["profile_nand"] == "ok"
    assert statuses["session_root"] == "ok"


def test_environment_report_collects_errors_instead_of_raising(tmp_path: Path) -> None:
    report = environment_report(
        EdenConfig(
            executable=tmp_path / "missing.exe",
            profile_template=tmp_path / "missing-profile",
            session_root=tmp_path / "sessions",
            allowed_game_dirs=(tmp_path / "missing-games",),
            require_control=True,
        )
    )
    assert report["overall"] == "error"
    assert any(
        item["name"] == "executable" and item["status"] == "error"
        for item in report["checks"]
    )
    assert any(
        item["name"] == "allowed_game_dir" and item["status"] == "error"
        for item in report["checks"]
    )
