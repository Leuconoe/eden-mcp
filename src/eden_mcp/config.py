from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .errors import ConfigurationError

CONFIG_FILE_NAME = "eden-mcp.toml"
PORTABLE_SETTING_NAMES = frozenset(
    {
        "root",
        "executable",
        "profile_template",
        "session_root",
        "log_path",
        "allowed_game_dirs",
        "require_control",
        "session_min_free_mb",
        "max_sessions",
        "session_retention_keep_latest",
        "session_retention_days",
        "auto_prune_sessions",
        "startup_timeout",
        "control_timeout",
        "request_timeout",
        "update_timeout",
    }
)


def _float_env(name: str, default: Any) -> float:
    value: Any = os.getenv(name)
    if value is None or not value.strip():
        value = default
    if isinstance(value, bool):
        raise ConfigurationError(f"{name} must be a number, got {value!r}")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be a number, got {value!r}") from exc
    if parsed <= 0:
        raise ConfigurationError(f"{name} must be greater than zero")
    return parsed


def _int_env(name: str, default: Any, *, maximum: int | None = None) -> int:
    value: Any = os.getenv(name)
    if value is None or not value.strip():
        value = default
    if isinstance(value, bool):
        raise ConfigurationError(f"{name} must be an integer, got {value!r}")
    if isinstance(value, float) and not value.is_integer():
        raise ConfigurationError(f"{name} must be an integer, got {value!r}")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be an integer, got {value!r}") from exc
    if parsed <= 0 or (maximum is not None and parsed > maximum):
        suffix = f" and at most {maximum}" if maximum is not None else ""
        raise ConfigurationError(f"{name} must be greater than zero{suffix}")
    return parsed


def _nonnegative_int_env(name: str, default: Any, *, maximum: int | None = None) -> int:
    value: Any = os.getenv(name)
    if value is None or not value.strip():
        value = default
    if isinstance(value, bool):
        raise ConfigurationError(f"{name} must be an integer, got {value!r}")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"{name} must be an integer, got {value!r}") from exc
    if parsed < 0 or (maximum is not None and parsed > maximum):
        suffix = f" and at most {maximum}" if maximum is not None else ""
        raise ConfigurationError(f"{name} must be non-negative{suffix}")
    return parsed


def _resolve_portable_path(value: str, root: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve(strict=False)


def _path_list_env(name: str, root: Path) -> tuple[Path, ...]:
    value = os.getenv(name, "")
    return tuple(
        _resolve_portable_path(item.strip(), root)
        for item in value.split(os.pathsep)
        if item.strip()
    )


def _bool_env(name: str, default: Any = False) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        if isinstance(default, bool):
            return default
        raise ConfigurationError(f"{name} must be true/false, got {default!r}")
    normalized = value.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true/false, got {value!r}")


def _runtime_root() -> Path:
    configured = os.getenv("EDEN_PORTABLE_ROOT")
    if configured and configured.strip():
        return Path(configured).expanduser().resolve(strict=False)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve(strict=False).parent
    return Path.cwd().resolve(strict=False)


def _portable_settings() -> tuple[dict[str, Any], Path, Path | None]:
    runtime_root = _runtime_root()
    configured_file = os.getenv("EDEN_CONFIG_FILE")
    config_path = (
        Path(configured_file).expanduser().resolve(strict=False)
        if configured_file and configured_file.strip()
        else runtime_root / CONFIG_FILE_NAME
    )
    if not config_path.is_file():
        if configured_file and configured_file.strip():
            raise ConfigurationError(f"EDEN_CONFIG_FILE was not found: {config_path}")
        return {}, runtime_root, None

    try:
        with config_path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError(f"Could not read portable config {config_path}: {exc}") from exc

    settings = document.get("portable", {})
    if not isinstance(settings, dict):
        raise ConfigurationError(f"[portable] must be a TOML table in {config_path}")
    unknown = sorted(set(settings) - PORTABLE_SETTING_NAMES)
    if unknown:
        raise ConfigurationError(
            f"Unknown portable setting(s) in {config_path}: {', '.join(unknown)}"
        )
    configured_root = settings.get("root", ".")
    if not isinstance(configured_root, str) or not configured_root.strip():
        raise ConfigurationError("portable.root must be a non-empty path string")
    root = _resolve_portable_path(configured_root, config_path.parent)
    return settings, root, config_path


def _setting_path(
    settings: dict[str, Any], key: str, root: Path, default: str
) -> Path:
    value = settings.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"portable.{key} must be a non-empty path string")
    return _resolve_portable_path(value, root)


def _optional_setting_path(
    settings: dict[str, Any], key: str, root: Path
) -> Path | None:
    value = settings.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"portable.{key} must be a non-empty path string when set")
    return _resolve_portable_path(value, root)


def _setting_path_list(settings: dict[str, Any], root: Path) -> tuple[Path, ...]:
    values = settings.get("allowed_game_dirs", [])
    if not isinstance(values, list) or not all(
        isinstance(value, str) and value.strip() for value in values
    ):
        raise ConfigurationError("portable.allowed_game_dirs must be an array of path strings")
    return tuple(_resolve_portable_path(value, root) for value in values)


@dataclass(frozen=True, slots=True)
class EdenConfig:
    executable: Path | None = None
    log_path: Path | None = None
    startup_timeout_s: float = 20.0
    # Eden can start its authenticated control endpoint before the title has
    # finished initializing.  Three seconds made a healthy managed launch
    # look like an unpatched binary on slower profiles.
    control_timeout_s: float = 20.0
    request_timeout_s: float = 30.0
    update_timeout_s: float = 600.0
    allowed_game_dirs: tuple[Path, ...] = ()
    profile_template: Path | None = None
    session_root: Path = Path("sessions")
    max_sessions: int = 4
    session_min_free_mb: int = 512
    session_retention_keep_latest: int = 3
    session_retention_days: int = 7
    auto_prune_sessions: bool = True
    require_control: bool = False
    portable_root: Path | None = None
    config_file: Path | None = None

    @classmethod
    def from_env(cls) -> EdenConfig:
        settings, portable_root, config_file = _portable_settings()
        executable = os.getenv("EDEN_EXECUTABLE")
        log_path = os.getenv("EDEN_LOG_PATH")
        profile_template = os.getenv("EDEN_PROFILE_TEMPLATE")
        session_root = os.getenv("EDEN_SESSION_ROOT")
        allowed_game_dirs = (
            _path_list_env("EDEN_ALLOWED_GAME_DIRS", portable_root)
            if "EDEN_ALLOWED_GAME_DIRS" in os.environ
            else _setting_path_list(settings, portable_root)
        )
        max_sessions = _int_env(
            "EDEN_MAX_SESSIONS", settings.get("max_sessions", 4), maximum=32
        )
        return cls(
            executable=(
                _resolve_portable_path(executable, portable_root)
                if executable
                else _setting_path(settings, "executable", portable_root, "eden.exe")
            ),
            log_path=(
                _resolve_portable_path(log_path, portable_root)
                if log_path
                else _optional_setting_path(settings, "log_path", portable_root)
            ),
            startup_timeout_s=_float_env(
                "EDEN_STARTUP_TIMEOUT", settings.get("startup_timeout", 20.0)
            ),
            control_timeout_s=_float_env(
                "EDEN_CONTROL_TIMEOUT", settings.get("control_timeout", 20.0)
            ),
            request_timeout_s=_float_env(
                "EDEN_REQUEST_TIMEOUT", settings.get("request_timeout", 30.0)
            ),
            update_timeout_s=_float_env(
                "EDEN_UPDATE_TIMEOUT", settings.get("update_timeout", 600.0)
            ),
            allowed_game_dirs=allowed_game_dirs,
            profile_template=(
                _resolve_portable_path(profile_template, portable_root)
                if profile_template
                else _setting_path(
                    settings, "profile_template", portable_root, "user"
                )
            ),
            session_root=(
                _resolve_portable_path(session_root, portable_root)
                if session_root
                else _setting_path(settings, "session_root", portable_root, "sessions")
            ),
            max_sessions=max_sessions,
            session_min_free_mb=_int_env(
                "EDEN_SESSION_MIN_FREE_MB", settings.get("session_min_free_mb", 512)
            ),
            session_retention_keep_latest=_nonnegative_int_env(
                "EDEN_SESSION_KEEP_LATEST",
                settings.get("session_retention_keep_latest", 3),
                maximum=1_000,
            ),
            session_retention_days=_nonnegative_int_env(
                "EDEN_SESSION_RETENTION_DAYS",
                settings.get("session_retention_days", 7),
                maximum=3_650,
            ),
            auto_prune_sessions=_bool_env(
                "EDEN_AUTO_PRUNE_SESSIONS",
                settings.get("auto_prune_sessions", True),
            ),
            require_control=_bool_env(
                "EDEN_REQUIRE_CONTROL", settings.get("require_control", True)
            ),
            portable_root=portable_root,
            config_file=config_file,
        )

    def with_executable(self, executable: str | os.PathLike[str] | None) -> EdenConfig:
        if executable is None:
            return self
        return replace(self, executable=Path(executable).expanduser())

    def effective_profile_root(
        self, executable: Path | None = None
    ) -> Path | None:
        """Resolve the profile Eden will consume for read-only preflight.

        Managed sessions copy ``user`` next to their private executable, while
        a default non-portable Eden commonly falls back to ``%APPDATA%\\eden``.
        Looking only beside the configured executable can therefore validate a
        different load tree than the process actually uses.
        """
        selected_executable = executable
        if selected_executable is None and self.executable is not None:
            selected_executable = self.executable.expanduser().resolve(strict=False)
        if selected_executable is not None:
            adjacent = selected_executable.parent / "user"
            if adjacent.is_dir():
                return adjacent.resolve(strict=False)

        configured_user = os.getenv("EDEN_USER_DIR")
        if configured_user and configured_user.strip():
            return Path(configured_user).expanduser().resolve(strict=False)

        if self.profile_template is not None:
            template = self.profile_template.expanduser().resolve(strict=False)
            if template.is_dir():
                return template

        data_root = os.getenv("APPDATA") if os.name == "nt" else os.getenv("XDG_DATA_HOME")
        if data_root and data_root.strip():
            return (Path(data_root).expanduser() / "eden").resolve(strict=False)
        return None

    def resolve_executable(self) -> Path:
        if self.executable is None:
            raise ConfigurationError(
                "Eden executable is not configured. Set EDEN_EXECUTABLE or pass eden_path "
                "to eden_start_game."
            )
        path = self.executable.resolve(strict=False)
        if not path.is_file():
            raise ConfigurationError(f"Eden executable was not found: {path}")
        return path

    def resolve_profile_template(self) -> Path:
        template = self.profile_template
        if template is None:
            template = self.resolve_executable().parent / "user"
        path = template.resolve(strict=False)
        if not path.is_dir():
            raise ConfigurationError(
                "Eden profile template was not found. Set EDEN_PROFILE_TEMPLATE or create the "
                f"portable profile at {path}."
            )
        return path
