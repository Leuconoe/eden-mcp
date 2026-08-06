from collections import namedtuple
from pathlib import Path

import pytest

from eden_mcp.config import EdenConfig
from eden_mcp.errors import EdenMcpError
from eden_mcp.sessions import EdenSessionManager


def _config(tmp_path: Path, *, max_sessions: int = 4) -> EdenConfig:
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
