from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import EdenConfig
from .content import inspect_patch_path, normalize_application_id
from .controller import EdenController
from .errors import ConfigurationError, EdenMcpError
from .session_storage import (
    cleanup_session_storage,
    new_session_manifest,
    read_session_manifest,
    remove_owned_session,
    session_storage_report,
    update_session_manifest,
    write_session_manifest,
)

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
PATCH_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SENSITIVE_PATCH_NAMES = frozenset({"prod.keys", "title.keys", "console.keys"})
SENSITIVE_PATCH_ROOTS = frozenset({"keys", "nand", "firmware", "saves"})


class EdenSessionManager:
    """Own independent Eden controllers backed by cloned portable profiles."""

    def __init__(self, config: EdenConfig | None = None) -> None:
        self.config = config or EdenConfig.from_env()
        self.default = EdenController(self.config)
        self._sessions: dict[str, EdenController] = {}
        self._profiles: dict[str, Path] = {}
        self._lock = threading.RLock()
        atexit.register(self.close)

    def controller_for(self, session_id: str | None = None) -> EdenController:
        if session_id in {None, "default"}:
            return self.default
        with self._lock:
            try:
                return self._sessions[session_id]
            except KeyError as exc:
                raise EdenMcpError(f"Unknown Eden session: {session_id}") from exc

    def create(self, session_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            identifier = session_id or uuid.uuid4().hex[:8]
            self._validate_id(identifier)
            if identifier == "default" or identifier in self._sessions:
                raise EdenMcpError(f"Eden session already exists or is reserved: {identifier}")
            if len(self._sessions) >= self.config.max_sessions:
                raise EdenMcpError(f"Managed session limit reached ({self.config.max_sessions})")

            executable = self.config.resolve_executable()
            template = self.config.resolve_profile_template()
            root = self.config.session_root.expanduser().resolve(strict=False)
            try:
                root.mkdir(parents=True, exist_ok=True)
                root = root.resolve(strict=True)
            except OSError as exc:
                raise EdenMcpError(f"Could not prepare Eden session root {root}: {exc}") from exc
            session_dir = (root / identifier).resolve(strict=False)
            if session_dir.parent != root:
                raise ConfigurationError("Managed session path escaped EDEN_SESSION_ROOT")
            if template == root or root in template.parents or template in root.parents:
                raise ConfigurationError(
                    "EDEN_PROFILE_TEMPLATE and EDEN_SESSION_ROOT cannot contain one another"
                )
            storage_cleanup = self._auto_cleanup()
            active_count = session_storage_report(
                root,
                active_ids=set(self._sessions),
                include_sizes=False,
            )["counts"].get("active", 0)
            if active_count >= self.config.max_sessions:
                raise EdenMcpError(
                    f"Managed session limit reached ({self.config.max_sessions}); "
                    "another MCP process may own an active session"
                )
            if session_dir.exists():
                raise EdenMcpError(f"Managed session directory already exists: {session_dir}")

            template_bytes = self._directory_size(template)
            reserve_bytes = self.config.session_min_free_mb * 1024 * 1024
            try:
                free_bytes = shutil.disk_usage(root).free
            except OSError as exc:
                raise EdenMcpError(
                    f"Could not inspect free space for Eden session root {root}: {exc}"
                ) from exc
            if free_bytes < template_bytes + reserve_bytes:
                required_mb = (template_bytes + reserve_bytes + 1024 * 1024 - 1) // (1024 * 1024)
                free_mb = free_bytes // (1024 * 1024)
                raise EdenMcpError(
                    f"Insufficient space for an isolated Eden profile: need about "
                    f"{required_mb} MiB including reserve, have {free_mb} MiB free at {root}"
                )

            profile = session_dir / "user"
            session_executable = session_dir / executable.name
            created = False
            try:
                session_dir.mkdir()
                created = True
                try:
                    os.link(executable, session_executable)
                except OSError:
                    shutil.copy2(executable, session_executable)
                shutil.copytree(template, profile)
                self._rewrite_profile_paths(profile)
                write_session_manifest(
                    session_dir,
                    new_session_manifest(identifier, session_dir),
                )
            except Exception:
                if created:
                    shutil.rmtree(session_dir, ignore_errors=True)
                raise

            session_config = self.config.with_executable(session_executable)
            controller = EdenController(session_config)
            self._sessions[identifier] = controller
            self._profiles[identifier] = session_dir
            return {
                **self._session_info(identifier, controller),
                "storage_cleanup": storage_cleanup,
            }

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            current = [
                self._session_info("default", self.default),
                *[
                    self._session_info(identifier, controller)
                    for identifier, controller in self._sessions.items()
                ],
            ]
            known = {str(item["session_id"]) for item in current}
            root = self.config.session_root.expanduser().resolve(strict=False)
            if root.is_dir():
                for session_dir in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
                    if (
                        session_dir.name in known
                        or not session_dir.is_dir()
                        or session_dir.is_symlink()
                    ):
                        continue
                    manifest = read_session_manifest(session_dir)
                    if manifest is None:
                        continue
                    current.append(self._persisted_session_info(session_dir, manifest))
            return current

    def stage_patch(
        self,
        session_id: str,
        application_id: str,
        patch_path: str | os.PathLike[str],
        *,
        label: str | None = None,
    ) -> dict[str, Any]:
        """Atomically copy a patch into one stopped, MCP-managed portable profile."""
        if session_id == "default":
            raise EdenMcpError("Patch staging is restricted to isolated managed sessions")
        with self._lock:
            controller = self.controller_for(session_id)
            if controller.is_running:
                raise EdenMcpError("Stop the managed session before staging a patch")
            if not re.fullmatch(r"[0-9A-Fa-f]{16}", application_id):
                raise ValueError("application_id must be exactly 16 hexadecimal digits")
            normalized_id = normalize_application_id(application_id)
            if label is not None and not PATCH_LABEL.fullmatch(label):
                raise ValueError(
                    "label must be 1-64 letters, digits, dots, underscores, or hyphens"
                )

            source = Path(patch_path).expanduser().resolve(strict=True)
            if not source.is_dir():
                raise ValueError(f"Patch path must be a directory: {source}")
            roots = self.config.allowed_game_dirs
            if roots and not any(source == root or root in source.parents for root in roots):
                raise PermissionError("Patch path is outside EDEN_ALLOWED_GAME_DIRS")

            session_dir = self._profiles[session_id].resolve(strict=True)
            if (
                source == session_dir
                or session_dir in source.parents
                or source in session_dir.parents
            ):
                raise EdenMcpError("Patch source and managed session directories cannot overlap")
            self._validate_patch_tree(source)
            checks: list[dict[str, str]] = []
            inspection = inspect_patch_path(source, normalized_id, checks, True)
            errors = [item for item in checks if item["status"] == "error"]
            if errors:
                raise EdenMcpError(
                    "Patch preflight failed: "
                    + "; ".join(f"{item['name']}: {item['detail']}" for item in errors)
                )

            source_bytes = self._directory_size(source)
            reserve_bytes = self.config.session_min_free_mb * 1024 * 1024
            free_bytes = shutil.disk_usage(session_dir).free
            if free_bytes < source_bytes + reserve_bytes:
                raise EdenMcpError(
                    f"Insufficient space to stage patch: need {source_bytes + reserve_bytes} "
                    f"bytes including reserve, have {free_bytes}"
                )

            content_sha256 = self._tree_fingerprint(source)
            title_root = (session_dir / "user" / "load" / normalized_id).resolve(strict=False)
            manifest_dir = session_dir / ".eden-mcp" / "content-sets"
            duplicate = self._find_duplicate_patch(
                manifest_dir,
                title_root,
                normalized_id,
                content_sha256,
            )
            if duplicate is not None:
                return {
                    "session_id": session_id,
                    "application_id": normalized_id,
                    "label": duplicate["label"],
                    "destination": duplicate["destination"],
                    "manifest_path": duplicate["manifest_path"],
                    "files": duplicate.get("files", inspection["files"]),
                    "bytes": duplicate.get("bytes", source_bytes),
                    "content_sha256": content_sha256,
                    "recognized_components": duplicate.get(
                        "recognized_components", inspection.get("recognized_components", [])
                    ),
                    "active_patch_count": self._active_patch_count(title_root),
                    "restart_required": False,
                    "warnings": [item for item in checks if item["status"] == "warning"],
                    "reused": True,
                }

            identifier = label or (
                f"mcp-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            )
            destination = (title_root / identifier).resolve(strict=False)
            if destination.parent != title_root:
                raise ConfigurationError("Patch destination escaped the managed title directory")
            if destination.exists():
                raise EdenMcpError(f"A staged patch with this label already exists: {identifier}")
            if os.name == "nt":
                longest_destination = max(
                    (
                        len(str(destination / item.relative_to(source)))
                        for item in source.rglob("*")
                    ),
                    default=len(str(destination)),
                )
                if longest_destination > 240:
                    raise EdenMcpError(
                        "Patch destination path is too long for reliable Windows runtime access "
                        f"({longest_destination} characters). Use a shorter session ID, patch "
                        "label, or session_root."
                    )

            title_root.mkdir(parents=True, exist_ok=True)
            temporary = title_root / f".staging-{uuid.uuid4().hex}"
            manifest_path = manifest_dir / f"{identifier}.json"
            manifest_temporary = manifest_path.with_name(
                f"{manifest_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            manifest = {
                "manifest_version": 1,
                "session_id": session_id,
                "application_id": normalized_id,
                "label": identifier,
                "source": str(source),
                "destination": str(destination),
                "bytes": source_bytes,
                "content_sha256": content_sha256,
                "files": inspection["files"],
                "recognized_components": inspection.get("recognized_components", []),
                "created_at": datetime.now(UTC).isoformat(),
            }
            try:
                shutil.copytree(source, temporary)
                manifest_dir.mkdir(parents=True, exist_ok=True)
                manifest_temporary.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                # Publish the manifest before the directory rename.  A crash
                # after either publish step leaves a recoverable, verifiable
                # record instead of an untracked patch tree.
                manifest_temporary.replace(manifest_path)
                self._rename_with_retry(temporary, destination)
            except Exception:
                if temporary.exists() and temporary.parent == title_root:
                    shutil.rmtree(temporary)
                if destination.exists() and destination.parent == title_root:
                    shutil.rmtree(destination)
                manifest_temporary.unlink(missing_ok=True)
                manifest_path.unlink(missing_ok=True)
                raise

            return {
                "session_id": session_id,
                "application_id": normalized_id,
                "label": identifier,
                "destination": str(destination),
                "manifest_path": str(manifest_path),
                "files": inspection["files"],
                "bytes": source_bytes,
                "content_sha256": content_sha256,
                "recognized_components": inspection.get("recognized_components", []),
                "active_patch_count": self._active_patch_count(title_root),
                "restart_required": False,
                "warnings": [item for item in checks if item["status"] == "warning"],
                "reused": False,
            }

    def stop(
        self,
        session_id: str,
        *,
        remove_profile: bool = False,
        protect_profile: bool = False,
    ) -> dict[str, Any]:
        if session_id == "default":
            raise EdenMcpError("Use eden_stop for the default session")
        if remove_profile and protect_profile:
            raise ValueError("protect_profile cannot be true when remove_profile is true")
        with self._lock:
            controller = self.controller_for(session_id)
            stopped = controller.stop()
            session_dir = self._profiles[session_id]
            del self._sessions[session_id]
            del self._profiles[session_id]
            removed = False
            if remove_profile:
                update_session_manifest(session_dir, state="stopped")
                self._remove_session_dir(session_dir)
                removed = True
            else:
                update_session_manifest(
                    session_dir,
                    state="stopped",
                    protected=protect_profile,
                )
            storage_cleanup = self._auto_cleanup()
            return {
                "session_id": session_id,
                "state": "stopped",
                "session_dir": str(session_dir),
                "profile_removed": removed,
                "profile_protected": protect_profile and not removed,
                "storage_cleanup": storage_cleanup,
                **stopped,
            }

    def record_running(self, session_id: str | None) -> None:
        if session_id in {None, "default"}:
            return
        with self._lock:
            controller = self.controller_for(session_id)
            pid = controller._process.pid if controller.is_running and controller._process else None
            update_session_manifest(
                self._profiles[session_id],
                state="running" if controller.is_running else "idle",
                pid=pid,
            )

    def storage_report(self) -> dict[str, Any]:
        with self._lock:
            return session_storage_report(
                self.config.session_root,
                active_ids=set(self._sessions),
            )

    def cleanup_sessions(
        self,
        *,
        keep_latest: int | None = None,
        older_than_days: int | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            return cleanup_session_storage(
                self.config.session_root,
                active_ids=set(self._sessions),
                keep_latest=(
                    self.config.session_retention_keep_latest
                    if keep_latest is None
                    else keep_latest
                ),
                older_than_days=(
                    self.config.session_retention_days
                    if older_than_days is None
                    else older_than_days
                ),
                dry_run=dry_run,
            )

    def close(self) -> None:
        with self._lock:
            self.default.stop()
            for identifier, controller in tuple(self._sessions.items()):
                controller.stop()
                with suppress(Exception):
                    update_session_manifest(
                        self._profiles[identifier],
                        state="stopped",
                    )

    def _session_info(self, identifier: str, controller: EdenController) -> dict[str, Any]:
        session_dir = self._profiles.get(identifier)
        manifest_dir = session_dir / ".eden-mcp" / "content-sets" if session_dir else None
        manifest = read_session_manifest(session_dir) if session_dir else None
        return {
            "session_id": identifier,
            "kind": "default" if identifier == "default" else "managed",
            "state": "running" if controller.is_running else "idle",
            "pid": (
                controller._process.pid
                if controller.is_running and controller._process
                else None
            ),
            "session_dir": str(session_dir) if session_dir else None,
            "profile_dir": str(session_dir / "user") if session_dir else None,
            "profile_protected": bool(manifest and manifest.get("protected")),
            "staged_patch_count": (
                sum(1 for _ in manifest_dir.glob("*.json"))
                if manifest_dir is not None and manifest_dir.is_dir()
                else 0
            ),
        }

    @staticmethod
    def _persisted_session_info(
        session_dir: Path, manifest: dict[str, Any]
    ) -> dict[str, Any]:
        pid = manifest.get("pid")
        running = _pid_alive(pid)
        state = (
            "running"
            if running
            else "stopped"
            if manifest.get("state") == "stopped" or isinstance(pid, int)
            else "idle"
        )
        manifest_dir = session_dir / ".eden-mcp" / "content-sets"
        return {
            "session_id": session_dir.name,
            "kind": "managed",
            "state": state,
            "ownership": "persisted_unowned",
            "pid": pid if running else None,
            "session_dir": str(session_dir),
            "profile_dir": str(session_dir / "user"),
            "profile_protected": bool(manifest.get("protected")),
            "staged_patch_count": (
                sum(1 for _ in manifest_dir.glob("*.json"))
                if manifest_dir.is_dir()
                else 0
            ),
            "created_at": manifest.get("created_at"),
            "updated_at": manifest.get("updated_at"),
            "last_error": (
                "Persisted session process is no longer running"
                if manifest.get("state") == "running" and not running
                else None
            ),
        }

    @staticmethod
    def _active_patch_count(title_root: Path) -> int:
        if not title_root.is_dir():
            return 0
        return sum(
            1
            for item in title_root.iterdir()
            if item.is_dir() and not item.is_symlink() and not item.name.startswith(".")
        )

    def _auto_cleanup(self) -> dict[str, Any]:
        if not self.config.auto_prune_sessions:
            return {
                "enabled": False,
                "dry_run": False,
                "matched": 0,
                "bytes": 0,
                "sessions": [],
            }
        result = cleanup_session_storage(
            self.config.session_root,
            active_ids=set(self._sessions),
            keep_latest=self.config.session_retention_keep_latest,
            older_than_days=self.config.session_retention_days,
            dry_run=False,
        )
        return {"enabled": True, **result}

    @staticmethod
    def _validate_id(identifier: str) -> None:
        if not SESSION_ID.fullmatch(identifier):
            raise ValueError("session_id must be 1-64 letters, digits, underscores, or hyphens")

    @staticmethod
    def _rewrite_profile_paths(profile: Path) -> None:
        config = profile / "config" / "qt-config.ini"
        if not config.is_file():
            return
        text = config.read_text(encoding="utf-8-sig")
        replacements = {
            "nand_directory": profile / "nand",
            "sdmc_directory": profile / "sdmc",
            "load_directory": profile / "load",
            "dump_directory": profile / "dump",
            "tas_directory": profile / "tas",
            "Screenshots\\screenshot_path": profile / "screenshots",
        }
        for key, path in replacements.items():
            value = path.as_posix()
            replacement = f"{key}={value}"
            text, count = re.subn(
                rf"(?m)^{re.escape(key)}=.*$",
                lambda _match, replacement=replacement: replacement,
                text,
            )
            if count == 0:
                text += f"\n{key}={value}"
        config.write_text(text, encoding="utf-8")

    def _remove_session_dir(self, session_dir: Path) -> None:
        remove_owned_session(session_dir, self.config.session_root)

    @staticmethod
    def _validate_patch_tree(source: Path) -> None:
        for item in source.rglob("*"):
            relative = item.relative_to(source)
            if item.is_symlink() or source not in item.resolve(strict=True).parents:
                raise EdenMcpError(f"Patch staging does not accept links: {relative}")
            lowered = [part.casefold() for part in relative.parts]
            if item.name.casefold() in SENSITIVE_PATCH_NAMES or (
                lowered and lowered[0] in SENSITIVE_PATCH_ROOTS
            ):
                raise EdenMcpError(f"Patch staging rejected sensitive path: {relative}")

    @staticmethod
    def _tree_fingerprint(source: Path) -> str:
        digest = hashlib.sha256()
        files = sorted(
            (item for item in source.rglob("*") if item.is_file()),
            key=lambda item: item.relative_to(source).as_posix(),
        )
        for item in files:
            relative = item.relative_to(source).as_posix().encode("utf-8")
            digest.update(len(relative).to_bytes(4, "big"))
            digest.update(relative)
            digest.update(item.stat().st_size.to_bytes(8, "big"))
            with item.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    digest.update(chunk)
        return digest.hexdigest()

    def _find_duplicate_patch(
        self,
        manifest_dir: Path,
        title_root: Path,
        application_id: str,
        content_sha256: str,
    ) -> dict[str, Any] | None:
        if not manifest_dir.is_dir():
            return None
        for manifest_path in sorted(manifest_dir.glob("*.json")):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                destination = Path(str(manifest["destination"])).resolve(strict=True)
            except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue
            if (
                manifest.get("application_id") != application_id
                or manifest.get("content_sha256") != content_sha256
                or destination.parent != title_root.resolve(strict=False)
                or destination.is_symlink()
                or not destination.is_dir()
            ):
                continue
            try:
                if self._tree_fingerprint(destination) != content_sha256:
                    continue
            except OSError:
                continue
            return {
                **manifest,
                "destination": str(destination),
                "manifest_path": str(manifest_path),
            }
        return None

    @staticmethod
    def _rename_with_retry(source: Path, destination: Path) -> None:
        last_error: OSError | None = None
        for attempt in range(4):
            try:
                source.rename(destination)
                return
            except OSError as exc:
                last_error = exc
                if os.name != "nt" or attempt == 3:
                    raise
                # Eden or an antivirus/indexer can briefly retain a handle on
                # a newly copied directory. Keep the retry bounded and local.
                time.sleep(0.1 * (attempt + 1))
        if last_error is not None:
            raise last_error

    @staticmethod
    def _directory_size(path: Path) -> int:
        total = 0
        try:
            for item in path.rglob("*"):
                if item.is_file():
                    total += item.stat().st_size
        except OSError as exc:
            raise EdenMcpError(f"Could not inspect Eden profile template {path}: {exc}") from exc
        return total


def _pid_alive(value: object) -> bool:
    if not isinstance(value, int) or value <= 0:
        return False
    try:
        os.kill(value, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True
