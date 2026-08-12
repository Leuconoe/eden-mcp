import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from eden_mcp.session_storage import (
    cleanup_session_storage,
    new_session_manifest,
    session_storage_report,
    update_session_manifest,
    write_session_manifest,
)


def _owned(root: Path, session_id: str, *, protected: bool = False, age_days: int = 0) -> Path:
    directory = root / session_id
    (directory / "user").mkdir(parents=True)
    (directory / "user" / "data.bin").write_bytes(b"data")
    manifest = new_session_manifest(session_id, directory)
    manifest["state"] = "stopped"
    manifest["protected"] = protected
    manifest["updated_at"] = (datetime.now(UTC) - timedelta(days=age_days)).isoformat()
    write_session_manifest(directory, manifest)
    return directory


def test_inventory_classifies_owned_protected_active_and_legacy(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    _owned(root, "old", age_days=10)
    _owned(root, "protected", protected=True, age_days=10)
    active = _owned(root, "active", age_days=10)
    update_session_manifest(active, state="idle")
    (root / "legacy" / "user").mkdir(parents=True)

    report = session_storage_report(root, active_ids={"active"})

    assert report["counts"] == {
        "active": 1,
        "legacy": 1,
        "reclaimable": 1,
        "protected": 1,
    }
    assert report["bytes"] > 0


def test_cleanup_is_dry_run_and_never_removes_protected_or_legacy(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    old = _owned(root, "old", age_days=10)
    protected = _owned(root, "protected", protected=True, age_days=10)
    legacy = root / "legacy"
    legacy.mkdir(parents=True)

    preview = cleanup_session_storage(root, keep_latest=0, older_than_days=0)
    assert preview["dry_run"] is True
    assert preview["sessions"] == ["old"]
    assert old.exists()

    applied = cleanup_session_storage(
        root,
        keep_latest=0,
        older_than_days=0,
        dry_run=False,
    )
    assert applied["sessions"] == ["old"]
    assert not old.exists()
    assert protected.exists()
    assert legacy.exists()


def test_live_pid_is_never_reclaimable_even_with_stopped_state(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    directory = _owned(root, "live", age_days=30)
    manifest = new_session_manifest("live", directory)
    manifest.update(
        state="stopped",
        pid=os.getpid(),
        updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat(),
    )
    write_session_manifest(directory, manifest)

    report = session_storage_report(root)
    cleanup = cleanup_session_storage(
        root,
        keep_latest=0,
        older_than_days=0,
        dry_run=False,
    )

    assert report["entries"][0]["classification"] == "active"
    assert cleanup["matched"] == 0
    assert directory.exists()


def test_live_manager_claim_keeps_an_idle_profile_active(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    directory = _owned(root, "claimed", age_days=30)
    manifest = new_session_manifest("claimed", directory, manager_pid=os.getpid())
    manifest["state"] = "idle"
    write_session_manifest(directory, manifest)

    report = session_storage_report(root)
    cleanup = cleanup_session_storage(
        root,
        keep_latest=0,
        older_than_days=0,
        dry_run=False,
    )

    assert report["entries"][0]["classification"] == "active"
    assert cleanup["matched"] == 0
    assert directory.exists()


def test_dead_running_pid_is_reclaimable_after_an_mcp_crash(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    directory = _owned(root, "crashed", age_days=30)
    manifest = new_session_manifest("crashed", directory)
    manifest.update(
        state="running",
        pid=2_147_000_000,
        updated_at=(datetime.now(UTC) - timedelta(days=30)).isoformat(),
    )
    write_session_manifest(directory, manifest)

    report = session_storage_report(root)
    assert report["entries"][0]["classification"] == "reclaimable"
    cleanup = cleanup_session_storage(root, keep_latest=0, older_than_days=0, dry_run=False)

    assert cleanup["sessions"] == ["crashed"]
    assert not directory.exists()
