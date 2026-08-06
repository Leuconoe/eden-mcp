from __future__ import annotations

import atexit
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from .config import EdenConfig
from .controller import EdenController
from .errors import ConfigurationError, EdenMcpError

SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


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
            if session_dir.exists():
                raise EdenMcpError(f"Managed session directory already exists: {session_dir}")
            if template == root or root in template.parents or template in root.parents:
                raise ConfigurationError(
                    "EDEN_PROFILE_TEMPLATE and EDEN_SESSION_ROOT cannot contain one another"
                )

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
            except Exception:
                if created:
                    shutil.rmtree(session_dir, ignore_errors=True)
                raise

            session_config = self.config.with_executable(session_executable)
            controller = EdenController(session_config)
            self._sessions[identifier] = controller
            self._profiles[identifier] = session_dir
            return self._session_info(identifier, controller)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                self._session_info("default", self.default),
                *[
                    self._session_info(identifier, controller)
                    for identifier, controller in self._sessions.items()
                ],
            ]

    def stop(self, session_id: str, *, remove_profile: bool = False) -> dict[str, Any]:
        if session_id == "default":
            raise EdenMcpError("Use eden_stop for the default session")
        with self._lock:
            controller = self.controller_for(session_id)
            stopped = controller.stop()
            session_dir = self._profiles[session_id]
            del self._sessions[session_id]
            del self._profiles[session_id]
            removed = False
            if remove_profile:
                self._remove_session_dir(session_dir)
                removed = True
            return {
                "session_id": session_id,
                "state": "stopped",
                "session_dir": str(session_dir),
                "profile_removed": removed,
                **stopped,
            }

    def close(self) -> None:
        with self._lock:
            self.default.stop()
            for controller in tuple(self._sessions.values()):
                controller.stop()

    def _session_info(self, identifier: str, controller: EdenController) -> dict[str, Any]:
        session_dir = self._profiles.get(identifier)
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
        }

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
        root = self.config.session_root.expanduser().resolve(strict=True)
        resolved = session_dir.resolve(strict=True)
        if resolved.parent != root:
            raise ConfigurationError("Refusing to remove a directory outside EDEN_SESSION_ROOT")
        shutil.rmtree(resolved)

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
