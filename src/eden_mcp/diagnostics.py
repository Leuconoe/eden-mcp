from __future__ import annotations

import platform
import secrets
import shutil
import subprocess
import time
from contextlib import suppress
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from .config import EdenConfig
from .control import (
    CONTROL_PROTOCOL_VERSION,
    ControlClient,
    control_process_environment,
    reserve_loopback_port,
)
from .errors import EdenControlProtocolError


def environment_report(config: EdenConfig, *, probe_control: bool = False) -> dict[str, Any]:
    """Return standalone deployment checks without raising on expected configuration failures."""
    checks: list[dict[str, Any]] = []

    def check(name: str, status: str, detail: str, **extra: Any) -> None:
        checks.append({"name": name, "status": status, "detail": detail, **extra})

    try:
        package_version = version("eden-mcp")
    except PackageNotFoundError:
        package_version = "source"

    if config.config_file is not None:
        check("portable_config", "ok", str(config.config_file))
    elif config.portable_root is not None:
        check(
            "portable_config",
            "warning",
            f"Using built-in portable defaults rooted at {config.portable_root}",
        )

    executable: Path | None = None
    try:
        executable = config.resolve_executable()
    except Exception as exc:
        check("executable", "error", str(exc))
    else:
        try:
            executable_bytes = executable.stat().st_size
        except OSError as exc:
            check("executable", "error", f"Could not inspect {executable}: {exc}")
            executable = None
        else:
            check("executable", "ok", str(executable), bytes=executable_bytes)

    template: Path | None = None
    try:
        template = config.resolve_profile_template()
    except Exception as exc:
        fallback = config.effective_profile_root(executable)
        if fallback is not None and fallback.is_dir():
            template = fallback
            check(
                "profile_template",
                "warning",
                "Managed profile template is unavailable; using the existing "
                f"effective Eden profile {fallback} for read-only checks: {exc}",
            )
        else:
            check("profile_template", "error", str(exc))
    else:
        check("profile_template", "ok", str(template))
    if template is not None:
        config_file = template / "config" / "qt-config.ini"
        check(
            "profile_config",
            "ok" if config_file.is_file() else "warning",
            str(config_file) if config_file.is_file() else f"Missing optional {config_file}",
        )
        key_files = list((template / "keys").glob("*")) if (template / "keys").is_dir() else []
        check(
            "profile_keys",
            "ok" if any(path.is_file() for path in key_files) else "warning",
            "Key files are present"
            if any(path.is_file() for path in key_files)
            else "No key files detected; encrypted titles may not boot",
        )
        nand = template / "nand"
        check(
            "profile_nand",
            "ok" if nand.is_dir() else "warning",
            str(nand) if nand.is_dir() else "No NAND directory detected; firmware may be missing",
        )

    effective_profile = config.effective_profile_root(executable)
    if effective_profile is None:
        check(
            "effective_profile",
            "warning",
            "Eden's effective profile could not be resolved before launch",
        )
    else:
        check(
            "effective_profile",
            "ok" if effective_profile.is_dir() else "warning",
            str(effective_profile)
            if effective_profile.is_dir()
            else f"Effective Eden profile is not present yet: {effective_profile}",
        )

    for root in config.allowed_game_dirs:
        check(
            "allowed_game_dir",
            "ok" if root.is_dir() else "error",
            str(root),
        )
    if not config.allowed_game_dirs:
        check(
            "allowed_game_dirs",
            "warning",
            "EDEN_ALLOWED_GAME_DIRS is unrestricted",
        )

    session_root = config.session_root.expanduser().resolve(strict=False)
    try:
        session_root.mkdir(parents=True, exist_ok=True)
        probe = session_root / f".write-test-{secrets.token_hex(4)}"
        probe.write_bytes(b"")
        probe.unlink()
        free_bytes = shutil.disk_usage(session_root).free
    except OSError as exc:
        check("session_root", "error", f"{session_root}: {exc}")
    else:
        check(
            "session_root",
            "ok",
            str(session_root),
            free_mib=free_bytes // (1024 * 1024),
            reserve_mib=config.session_min_free_mb,
        )

    if platform.system() != "Windows":
        check(
            "desktop_fallback",
            "warning",
            "The unpatched desktop fallback is Windows-only",
        )

    control: dict[str, Any] = {"probed": False, "required": config.require_control}
    if probe_control and executable is not None:
        control = _probe_control(config, executable)
        check(
            "control_endpoint",
            "ok" if control.get("available") else "error" if config.require_control else "warning",
            str(control.get("detail", "probe completed")),
            protocol=control.get("protocol"),
        )
    elif config.require_control:
        check(
            "control_endpoint",
            "warning",
            "EDEN_REQUIRE_CONTROL is enabled but the endpoint was not actively probed",
        )

    statuses = {item["status"] for item in checks}
    overall = "error" if "error" in statuses else "warning" if "warning" in statuses else "ok"
    return {
        "overall": overall,
        "eden_mcp_version": package_version,
        "platform": platform.platform(),
        "checks": checks,
        "control": control,
    }


def _probe_control(config: EdenConfig, executable: Path) -> dict[str, Any]:
    """Probe twice at most so a transient Eden startup race is visible but recoverable."""
    attempts: list[dict[str, Any]] = []
    final: dict[str, Any] = {}
    for attempt in range(1, 3):
        final = _probe_control_once(config, executable)
        attempts.append(
            {
                "attempt": attempt,
                "available": final.get("available", False),
                "detail": final.get("detail"),
                "protocol": final.get("protocol"),
                "return_code": final.get("return_code"),
            }
        )
        if final.get("available"):
            break
        if attempt < 2:
            time.sleep(0.25)
    final["attempts"] = attempts
    if len(attempts) > 1 and attempts[0].get("available") is False:
        final["retry_used"] = True
        final["first_attempt"] = attempts[0]
    return final


def _probe_control_once(config: EdenConfig, executable: Path) -> dict[str, Any]:
    port = reserve_loopback_port()
    token = secrets.token_urlsafe(32)
    client = ControlClient(port=port, token=token, timeout_s=config.request_timeout_s)
    environment = control_process_environment(
        port,
        token,
        profile_root=config.effective_profile_root(executable),
    )
    process: subprocess.Popen[bytes] | None = None
    result: dict[str, Any] = {"probed": True, "available": False}
    try:
        process = subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + config.control_timeout_s
        while time.monotonic() < deadline:
            if process.poll() is not None:
                result["detail"] = (
                    f"Eden exited during endpoint probe with code {process.returncode}"
                )
                break
            try:
                ping = client.request("ping", timeout_s=min(1.0, config.request_timeout_s))
            except (OSError, TimeoutError, EdenControlProtocolError):
                time.sleep(0.1)
                continue
            service = ping.get("service")
            protocol = ping.get("version")
            if service != "eden-control" or protocol != CONTROL_PROTOCOL_VERSION:
                result.update(
                    detail=(
                        "Incompatible control endpoint: expected eden-control protocol "
                        f"{CONTROL_PROTOCOL_VERSION}, got service={service!r}, "
                        f"protocol={protocol!r}"
                    ),
                    protocol=protocol,
                    service=service,
                )
                break
            result.update(
                available=True,
                detail="Authenticated eden-control endpoint is available",
                protocol=protocol,
                service=service,
            )
            break
        else:
            result["detail"] = (
                "No eden-control endpoint detected; this may be an official/unpatched Eden binary"
            )
    except OSError as exc:
        result["detail"] = f"Could not launch Eden for endpoint probe: {exc}"
    finally:
        if process is not None and process.poll() is None:
            if result.get("available"):
                with suppress(OSError, TimeoutError, EdenControlProtocolError):
                    client.request("shutdown", timeout_s=2.0)
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3.0)
        if process is not None:
            result["return_code"] = process.returncode
    return result
