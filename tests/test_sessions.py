import os
from collections import namedtuple
from pathlib import Path

import pytest

from eden_mcp.config import EdenConfig
from eden_mcp.errors import EdenMcpError
from eden_mcp.session_storage import new_session_manifest, write_session_manifest
from eden_mcp.sessions import EdenSessionManager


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
    firmware = template / "nand" / "system" / "Contents" / "registered"
    firmware.mkdir(parents=True)
    (firmware / "firmware.nca").write_bytes(b"firmware")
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
    assert (
        profile / "nand" / "system" / "Contents" / "registered" / "firmware.nca"
    ).read_bytes() == b"firmware"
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


def test_retention_is_previewed_until_cleanup_is_explicit(tmp_path: Path) -> None:
    manager = EdenSessionManager(
        _config(tmp_path, keep_latest=1, retention_days=3_650)
    )
    manager.create("first")
    manager.stop("first")
    manager.create("second")
    stopped = manager.stop("second")

    assert stopped["storage_cleanup"]["sessions"] == ["first"]
    assert stopped["storage_cleanup"]["dry_run"] is True
    assert stopped["storage_cleanup"]["automatic_apply"] is False
    assert (tmp_path / "sessions" / "first").exists()
    assert (tmp_path / "sessions" / "second").exists()

    cleaned = manager.cleanup_sessions(
        keep_latest=1,
        older_than_days=3_650,
        dry_run=False,
    )
    assert cleaned["sessions"] == ["first"]
    assert not (tmp_path / "sessions" / "first").exists()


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
    with pytest.raises(EdenMcpError, match="already has 1 active patch"):
        manager.stage_patch(
            "dedupe", "0100071022110000", source.parent, label="changed"
        )
    with pytest.raises(ValueError, match="reason is required"):
        manager.stage_patch(
            "dedupe",
            "0100071022110000",
            source.parent,
            label="changed",
            allow_multiple=True,
        )
    changed = manager.stage_patch(
        "dedupe",
        "0100071022110000",
        source.parent,
        label="changed",
        allow_multiple=True,
        reason="side-by-side localization comparison",
    )
    assert changed["reused"] is False
    assert changed["allow_multiple"] is True
    assert changed["reason"] == "side-by-side localization comparison"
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


def test_stage_patch_rejects_a_component_directory_as_the_root(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("shape")
    component = tmp_path / "patch" / "romfs"
    component.mkdir(parents=True)
    (component / "script.bin").write_bytes(b"translated")

    with pytest.raises(EdenMcpError, match="parent directory"):
        manager.stage_patch("shape", "0100071022110000", component)

    assert not (tmp_path / "sessions" / "shape" / "user" / "load").exists()
    manager.stop("shape", remove_profile=True)


def test_title_scoped_create_reuses_one_canonical_session(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    application_id = "0100071022110000"

    created = manager.create(application_id=application_id)
    reused = manager.create(application_id="0100071022110800")

    assert created["session_id"] == f"title-{application_id}"
    assert created["application_id"] == application_id
    assert created["session_role"] == "canonical"
    assert created["reused"] is False
    assert created["profile_seed"] == {
        "kind": "configured_template",
        "has_prod_keys": True,
        "has_firmware": True,
    }
    assert reused["session_id"] == created["session_id"]
    assert reused["reused"] is True
    assert reused["reuse_source"] == "managed"
    assert [item.name for item in (tmp_path / "sessions").iterdir()] == [
        f"title-{application_id}"
    ]
    manager.stop(str(created["session_id"]), remove_profile=True)


def test_title_scoped_session_is_restored_after_stop(tmp_path: Path) -> None:
    config = _config(tmp_path)
    application_id = "0100071022110000"
    first_manager = EdenSessionManager(config)
    created = first_manager.create(application_id=application_id)
    session_id = str(created["session_id"])
    session_dir = Path(str(created["session_dir"]))
    marker = session_dir / "user" / "reuse-marker.bin"
    marker.write_bytes(b"retained")
    first_manager.inject_title_key(
        session_id,
        "00112233445566778899aabbccddeeff",
        "ffeeddccbbaa99887766554433221100",
    )
    first_manager.stop(session_id)

    second_manager = EdenSessionManager(config)
    restored = second_manager.create(application_id=application_id)

    assert restored["session_id"] == session_id
    assert restored["reused"] is True
    assert restored["reuse_source"] == "persisted"
    assert marker.read_bytes() == b"retained"
    assert (session_dir / "user" / "keys" / "title.keys").is_file()
    assert restored["profile_seed"]["has_prod_keys"] is True
    assert restored["profile_seed"]["has_firmware"] is True
    assert len(list((tmp_path / "sessions").iterdir())) == 1
    second_manager.stop(session_id, remove_profile=True)


def test_idle_canonical_session_cannot_be_claimed_by_another_manager(tmp_path: Path) -> None:
    config = _config(tmp_path)
    first_manager = EdenSessionManager(config)
    created = first_manager.create(application_id="0100071022110000")
    second_manager = EdenSessionManager(config)

    with pytest.raises(EdenMcpError, match="another live MCP process"):
        second_manager.create(application_id="0100071022110000")

    first_manager.stop(str(created["session_id"]), remove_profile=True)


def test_different_titles_are_isolated_and_force_new_requires_reason(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    first = manager.create(application_id="0100071022110000")
    second = manager.create(application_id="0100A5B00BDC6000")

    assert first["session_id"] != second["session_id"]
    with pytest.raises(ValueError, match="reason"):
        manager.create(application_id="0100071022110000", force_new=True)

    exception = manager.create(
        application_id="0100071022110000",
        force_new=True,
        reason="parallel clean-room comparison",
    )
    assert exception["session_role"] == "exception"
    assert exception["creation_reason"] == "parallel clean-room comparison"
    assert exception["session_id"] != first["session_id"]

    for item in (first, second, exception):
        manager.stop(str(item["session_id"]), remove_profile=True)


def test_no_argument_random_session_is_rejected_but_explicit_id_remains_compatible(
    tmp_path: Path,
) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    with pytest.raises(ValueError, match="application_id"):
        manager.create()

    explicit = manager.create("manual-diagnostic")
    assert explicit["application_id"] is None
    assert explicit["session_role"] == "explicit"
    manager.stop("manual-diagnostic", remove_profile=True)


def test_title_binding_rejects_cross_title_and_duplicate_owner(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    canonical = manager.create(application_id="0100071022110000")
    manager.create("legacy-manual")

    with pytest.raises(EdenMcpError, match="belongs to application"):
        manager.bind_title(str(canonical["session_id"]), "0100A5B00BDC6000")
    with pytest.raises(EdenMcpError, match="already has canonical session"):
        manager.bind_title("legacy-manual", "0100071022110000")

    bound = manager.bind_title("legacy-manual", "0100A5B00BDC6000")
    assert bound["application_id"] == "0100A5B00BDC6000"
    assert bound["session_role"] == "canonical"
    manager.stop(str(canonical["session_id"]), remove_profile=True)
    manager.stop("legacy-manual", remove_profile=True)


def test_patch_staging_cannot_cross_the_session_title_boundary(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    created = manager.create(application_id="0100071022110000")
    source = tmp_path / "other-title-patch" / "romfs"
    source.mkdir(parents=True)
    (source / "script.bin").write_bytes(b"other")

    with pytest.raises(EdenMcpError, match="belongs to application"):
        manager.stage_patch(
            str(created["session_id"]),
            "0100A5B00BDC6000",
            source.parent,
        )

    assert not (Path(str(created["profile_dir"])) / "load").exists()
    manager.stop(str(created["session_id"]), remove_profile=True)


def test_protected_or_externally_live_canonical_session_is_not_replaced(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    application_id = "0100071022110000"
    manager = EdenSessionManager(config)
    created = manager.create(application_id=application_id)
    session_id = str(created["session_id"])
    manager.stop(session_id, protect_profile=True)

    with pytest.raises(EdenMcpError, match="protected evidence"):
        manager.create(application_id=application_id)

    session_dir = Path(str(created["session_dir"]))
    manifest = new_session_manifest(
        session_id,
        session_dir,
        application_id=application_id,
        session_role="canonical",
    )
    manifest.update(state="running", pid=os.getpid(), protected=False)
    write_session_manifest(session_dir, manifest)
    with pytest.raises(EdenMcpError, match="another live MCP process"):
        manager.create(application_id=application_id)

    manifest.update(state="stopped", pid=None)
    write_session_manifest(session_dir, manifest)
    manager.cleanup_sessions(keep_latest=0, older_than_days=0, dry_run=False)


@pytest.mark.parametrize("missing", ["keys", "firmware"])
def test_incomplete_default_profile_is_rejected_before_copy(
    tmp_path: Path, missing: str
) -> None:
    config = _config(tmp_path)
    if missing == "keys":
        (config.profile_template / "keys" / "prod.keys").unlink()
    else:
        (
            config.profile_template
            / "nand"
            / "system"
            / "Contents"
            / "registered"
            / "firmware.nca"
        ).unlink()
    manager = EdenSessionManager(config)

    with pytest.raises(EdenMcpError, match="default Eden profile is incomplete"):
        manager.create(application_id="0100071022110000")

    assert not config.session_root.exists() or not any(config.session_root.iterdir())


def test_missing_configured_template_falls_back_to_effective_default_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "install" / "eden.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"eden")
    effective = tmp_path / "roaming" / "eden"
    (effective / "keys").mkdir(parents=True)
    (effective / "keys" / "prod.keys").write_text("key", encoding="utf-8")
    registered = effective / "nand" / "system" / "Contents" / "registered"
    registered.mkdir(parents=True)
    (registered / "firmware.nca").write_bytes(b"firmware")
    monkeypatch.setenv("EDEN_USER_DIR", str(effective))
    config = EdenConfig(
        executable=executable,
        profile_template=tmp_path / "missing-template",
        session_root=tmp_path / "sessions",
    )
    manager = EdenSessionManager(config)

    created = manager.create(application_id="0100071022110000")

    assert created["profile_seed"]["kind"] == "effective_default"
    profile = Path(str(created["profile_dir"]))
    assert (profile / "keys" / "prod.keys").is_file()
    assert (profile / "nand" / "system" / "Contents" / "registered").is_dir()
    manager.stop(str(created["session_id"]), remove_profile=True)


def test_incomplete_canonical_profile_is_not_replaced_by_a_duplicate(tmp_path: Path) -> None:
    config = _config(tmp_path)
    manager = EdenSessionManager(config)
    created = manager.create(application_id="0100071022110000")
    session_id = str(created["session_id"])
    manager.stop(session_id)
    (Path(str(created["profile_dir"])) / "keys" / "prod.keys").unlink()

    with pytest.raises(EdenMcpError, match="repair or remove this profile"):
        manager.create(application_id="0100071022110000")

    assert len(list(config.session_root.iterdir())) == 1
    manager.cleanup_sessions(keep_latest=0, older_than_days=0, dry_run=False)


def test_inject_title_key_creates_secret_free_mapping_and_is_idempotent(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("key-qa")
    rights_id = "00112233445566778899AABBCCDDEEFF"
    title_key = "FFEEDDCCBBAA99887766554433221100"

    created = manager.inject_title_key("key-qa", rights_id, title_key)
    destination = Path(str(created["destination"]))

    assert created == {
        "session_id": "key-qa",
        "rights_id": rights_id.lower(),
        "destination": str(destination),
        "created": True,
        "updated": False,
        "unchanged": False,
        "applies_on_next_start": True,
    }
    assert title_key not in repr(created)
    assert destination.read_text(encoding="utf-8") == (
        f"{rights_id.lower()} = {title_key.lower()}\n"
    )

    before = destination.stat().st_mtime_ns
    unchanged = manager.inject_title_key("key-qa", rights_id.lower(), title_key.lower())
    assert unchanged["unchanged"] is True
    assert destination.stat().st_mtime_ns == before
    manager.stop("key-qa", remove_profile=True)


def test_inject_title_key_refuses_conflict_then_overwrites_explicitly(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    info = manager.create("key-update")
    destination = Path(str(info["profile_dir"])) / "keys" / "title.keys"
    rights_id = "00112233445566778899aabbccddeeff"
    old_key = "0" * 32
    new_key = "1" * 32
    destination.write_text(
        f"# retained comment\n{rights_id.upper()} = {old_key}\nother = retained\n",
        encoding="utf-8",
    )

    with pytest.raises(EdenMcpError, match="overwrite_existing"):
        manager.inject_title_key("key-update", rights_id, new_key)

    updated = manager.inject_title_key(
        "key-update",
        rights_id,
        new_key,
        overwrite_existing=True,
    )
    assert updated["created"] is False
    assert updated["updated"] is True
    assert updated["unchanged"] is False
    assert destination.read_text(encoding="utf-8") == (
        f"# retained comment\n{rights_id} = {new_key}\nother = retained\n"
    )
    manager.stop("key-update", remove_profile=True)


@pytest.mark.parametrize(
    ("rights_id", "title_key", "field"),
    [
        ("short", "0" * 32, "rights_id"),
        ("0" * 32, "not-a-key", "title_key"),
    ],
)
def test_inject_title_key_validates_without_reflecting_secret(
    tmp_path: Path, rights_id: str, title_key: str, field: str
) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("key-invalid")

    with pytest.raises(ValueError, match=field) as raised:
        manager.inject_title_key("key-invalid", rights_id, title_key)

    assert rights_id not in str(raised.value)
    assert title_key not in str(raised.value)
    manager.stop("key-invalid", remove_profile=True)


def test_inject_title_key_rejects_default_and_running_session(tmp_path: Path) -> None:
    manager = EdenSessionManager(_config(tmp_path))
    manager.create("key-running")
    rights_id = "0" * 32
    title_key = "1" * 32

    with pytest.raises(EdenMcpError, match="isolated managed"):
        manager.inject_title_key("default", rights_id, title_key)

    controller = manager.controller_for("key-running")
    controller._process = namedtuple("Process", "poll")(lambda: None)
    try:
        with pytest.raises(EdenMcpError, match="Stop the managed session"):
            manager.inject_title_key("key-running", rights_id, title_key)
    finally:
        controller._process = None
    manager.stop("key-running", remove_profile=True)
