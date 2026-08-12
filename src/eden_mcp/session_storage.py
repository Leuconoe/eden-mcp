from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import ConfigurationError, EdenMcpError

SESSION_MANIFEST_NAME = ".eden-mcp-session.json"
SESSION_MANIFEST_VERSION = 1
SESSION_OWNER = "eden-mcp"
SESSION_ROLES = frozenset({"canonical", "exception", "explicit"})
_UNSET = object()


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def write_session_manifest(session_dir: Path, manifest: dict[str, Any]) -> None:
    target = session_dir / SESSION_MANIFEST_NAME
    temporary = target.with_name(f"{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)


def new_session_manifest(
    session_id: str,
    session_dir: Path,
    *,
    application_id: str | None = None,
    session_role: str | None = None,
    creation_reason: str | None = None,
    profile_seed_kind: str | None = None,
    profile_seed_has_prod_keys: bool | None = None,
    profile_seed_has_firmware: bool | None = None,
    manager_pid: int | None = None,
) -> dict[str, Any]:
    now = utc_now()
    manifest: dict[str, Any] = {
        "manifest_version": SESSION_MANIFEST_VERSION,
        "managed_by": SESSION_OWNER,
        "session_id": session_id,
        "state": "idle",
        "session_dir": str(session_dir),
        "profile_dir": str(session_dir / "user"),
        "created_at": now,
        "updated_at": now,
        "protected": False,
    }
    optional = {
        "application_id": application_id,
        "session_role": session_role,
        "creation_reason": creation_reason,
        "profile_seed_kind": profile_seed_kind,
        "profile_seed_has_prod_keys": profile_seed_has_prod_keys,
        "profile_seed_has_firmware": profile_seed_has_firmware,
        "manager_pid": manager_pid,
    }
    manifest.update({key: value for key, value in optional.items() if value is not None})
    return manifest


def read_session_manifest(session_dir: Path) -> dict[str, Any] | None:
    try:
        if session_dir.is_symlink() or not session_dir.is_dir():
            return None
        parsed = json.loads((session_dir / SESSION_MANIFEST_NAME).read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return None
        application_id = parsed.get("application_id")
        session_role = parsed.get("session_role")
        creation_reason = parsed.get("creation_reason")
        if (
            parsed.get("manifest_version") != SESSION_MANIFEST_VERSION
            or parsed.get("managed_by") != SESSION_OWNER
            or parsed.get("session_id") != session_dir.name
            or parsed.get("state") not in {"idle", "running", "stopped"}
            or not isinstance(parsed.get("created_at"), str)
            or not isinstance(parsed.get("updated_at"), str)
            or (
                application_id is not None
                and (
                    not isinstance(application_id, str)
                    or re.fullmatch(r"[0-9A-F]{16}", application_id) is None
                )
            )
            or (session_role is not None and session_role not in SESSION_ROLES)
            or (session_role in {"canonical", "exception"} and application_id is None)
            or (
                creation_reason is not None
                and (
                    not isinstance(creation_reason, str)
                    or not creation_reason.strip()
                    or len(creation_reason) > 200
                )
            )
            or (session_role == "exception" and creation_reason is None)
            or (
                parsed.get("profile_seed_kind") is not None
                and parsed.get("profile_seed_kind")
                not in {"configured_template", "effective_default"}
            )
            or (
                parsed.get("profile_seed_has_prod_keys") is not None
                and not isinstance(parsed.get("profile_seed_has_prod_keys"), bool)
            )
            or (
                parsed.get("profile_seed_has_firmware") is not None
                and not isinstance(parsed.get("profile_seed_has_firmware"), bool)
            )
            or (
                parsed.get("manager_pid") is not None
                and (
                    not isinstance(parsed.get("manager_pid"), int)
                    or isinstance(parsed.get("manager_pid"), bool)
                    or parsed.get("manager_pid") <= 0
                )
            )
        ):
            return None
        recorded = Path(str(parsed.get("session_dir", ""))).resolve(strict=False)
        if recorded != session_dir.resolve(strict=True):
            return None
        return parsed
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def update_session_manifest(
    session_dir: Path,
    *,
    state: str,
    protected: bool | None = None,
    pid: int | None = None,
    manager_pid: int | None | object = _UNSET,
) -> dict[str, Any]:
    manifest = read_session_manifest(session_dir)
    if manifest is None:
        raise EdenMcpError(f"Managed session ownership manifest is missing: {session_dir}")
    manifest["state"] = state
    manifest["updated_at"] = utc_now()
    if protected is not None:
        manifest["protected"] = protected
    if pid is None:
        manifest.pop("pid", None)
    else:
        manifest["pid"] = pid
    if manager_pid is not _UNSET:
        if manager_pid is None:
            manifest.pop("manager_pid", None)
        else:
            manifest["manager_pid"] = manager_pid
    write_session_manifest(session_dir, manifest)
    return manifest


def session_storage_report(
    root: Path,
    *,
    active_ids: set[str] | None = None,
    include_sizes: bool = True,
) -> dict[str, Any]:
    resolved_root = root.expanduser().resolve(strict=False)
    active = active_ids or set()
    entries: list[dict[str, Any]] = []
    if resolved_root.is_dir():
        for session_dir in sorted(resolved_root.iterdir(), key=lambda item: item.name.casefold()):
            if not session_dir.is_dir() or session_dir.is_symlink():
                continue
            manifest = read_session_manifest(session_dir)
            if manifest is None:
                classification = "legacy"
                entry: dict[str, Any] = {
                    "session_id": session_dir.name,
                    "directory": str(session_dir),
                    "classification": classification,
                    "reason": "No valid Eden MCP ownership manifest",
                    "updated_at": datetime.fromtimestamp(
                        session_dir.stat().st_mtime, UTC
                    ).isoformat(),
                }
            else:
                is_active = (
                    session_dir.name in active
                    or pid_alive(manifest.get("pid"))
                    or pid_alive(manifest.get("manager_pid"))
                )
                protected = bool(manifest.get("protected", False))
                if is_active:
                    classification = "active"
                elif protected:
                    classification = "protected"
                elif manifest["state"] == "stopped" or (
                    manifest["state"] == "running"
                    and isinstance(manifest.get("pid"), int)
                    and not pid_alive(manifest.get("pid"))
                ):
                    classification = "reclaimable"
                else:
                    classification = "unconfirmed"
                entry = {
                    "session_id": session_dir.name,
                    "directory": str(session_dir),
                    "classification": classification,
                    "state": manifest["state"],
                    "protected": protected,
                    "created_at": manifest["created_at"],
                    "updated_at": manifest["updated_at"],
                    "application_id": manifest.get("application_id"),
                    "session_role": manifest.get("session_role"),
                    "creation_reason": manifest.get("creation_reason"),
                }
            if include_sizes:
                entry["bytes"] = directory_size(session_dir)
            entries.append(entry)

    counts: dict[str, int] = {}
    for entry in entries:
        key = str(entry["classification"])
        counts[key] = counts.get(key, 0) + 1
    return {
        "root": str(resolved_root),
        "count": len(entries),
        "bytes": sum(int(entry.get("bytes", 0)) for entry in entries),
        "counts": counts,
        "entries": entries,
    }


def cleanup_session_storage(
    root: Path,
    *,
    active_ids: set[str] | None = None,
    keep_latest: int = 3,
    older_than_days: int = 7,
    dry_run: bool = True,
) -> dict[str, Any]:
    if keep_latest < 0 or older_than_days < 0:
        raise ValueError("keep_latest and older_than_days must be non-negative")
    report = session_storage_report(root, active_ids=active_ids, include_sizes=True)
    reclaimable = sorted(
        (
            entry
            for entry in report["entries"]
            if entry["classification"] == "reclaimable"
        ),
        key=lambda entry: (str(entry["updated_at"]), str(entry["session_id"])),
        reverse=True,
    )
    cutoff = datetime.now(UTC) - timedelta(days=older_than_days)
    candidates: list[dict[str, Any]] = []
    for index, entry in enumerate(reclaimable):
        updated = _parse_time(str(entry["updated_at"]))
        if index >= keep_latest or updated <= cutoff:
            candidates.append(entry)

    if not dry_run:
        for entry in candidates:
            remove_owned_session(Path(str(entry["directory"])), Path(str(report["root"])))

    return {
        "dry_run": dry_run,
        "keep_latest": keep_latest,
        "older_than_days": older_than_days,
        "matched": len(candidates),
        "bytes": sum(int(entry["bytes"]) for entry in candidates),
        "sessions": [str(entry["session_id"]) for entry in candidates],
        "entries": candidates,
        "legacy_skipped": report["counts"].get("legacy", 0),
        "protected_skipped": report["counts"].get("protected", 0),
        "active_skipped": report["counts"].get("active", 0),
    }


def remove_owned_session(session_dir: Path, root: Path) -> None:
    resolved_root = root.expanduser().resolve(strict=True)
    resolved = session_dir.expanduser().resolve(strict=True)
    if resolved.parent != resolved_root:
        raise ConfigurationError("Refusing to remove a directory outside EDEN_SESSION_ROOT")
    manifest = read_session_manifest(resolved)
    stale_running = bool(
        manifest
        and manifest.get("state") == "running"
        and isinstance(manifest.get("pid"), int)
        and not pid_alive(manifest.get("pid"))
    )
    if (
        manifest is None
        or (manifest["state"] != "stopped" and not stale_running)
        or manifest.get("protected")
        or pid_alive(manifest.get("pid"))
        or pid_alive(manifest.get("manager_pid"))
    ):
        raise EdenMcpError(f"Session is not an unprotected stopped Eden MCP profile: {resolved}")
    shutil.rmtree(resolved)


def directory_size(root: Path) -> int:
    total = 0
    for current, directories, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        directories[:] = [
            name for name in directories if not (current_path / name).is_symlink()
        ]
        for name in files:
            item = current_path / name
            if not item.is_symlink():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    return total


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pid_alive(value: object) -> bool:
    if not isinstance(value, int) or value <= 0:
        return False
    if os.name == "nt":
        # Unlike POSIX kill(pid, 0), Windows os.kill(pid, 0) terminates the
        # target process with exit code 0. Query a synchronization handle so
        # session inventory remains strictly read-only.
        import ctypes
        from ctypes import wintypes

        synchronize = 0x00100000
        wait_timeout = 0x00000102
        error_access_denied = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(synchronize, False, value)
        if not handle:
            return ctypes.get_last_error() == error_access_denied
        try:
            return kernel32.WaitForSingleObject(handle, 0) == wait_timeout
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(value, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True
