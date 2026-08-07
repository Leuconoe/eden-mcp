import os
from collections import namedtuple
from pathlib import Path

import pytest

from eden_mcp.config import EdenConfig
from eden_mcp.errors import EdenMcpError
from eden_mcp.sessions import EdenSessionManager
from eden_mcp.session_storage import new_session_manifest, write_session_manifest


def _config(
    tmp_path: Path,
    *,
    max_sessions: int = 4,
    keep_latest: int = 3,
    retention_days: int = 7,
) -> EdenConfig:
    executable = tmp_path / "source" / "eden.exe"
    template = executable.parent / "user"
    config_dir = template / "config"
    config_dir.mkdir(parents=True)
    executable.write_bytes(b"eden")
    (template / "keys").mkdir()
    (template / "keys" / "prod.keys").write_text("key", encoding="utf-8")
    (config_dir / "qt-config.ini").write_text(
        "nand_directory=C:/old/nand\n"
        "sdmc_directory=C:/old/sdmc\n"
        "load_directory=C:/old/load\n"
        "dump_directory=C:/old/dump\n"
        "tas_directory=C:/old/tas\n"
        "Screenshots\\screenshot_path=C:/old/screenshots\n",
        encoding="utf-8",
    )
    return EdenConfig(
        executable=executable,
        profile_template=template,
        session_root=tmp_path / "sessions",
        max_sessions=max_sessions,
        session_retention_keep_latest=keep_latest,
        session_retention_days=retention_days,
    )


def test_create_list_and_remove_isolated_session(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    info = manager.create("alpha")

    session_dir = Path(str(info["session_dir"]))
    profile = session_dir / "user"
    assert info["state"] == "idle"
    assert (session_dir / "eden.exe").read_bytes() == b"eden"
    assert (profile / "keys" / "prod.keys").read_text(encoding="utf-8") == "key"
    ini = (profile / "config" / "qt-config.ini").read_text(encoding="utf-8")
    assert f"nand_directory={(profile / 'nand').as_posix()}" in ini
    assert f"Screenshots\\screenshot_path={(profile / 'screenshots').as_posix()}" in ini
    assert [item["session_id"] for item in manager.list()] == ["default", "alpha"]

    stopped = manager.stop("alpha", remove_profile=True)
    assert stopped["profile_removed"] is True
    assert not session_dir.exists()


def test_session_id_and_limit_validation(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path, max_sessions=1))
    with pytest.raises(ValueError, match="session_id"):
        manager.create("../escape")
    manager.create("one")
    with pytest.raises(EdenMcpError, match="limit"):
        manager.create("two")
    manager.stop("one", remove_profile=True)


def test_session_creation_fails_before_copy_when_disk_is_low(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr("eden_mcp.sessions.shutil.disk_usage", lambda _path: usage(10, 9, 1))
    manager = EdenSessionManager(_config(tmp_path))
    with pytest.raises(EdenMcpError, match="Insufficient space"):
        manager.create("lowdisk")
    assert not (tmp_path / "sessions" / "lowdisk").exists()


def test_session_creation_translates_disk_inspection_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_disk_usage(_path: Path) -> None:
        raise OSError("access denied")

    monkeypatch.setattr("eden_mcp.sessions.shutil.disk_usage", fail_disk_usage)
    manager = EdenSessionManager(_config(tmp_path))
    with pytest.raises(EdenMcpError, match="Could not inspect free space"):
        manager.create("nodisk")
    assert not (tmp_path / "sessions" / "nodisk").exists()


def test_stage_patch_copies_only_to_managed_session(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("patch-qa")
    source = tmp_path / "patch-source" / "romfs"
    source.mkdir(parents=True)
    (source / "script.bin").write_bytes(b"translated")

    result = manager.stage_patch(
        "patch-qa",
        "0100071022110000",
        source.parent,
        label="korean-v1",
    )

    destination = Path(result["destination"])
    assert destination == (
        tmp_path
        / "sessions"
        / "patch-qa"
        / "user"
        / "load"
        / "0100071022110000"
        / "korean-v1"
    ).resolve()
    assert (destination / "romfs" / "script.bin").read_bytes() == b"translated"
    assert manager.list()[1]["staged_patch_count"] == 1
    manager.stop("patch-qa", remove_profile=True)


def test_stopped_session_profiles_are_bounded_by_retention(tmp_path: Path) -> None:
    manager = EdenSessionManager(
        _config(tmp_path, keep_latest=1, retention_days=3_650)
    )
    manager.create("first")
    manager.stop("first")
    manager.create("second")
    stopped = manager.stop("second")

    assert stopped["storage_cleanup"]["sessions"] == ["first"]
    assert not (tmp_path / "sessions" / "first").exists()
    assert (tmp_path / "sessions" / "second").exists()


def test_external_live_manifest_counts_toward_session_limit(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path, max_sessions=1))
    external = tmp_path / "sessions" / "external"
    external.mkdir(parents=True)
    manifest = new_session_manifest("external", external)
    manifest.update(state="running", pid=os.getpid())
    write_session_manifest(external, manifest)

    with pytest.raises(EdenMcpError, match="another MCP process"):
        manager.create("blocked")

    assert not (tmp_path / "sessions" / "blocked").exists()


def test_protected_session_is_not_automatically_removed(tmp_path: Path) -> None:
    manager = EdenSessionManager(
        _config(tmp_path, keep_latest=0, retention_days=0)
    )
    manager.create("evidence")
    stopped = manager.stop("evidence", protect_profile=True)

    assert stopped["profile_protected"] is True
    assert stopped["storage_cleanup"]["matched"] == 0
    assert (tmp_path / "sessions" / "evidence").exists()


def test_duplicate_patch_content_reuses_existing_copy(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("dedupe")
    source = tmp_path / "patch" / "romfs"
    source.mkdir(parents=True)
    (source / "script.bin").write_bytes(b"same-content")

    first = manager.stage_patch(
        "dedupe", "0100071022110000", source.parent, label="first"
    )
    second = manager.stage_patch(
        "dedupe", "0100071022110000", source.parent, label="second"
    )

    assert first["reused"] is False
    assert second["reused"] is True
    assert second["destination"] == first["destination"]
    (source / "script.bin").write_bytes(b"changed-content")
    changed = manager.stage_patch(
        "dedupe", "0100071022110000", source.parent, label="changed"
    )
    assert changed["reused"] is False
    assert changed["destination"] != first["destination"]
    title_root = Path(first["destination"]).parent
    assert sorted(item.name for item in title_root.iterdir()) == ["changed", "first"]
    manager.stop("dedupe", remove_profile=True)


def test_stage_patch_rejects_default_and_sensitive_files(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("safe")
    source = tmp_path / "unsafe-patch"
    source.mkdir()
    (source / "prod.keys").write_text("secret", encoding="utf-8")

    with pytest.raises(EdenMcpError, match="isolated managed"):
        manager.stage_patch("default", "0100071022110000", source)
    with pytest.raises(EdenMcpError, match="sensitive"):
        manager.stage_patch("safe", "0100071022110000", source)

    assert not (tmp_path / "sessions" / "safe" / "user" / "load").exists()
    manager.stop("safe", remove_profile=True)
