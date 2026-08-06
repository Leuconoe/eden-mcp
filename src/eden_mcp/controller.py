from __future__ import annotations

import base64
import io
import os
import secrets
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from .buttons import normalize_button
from .config import EdenConfig
from .content import inspect_launch
from .control import ControlClient, control_process_environment, reserve_loopback_port
from .desktop import IS_WINDOWS, WindowsDesktopAdapter
from .errors import (
    EdenControlProtocolError,
    EdenControlRequiredError,
    EdenMcpError,
    EdenNotRunningError,
    EdenWindowError,
)
from .keys import normalize_key
from .launch import LAUNCH_TARGETS, TERMINAL_PHASES, LaunchState
from .logs import build_game_diagnostic, read_log_tail, resolve_log_path
from .visual import analyze_frame_sequence, frame_metadata


class EdenController:
    """Owns one Eden process and routes automation through the best available backend."""

    def __init__(self, config: EdenConfig | None = None) -> None:
        self.config = config or EdenConfig.from_env()
        self._process: subprocess.Popen[bytes] | None = None
        self._desktop: WindowsDesktopAdapter | None = None
        self._control: ControlClient | None = None
        self._pending_control: ControlClient | None = None
        self._launch: LaunchState | None = None
        self._load_request_attempted = False
        self._last_preflight: dict[str, Any] | None = None
        self._base_path: Path | None = None
        self._update_path: Path | None = None
        self._last_screen_size: tuple[int, int] | None = None
        self._last_launch_at: str | None = None
        self._last_base_path: Path | None = None
        self._last_update_path: Path | None = None
        self._last_pid: int | None = None
        self._last_return_code: int | None = None
        self._last_start_error: str | None = None
        self._lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start_game(
        self,
        base_path: str | os.PathLike[str],
        *,
        update_path: str | os.PathLike[str] | None = None,
        eden_path: str | os.PathLike[str] | None = None,
        fullscreen: bool = False,
        wait_until: str = "game_ready",
        timeout_s: float | None = None,
        keep_running_on_timeout: bool = True,
        application_id: str | None = None,
        expect_patch: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            self._validate_launch_target(wait_until)
            config = self.config.with_executable(eden_path)
            wait_timeout = self._launch_timeout(config, wait_until, timeout_s)
            executable = config.resolve_executable()
            self.config = config
            base = self._game_file(base_path, "base game")
            update = self._game_file(update_path, "update") if update_path else None
            self._last_preflight = inspect_launch(
                base,
                update,
                application_id=application_id,
                expect_patch=expect_patch,
                load_root=executable.parent / "user" / "load",
            )
            if self._last_preflight["overall"] == "error":
                errors = "; ".join(
                    f"{item['name']}: {item['detail']}"
                    for item in self._last_preflight["checks"]
                    if item["status"] == "error"
                )
                raise ValueError(f"Launch preflight failed: {errors}")

            if self.is_running:
                self.stop()

            self._last_launch_at = datetime.now(UTC).isoformat()
            self._last_base_path = base
            self._last_update_path = update
            self._last_pid = None
            self._last_return_code = None
            self._last_start_error = None
            self._launch = LaunchState(
                launch_id=secrets.token_hex(8),
                target=wait_until,
            )

            port = reserve_loopback_port()
            token = secrets.token_urlsafe(32)
            control = ControlClient(port=port, token=token, timeout_s=config.request_timeout_s)
            environment = control_process_environment(port, token)

            arguments = [str(executable)]
            if fullscreen:
                arguments.append("-f")
            if update is None:
                arguments.extend(["-g", str(base)])

            try:
                self._process = subprocess.Popen(
                    arguments,
                    cwd=str(executable.parent),
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                self._last_start_error = f"{type(exc).__name__}: {exc}"
                raise EdenMcpError(f"Failed to start Eden at {executable}: {exc}") from exc
            self._last_pid = self._process.pid
            self._launch.transition("process_started")
            self._base_path = base
            self._update_path = update
            self._control = None
            self._pending_control = control
            self._load_request_attempted = False
            self._desktop = None
            self._last_screen_size = None

            try:
                self._wait_for_launch(wait_until, timeout_s=wait_timeout)
            except Exception as exc:
                self._last_start_error = f"{type(exc).__name__}: {exc}"
                if self._launch is not None and self._launch.phase not in TERMINAL_PHASES:
                    self._launch.fail(self._last_start_error)
                self.stop()
                raise

            assert self._launch is not None
            if not self._launch.target_reached() and not keep_running_on_timeout:
                message = self._launch.last_error or f"Eden did not reach {wait_until}"
                self._last_start_error = message
                self.stop()
                if wait_until == "control_ready":
                    raise EdenControlRequiredError(message)
                raise EdenControlProtocolError(message)

            return self.status()

    def wait_for_state(
        self,
        target: str = "game_ready",
        *,
        timeout_s: float = 120.0,
        launch_id: str | None = None,
    ) -> dict[str, Any]:
        """Continue a timed-out launch without starting a second emulator process."""
        with self._lock:
            self._validate_launch_target(target)
            if timeout_s < 0 or timeout_s > 3_600:
                raise ValueError("timeout_s must be between 0 and 3600")
            if self._launch is None:
                raise EdenNotRunningError("No Eden launch is available to wait for")
            if launch_id is not None and launch_id != self._launch.launch_id:
                raise ValueError(
                    f"launch_id does not match the active launch ({self._launch.launch_id})"
                )
            self._wait_for_launch(target, timeout_s=timeout_s)
            return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            process = self._process
            if process is None:
                return {"stopped": False, "reason": "no managed Eden process"}

            if self._desktop is not None:
                self._desktop.release_all()

            if process.poll() is None:
                try:
                    if self._control is not None:
                        self._control.request("shutdown", timeout_s=2.0)
                except (OSError, TimeoutError, EdenControlProtocolError):
                    pass
                if self._control is None and self._desktop is not None:
                    self._desktop.dismiss_update_dialogs()
                    self._desktop.close_window()
                try:
                    process.wait(timeout=10.0)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5.0)

            pid = process.pid
            return_code = process.returncode
            self._last_pid = pid
            self._last_return_code = return_code
            self._process = None
            self._desktop = None
            self._control = None
            self._pending_control = None
            self._load_request_attempted = False
            self._base_path = None
            self._update_path = None
            self._last_screen_size = None
            if self._launch is not None and self._launch.phase not in {"exited", "failed"}:
                self._launch.transition("stopped")
            return {"stopped": True, "pid": pid, "return_code": return_code}

    def diagnostic_status(self) -> dict[str, Any]:
        """Return current status plus the most recent launch context after process cleanup."""
        with self._lock:
            try:
                current = self.status()
            except (OSError, TimeoutError, EdenControlProtocolError) as exc:
                current = {
                    "running": self.is_running,
                    "pid": self._process.pid if self._process is not None else None,
                    "backend": (
                        "eden-control"
                        if self._control is not None
                        else "windows-desktop"
                        if self._desktop is not None
                        else None
                    ),
                    "base_path": str(self._base_path) if self._base_path else None,
                    "update_path": str(self._update_path) if self._update_path else None,
                    "capabilities": self._capabilities(),
                    "_collection_error": f"{type(exc).__name__}: {exc}",
                }
            process = self._process
            return_code = process.poll() if process is not None else self._last_return_code
            return {
                **current,
                "pid": current.get("pid") or self._last_pid,
                "return_code": return_code,
                "base_path": current.get("base_path")
                or (str(self._last_base_path) if self._last_base_path else None),
                "update_path": current.get("update_path")
                or (str(self._last_update_path) if self._last_update_path else None),
                "last_launch_at": self._last_launch_at,
                "last_start_error": self._last_start_error,
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self.is_running
            result: dict[str, Any] = {
                "running": running,
                "pid": self._process.pid if running and self._process else None,
                "backend": (
                    "eden-control"
                    if self._control is not None
                    else "windows-desktop"
                    if self._desktop is not None
                    else None
                ),
                "base_path": str(self._base_path) if self._base_path else None,
                "update_path": str(self._update_path) if self._update_path else None,
                "capabilities": self._capabilities(),
            }
            if self._launch is not None:
                result["launch"] = self._launch.as_dict()
            if self._last_preflight is not None:
                result["preflight"] = self._last_preflight
            if not running:
                if self._process is not None:
                    result["return_code"] = self._process.returncode
                return result

            try:
                width, height = self.screen_size()
            except (EdenMcpError, OSError, TimeoutError) as exc:
                if not isinstance(exc, EdenMcpError):
                    result["_collection_error"] = f"{type(exc).__name__}: {exc}"
            else:
                result["screen"] = {"width": width, "height": height}
            if self._desktop is not None:
                try:
                    info = self._desktop.window_info()
                except EdenWindowError:
                    pass
                else:
                    result["window_title"] = info.title
            if self._control is not None:
                with suppress(OSError, TimeoutError, EdenControlProtocolError):
                    result["game"] = self._control.request(
                        "status", timeout_s=min(1.0, self.config.request_timeout_s)
                    )
            return result

    def validate_launch(
        self,
        base_path: str | os.PathLike[str],
        *,
        update_path: str | os.PathLike[str] | None = None,
        application_id: str | None = None,
        patch_path: str | os.PathLike[str] | None = None,
        expect_patch: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            base = self._game_file(base_path, "base game")
            update = self._game_file(update_path, "update") if update_path else None
            patch = Path(patch_path) if patch_path else None
            return inspect_launch(
                base,
                update,
                application_id=application_id,
                patch_path=patch,
                expect_patch=expect_patch,
                load_root=self._configured_load_root(),
            )

    def press_key(
        self,
        key: str,
        *,
        action: str = "tap",
        hold_ms: int = 50,
        modifiers: list[str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_running()
            normalized = normalize_key(key)
            normalized_modifiers = [normalize_key(item) for item in (modifiers or [])]
            if action not in {"tap", "down", "up"}:
                raise ValueError("action must be tap, down, or up")
            if hold_ms < 0 or hold_ms > 10_000:
                raise ValueError("hold_ms must be between 0 and 10000")

            if self._control is not None:
                self._control.request(
                    "key",
                    {
                        "key": normalized,
                        "action": action,
                        "hold_ms": hold_ms,
                        "modifiers": normalized_modifiers,
                    },
                )
            else:
                self._require_desktop().press_key(
                    normalized,
                    action=action,
                    hold_ms=hold_ms,
                    modifiers=normalized_modifiers,
                )
            return {
                "key": normalized,
                "action": action,
                "hold_ms": hold_ms,
                "modifiers": normalized_modifiers,
            }

    def touch(
        self,
        x: float,
        y: float,
        *,
        action: str = "tap",
        end_x: float | None = None,
        end_y: float | None = None,
        duration_ms: int = 100,
        finger_id: int = 0,
        source_width: int | None = None,
        source_height: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_running()
            if source_width is None or source_height is None:
                source_width, source_height = self.screen_size()
            if finger_id < 0 or finger_id > 15:
                raise ValueError("finger_id must be between 0 and 15")
            params = {
                "x": x,
                "y": y,
                "action": action,
                "end_x": end_x,
                "end_y": end_y,
                "duration_ms": duration_ms,
                "finger_id": finger_id,
                "source_width": source_width,
                "source_height": source_height,
            }
            if self._control is not None:
                self._control.request("touch", params)
            else:
                if finger_id != 0:
                    raise EdenControlRequiredError(
                        "Multi-touch requires the in-process Eden control endpoint"
                    )
                self._require_desktop().touch(
                    x,
                    y,
                    action=action,
                    end_x=end_x,
                    end_y=end_y,
                    duration_ms=duration_ms,
                    source_width=source_width,
                    source_height=source_height,
                )
            return params

    def press_button(
        self,
        button: str,
        *,
        action: str = "tap",
        hold_ms: int = 50,
        player: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_running()
            normalized = normalize_button(button)
            if action not in {"tap", "down", "up"}:
                raise ValueError("action must be tap, down, or up")
            if hold_ms < 0 or hold_ms > 10_000:
                raise ValueError("hold_ms must be between 0 and 10000")
            if player < 0 or player > 9:
                raise ValueError("player must be between 0 and 9")
            if self._control is None:
                raise EdenControlRequiredError(
                    "Direct Switch button input requires the in-process Eden control endpoint"
                )
            self._control.request(
                "button",
                {
                    "button": normalized,
                    "action": action,
                    "hold_ms": hold_ms,
                    "player": player,
                },
            )
            return {
                "button": normalized,
                "action": action,
                "hold_ms": hold_ms,
                "player": player,
            }

    def screen_size(self) -> tuple[int, int]:
        self._require_running()
        if self._control is not None:
            result = self._control.request("screen_size")
            width = int(result["width"])
            height = int(result["height"])
        else:
            width, height = self._require_desktop().screen_size()
        self._last_screen_size = (width, height)
        return width, height

    def screenshot(
        self, *, save_to: str | os.PathLike[str] | None = None
    ) -> tuple[bytes, Path | None]:
        with self._lock:
            self._require_running()
            output = self._output_path(save_to) if save_to is not None else None
            if self._control is not None:
                temporary = output is None
                if temporary:
                    with tempfile.NamedTemporaryFile(
                        prefix="eden-mcp-", suffix=".png", delete=False
                    ) as handle:
                        target = Path(handle.name)
                    target.unlink(missing_ok=True)
                else:
                    target = output
                assert target is not None
                result = self._control.request("screenshot", {"path": str(target)})
                if "data" in result:
                    data = base64.b64decode(str(result["data"]), validate=True)
                    if output is not None:
                        output.write_bytes(data)
                else:
                    response_path = Path(str(result.get("path", target)))
                    deadline = time.monotonic() + self.config.request_timeout_s
                    while time.monotonic() < deadline and not response_path.is_file():
                        time.sleep(0.02)
                    if not response_path.is_file():
                        raise EdenControlProtocolError(
                            f"Eden reported a screenshot but no file was created: {response_path}"
                        )
                    data = response_path.read_bytes()
                if temporary:
                    target.unlink(missing_ok=True)
            else:
                data = self._require_desktop().screenshot_png()
                if output is not None:
                    output.write_bytes(data)

            with Image.open(io.BytesIO(data)) as image:
                self._last_screen_size = image.size
            return data, output

    def capture_sequence(
        self,
        *,
        count: int = 4,
        interval_ms: int = 1_000,
        threshold: float = 0.01,
    ) -> tuple[dict[str, Any], list[bytes]]:
        with self._lock:
            if count < 2 or count > 12:
                raise ValueError("count must be between 2 and 12")
            if interval_ms < 0 or interval_ms > 10_000:
                raise ValueError("interval_ms must be between 0 and 10000")
            if (count - 1) * interval_ms > 60_000:
                raise ValueError("capture sequence duration cannot exceed 60 seconds")

            frames: list[bytes] = []
            metadata: list[dict[str, Any]] = []
            for index in range(count):
                if index:
                    time.sleep(interval_ms / 1_000)
                captured_at = datetime.now(UTC).isoformat()
                data, _ = self.screenshot()
                frames.append(data)
                metadata.append(
                    {
                        "index": index,
                        "captured_at": captured_at,
                        **frame_metadata(data),
                    }
                )

            analysis = analyze_frame_sequence(frames, threshold=threshold)
            for index, item in enumerate(metadata):
                item["difference_from_previous"] = (
                    None if index == 0 else analysis["adjacent_differences"][index - 1]
                )
            return (
                {
                    "captured_at": datetime.now(UTC).isoformat(),
                    "count": count,
                    "interval_ms": interval_ms,
                    "frames": metadata,
                    "analysis": analysis,
                },
                frames,
            )

    def get_logs(
        self,
        *,
        tail_lines: int = 200,
        contains: str | None = None,
        max_bytes: int = 1_000_000,
    ) -> dict[str, Any]:
        control_log_path: Path | None = None
        if self.is_running and self._control is not None:
            result = self._control.request("flush_logs")
            if result.get("path"):
                control_log_path = Path(str(result["path"]))
        executable = self.config.executable
        path = control_log_path or resolve_log_path(self.config.log_path, executable)
        return read_log_tail(
            path,
            tail_lines=tail_lines,
            contains=contains,
            max_bytes=max_bytes,
        ).as_dict()

    def diagnose_game_issue(
        self,
        *,
        focus: str = "all",
        tail_lines: int = 2_000,
        context_lines: int = 2,
        max_events: int = 100,
        max_bytes: int = 2_000_000,
    ) -> dict[str, Any]:
        errors: dict[str, str] = {}
        control_log_path: Path | None = None
        if self.is_running and self._control is not None:
            try:
                result = self._control.request("flush_logs")
                if result.get("path"):
                    control_log_path = Path(str(result["path"]))
            except (OSError, TimeoutError, EdenControlProtocolError) as exc:
                errors["logFlush"] = f"{type(exc).__name__}: {exc}"

        status = self.diagnostic_status()
        status_error = status.pop("_collection_error", None)
        if status_error:
            errors["status"] = str(status_error)
        path = control_log_path or resolve_log_path(self.config.log_path, self.config.executable)
        report = build_game_diagnostic(
            path,
            focus=focus,
            tail_lines=tail_lines,
            context_lines=context_lines,
            max_events=max_events,
            max_bytes=max_bytes,
            status=status,
        )
        report_errors = report.setdefault("errors", {}) if errors else report.get("errors")
        if errors and isinstance(report_errors, dict):
            report_errors.update(errors)
        return report

    def _wait_for_control(self, client: ControlClient, *, timeout_s: float) -> ControlClient | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self._process is None or self._process.poll() is not None:
                return None
            if client.ping():
                return client
            time.sleep(0.1)
        return None

    def _wait_for_launch(self, target: str, *, timeout_s: float) -> None:
        assert self._launch is not None
        self._launch.begin_wait(target)
        deadline = time.monotonic() + timeout_s
        while True:
            if self._launch.target_reached() or self._launch.phase in TERMINAL_PHASES:
                return
            self._advance_launch()
            if self._launch.target_reached() or self._launch.phase in TERMINAL_PHASES:
                return
            if time.monotonic() >= deadline:
                self._launch.timeout(timeout_s)
                return
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def _advance_launch(self) -> None:
        assert self._launch is not None
        process = self._process
        if process is None or process.poll() is not None:
            return_code = process.returncode if process is not None else self._last_return_code
            self._last_return_code = return_code
            self._launch.fail(
                f"Eden exited before reaching {self._launch.target} "
                f"(return_code={return_code})",
                phase="exited",
            )
            return

        if (
            self._control is None
            and self._pending_control is not None
            and self._pending_control.ping()
        ):
            self._control = self._pending_control
            self._pending_control = None
            self._launch.transition("control_ready")

        if self._control is None:
            self._try_attach_desktop()
            return

        if self._update_path is not None and not self._load_request_attempted:
            self._load_request_attempted = True
            self._control.request(
                "load_game",
                {
                    "base_path": str(self._base_path),
                    "update_path": str(self._update_path),
                },
                timeout_s=self.config.update_timeout_s,
            )
            self._launch.transition("load_requested")

        try:
            game_status = self._control.request(
                "status", timeout_s=min(1.0, self.config.request_timeout_s)
            )
        except (OSError, TimeoutError, EdenControlProtocolError):
            return
        if game_status.get("ready") is True:
            self._launch.transition("game_ready")
            self._try_attach_desktop()

    def _try_attach_desktop(self) -> None:
        if self._desktop is not None or not IS_WINDOWS or self._process is None:
            return
        desktop = WindowsDesktopAdapter(self._process.pid)
        try:
            desktop.window_info()
        except EdenWindowError:
            return
        self._desktop = desktop
        if self._control is None and not self.config.require_control:
            self._launch.transition("desktop_ready")  # type: ignore[union-attr]

    @staticmethod
    def _validate_launch_target(target: str) -> None:
        if target not in LAUNCH_TARGETS:
            allowed = ", ".join(sorted(LAUNCH_TARGETS))
            raise ValueError(f"wait_until/target must be one of: {allowed}")

    @staticmethod
    def _launch_timeout(config: EdenConfig, target: str, timeout_s: float | None) -> float:
        if timeout_s is not None:
            if timeout_s < 0 or timeout_s > 3_600:
                raise ValueError("timeout_s must be between 0 and 3600")
            return timeout_s
        if target == "process_started":
            return 0.0
        if target == "control_ready":
            return config.control_timeout_s
        return config.startup_timeout_s

    def _wait_for_game_ready(self, *, timeout_s: float) -> dict[str, Any]:
        if self._control is None:
            raise EdenControlRequiredError("Game readiness requires the Eden control endpoint")
        deadline = time.monotonic() + timeout_s
        last_status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            self._require_running()
            try:
                last_status = self._control.request(
                    "status", timeout_s=min(1.0, self.config.request_timeout_s)
                )
            except (OSError, TimeoutError, EdenControlProtocolError):
                time.sleep(0.1)
                continue
            if last_status.get("ready") is True:
                return last_status
            time.sleep(0.1)
        raise EdenControlProtocolError(
            f"Timed out after {timeout_s:.1f}s waiting for Eden's first frame "
            f"(last_status={last_status})"
        )

    def _require_running(self) -> None:
        if not self.is_running:
            return_code = self._process.returncode if self._process is not None else None
            detail = f" (return_code={return_code})" if return_code is not None else ""
            raise EdenNotRunningError(f"No managed Eden process is running{detail}")

    def _require_desktop(self) -> WindowsDesktopAdapter:
        if self._desktop is None:
            raise EdenWindowError("The Eden desktop window is not available")
        return self._desktop

    def _capabilities(self) -> dict[str, Any]:
        if self._control is not None:
            return {
                "key_input": True,
                "switch_buttons": True,
                "touch": True,
                "multi_touch": True,
                "screenshot": True,
                "logs": True,
                "base_file": True,
                "update_file": True,
            }
        return {
            "key_input": self._desktop is not None,
            "switch_buttons": False,
            "touch": self._desktop is not None,
            "multi_touch": False,
            "screenshot": self._desktop is not None,
            "logs": True,
            "base_file": True,
            "update_file": False,
        }

    @staticmethod
    def _existing_file(value: str | os.PathLike[str], label: str) -> Path:
        path = Path(value).expanduser().resolve(strict=False)
        if not path.is_file():
            raise FileNotFoundError(f"{label.capitalize()} file was not found: {path}")
        return path

    def _game_file(self, value: str | os.PathLike[str], label: str) -> Path:
        path = self._existing_file(value, label)
        roots = self.config.allowed_game_dirs
        if roots and not any(path == root or root in path.parents for root in roots):
            allowed = ", ".join(str(root) for root in roots)
            raise PermissionError(
                f"{label.capitalize()} path is outside EDEN_ALLOWED_GAME_DIRS: {allowed}"
            )
        return path

    def _configured_load_root(self) -> Path | None:
        if self.config.executable is not None:
            executable = self.config.executable.expanduser().resolve(strict=False)
            return executable.parent / "user" / "load"
        if self.config.profile_template is not None:
            return self.config.profile_template.expanduser().resolve(strict=False) / "load"
        return None

    @staticmethod
    def _output_path(value: str | os.PathLike[str]) -> Path:
        path = Path(value).expanduser().resolve(strict=False)
        if path.suffix.casefold() != ".png":
            raise ValueError("Screenshot output path must end with .png")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
