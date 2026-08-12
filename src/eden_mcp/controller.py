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

from .bundle import (
    cleanup_evidence_artifacts,
    list_evidence_artifacts,
    write_evidence_bundle,
)
from .buttons import normalize_button
from .capabilities import eden_capabilities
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
from .logs import build_game_diagnostic, read_log_page, resolve_log_path
from .runtime import build_compatibility_advice, extract_runtime_metrics
from .visual import analyze_frame_sequence, frame_difference, frame_metadata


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
                load_root=self._configured_load_root(config),
            )
            self._add_profile_context(self._last_preflight, config)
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
            environment = control_process_environment(
                port,
                token,
                profile_root=self._effective_profile_root(config),
            )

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

    def terminal_control_failure(self, operation: str, exc: BaseException) -> dict[str, Any]:
        """Turn a vanished control endpoint into bounded, attributable terminal evidence."""
        with self._lock:
            process = self._process
            pid = process.pid if process is not None else self._last_pid
            return_code = process.poll() if process is not None else self._last_return_code
            terminal = process is None or return_code is not None
            if process is not None:
                self._last_pid = process.pid
            if return_code is not None:
                self._last_return_code = return_code
            return {
                "ok": False,
                "operation": operation,
                "failure": "control_endpoint_unavailable",
                "error": f"{type(exc).__name__}: {exc}",
                "terminal": terminal,
                "running": process is not None and return_code is None,
                "pid": pid,
                "return_code": return_code,
                "shutdown_attribution": "unresolved" if terminal else "not_observed",
                "controlled_shutdown_observed": False,
                "retry_recommended": not terminal,
                "next_action": (
                    "Preserve logs and existing frame evidence, then start a fresh explicit run"
                    if terminal
                    else "Re-query status once before retrying the operation"
                ),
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
                "effective_profile_root": str(self._effective_profile_root())
                if self._effective_profile_root() is not None
                else None,
                "effective_load_root": str(self._configured_load_root())
                if self._configured_load_root() is not None
                else None,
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

    def capability_manifest(self, *, session_id: str = "default") -> dict[str, Any]:
        with self._lock:
            backend = (
                "eden-control"
                if self._control is not None
                else "windows-desktop"
                if self._desktop is not None
                else None
            )
            return eden_capabilities(
                backend=backend,
                running=self.is_running,
                require_control=self.config.require_control,
                session_id=session_id,
            )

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
            result = inspect_launch(
                base,
                update,
                application_id=application_id,
                patch_path=patch,
                expect_patch=expect_patch,
                load_root=self._configured_load_root(),
            )
            self._add_profile_context(result)
            return result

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

    def press_button_chord(
        self,
        buttons: list[str],
        *,
        hold_ms: int = 100,
        player: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_running()
            if not buttons or len(buttons) > 16:
                raise ValueError("buttons must contain between 1 and 16 entries")
            normalized = list(dict.fromkeys(normalize_button(item) for item in buttons))
            if hold_ms < 0 or hold_ms > 10_000:
                raise ValueError("hold_ms must be between 0 and 10000")
            if player < 0 or player > 9:
                raise ValueError("player must be between 0 and 9")
            if self._control is None:
                raise EdenControlRequiredError(
                    "Switch button chords require the in-process Eden control endpoint"
                )

            pressed: list[str] = []
            try:
                for button in normalized:
                    self._control.request(
                        "button",
                        {"button": button, "action": "down", "hold_ms": 0, "player": player},
                    )
                    pressed.append(button)
                if hold_ms:
                    time.sleep(hold_ms / 1_000)
            finally:
                for button in reversed(pressed):
                    with suppress(OSError, TimeoutError, EdenControlProtocolError):
                        self._control.request(
                            "button",
                            {"button": button, "action": "up", "hold_ms": 0, "player": player},
                        )
            return {"buttons": normalized, "hold_ms": hold_ms, "player": player}

    def run_input_script(
        self,
        steps: list[dict[str, Any]],
        *,
        release_at_end: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            self._require_running()
            self._validate_input_steps(steps)
            started_at = datetime.now(UTC)
            results: list[dict[str, Any]] = []
            held_buttons: list[tuple[str, int]] = []
            held_keys: list[str] = []
            error: dict[str, Any] | None = None
            try:
                for index, step in enumerate(steps):
                    step_started = time.monotonic()
                    try:
                        result = self._run_input_step(
                            step,
                            held_buttons=held_buttons,
                            held_keys=held_keys,
                        )
                    except Exception as exc:
                        error = {
                            "step": index,
                            "operation": step["op"],
                            "type": type(exc).__name__,
                            "message": str(exc),
                        }
                        results.append(
                            {
                                "index": index,
                                "operation": step["op"],
                                "ok": False,
                                "duration_ms": round((time.monotonic() - step_started) * 1_000, 3),
                                "error": error,
                            }
                        )
                        break
                    results.append(
                        {
                            "index": index,
                            "operation": step["op"],
                            "ok": True,
                            "duration_ms": round((time.monotonic() - step_started) * 1_000, 3),
                            "result": result,
                        }
                    )
            finally:
                if error is not None or release_at_end:
                    self._release_script_inputs(held_buttons, held_keys)

            finished_at = datetime.now(UTC)
            return {
                "started_at": started_at.isoformat(),
                "finished_at": finished_at.isoformat(),
                "duration_ms": round((finished_at - started_at).total_seconds() * 1_000, 3),
                "completed": error is None and len(results) == len(steps),
                "steps_requested": len(steps),
                "steps_completed": sum(item["ok"] for item in results),
                "results": results,
                "error": error,
                "inputs_released": error is not None or release_at_end,
            }

    def _run_input_step(
        self,
        step: dict[str, Any],
        *,
        held_buttons: list[tuple[str, int]],
        held_keys: list[str],
    ) -> dict[str, Any]:
        operation = step["op"]
        if operation == "wait":
            duration_ms = int(step.get("duration_ms", 0))
            if duration_ms:
                time.sleep(duration_ms / 1_000)
            return {"duration_ms": duration_ms}
        if operation == "button_chord":
            return self.press_button_chord(
                list(step["buttons"]),
                hold_ms=int(step.get("hold_ms", 100)),
                player=int(step.get("player", 0)),
            )
        if operation == "button":
            action = str(step.get("action", "tap"))
            player = int(step.get("player", 0))
            result = self.press_button(
                str(step["button"]),
                action=action,
                hold_ms=int(step.get("hold_ms", 50)),
                player=player,
            )
            marker = (str(result["button"]), player)
            if action == "down" and marker not in held_buttons:
                held_buttons.append(marker)
            elif action == "up" and marker in held_buttons:
                held_buttons.remove(marker)
            return result
        if operation == "key":
            action = str(step.get("action", "tap"))
            result = self.press_key(
                str(step["key"]),
                action=action,
                hold_ms=int(step.get("hold_ms", 50)),
                modifiers=list(step.get("modifiers", [])),
            )
            marker = str(result["key"])
            if action == "down" and marker not in held_keys:
                held_keys.append(marker)
            elif action == "up" and marker in held_keys:
                held_keys.remove(marker)
            return result
        if operation == "touch":
            return self.touch(
                float(step["x"]),
                float(step["y"]),
                action=str(step.get("action", "tap")),
                end_x=float(step["end_x"]) if step.get("end_x") is not None else None,
                end_y=float(step["end_y"]) if step.get("end_y") is not None else None,
                duration_ms=int(step.get("duration_ms", 100)),
                finger_id=int(step.get("finger_id", 0)),
                source_width=int(step["source_width"])
                if step.get("source_width") is not None
                else None,
                source_height=int(step["source_height"])
                if step.get("source_height") is not None
                else None,
            )
        if operation == "wait_visual_change":
            baseline, _ = self.screenshot()
            timeout_ms = int(step.get("timeout_ms", 10_000))
            poll_ms = int(step.get("poll_ms", 500))
            threshold = float(step.get("threshold", 0.01))
            deadline = time.monotonic() + timeout_ms / 1_000
            last_difference = 0.0
            captures = 1
            while time.monotonic() < deadline:
                time.sleep(min(poll_ms / 1_000, max(0.0, deadline - time.monotonic())))
                current, _ = self.screenshot()
                captures += 1
                last_difference = frame_difference(baseline, current)
                if last_difference > threshold:
                    return {
                        "changed": True,
                        "difference": last_difference,
                        "threshold": threshold,
                        "captures": captures,
                    }
            raise TimeoutError(
                f"No visual change above {threshold:.4f} within {timeout_ms}ms "
                f"(last_difference={last_difference:.4f})"
            )
        raise AssertionError(operation)

    def _release_script_inputs(
        self, held_buttons: list[tuple[str, int]], held_keys: list[str]
    ) -> None:
        for button, player in reversed(held_buttons):
            with suppress(Exception):
                self.press_button(button, action="up", hold_ms=0, player=player)
        for key in reversed(held_keys):
            with suppress(Exception):
                self.press_key(key, action="up", hold_ms=0)
        held_buttons.clear()
        held_keys.clear()

    @staticmethod
    def _validate_input_steps(steps: list[dict[str, Any]]) -> None:
        if not steps or len(steps) > 100:
            raise ValueError("steps must contain between 1 and 100 operations")
        allowed: dict[str, set[str]] = {
            "wait": {"op", "duration_ms"},
            "button": {"op", "button", "action", "hold_ms", "player"},
            "button_chord": {"op", "buttons", "hold_ms", "player"},
            "key": {"op", "key", "action", "hold_ms", "modifiers"},
            "touch": {
                "op",
                "x",
                "y",
                "action",
                "end_x",
                "end_y",
                "duration_ms",
                "finger_id",
                "source_width",
                "source_height",
            },
            "wait_visual_change": {"op", "timeout_ms", "poll_ms", "threshold"},
        }
        budget_ms = 0
        for index, step in enumerate(steps):
            if not isinstance(step, dict) or not isinstance(step.get("op"), str):
                raise ValueError(f"steps[{index}] must be an object with an op string")
            operation = step["op"]
            if operation not in allowed:
                raise ValueError(f"Unsupported steps[{index}].op: {operation}")
            unknown = set(step).difference(allowed[operation])
            if unknown:
                raise ValueError(f"Unknown fields in steps[{index}]: {', '.join(sorted(unknown))}")
            if operation == "wait":
                duration_ms = int(step.get("duration_ms", 0))
                if duration_ms < 0 or duration_ms > 60_000:
                    raise ValueError(f"steps[{index}].duration_ms must be between 0 and 60000")
                budget_ms += duration_ms
            elif operation in {"button", "button_chord", "key"}:
                hold_ms = int(step.get("hold_ms", 100 if operation == "button_chord" else 50))
                if hold_ms < 0 or hold_ms > 10_000:
                    raise ValueError(f"steps[{index}].hold_ms must be between 0 and 10000")
                budget_ms += hold_ms
                if operation == "button":
                    if not isinstance(step.get("button"), str):
                        raise ValueError(f"steps[{index}].button is required")
                    normalize_button(str(step["button"]))
                    if step.get("action", "tap") not in {"tap", "down", "up"}:
                        raise ValueError(f"steps[{index}].action must be tap, down, or up")
                    player = int(step.get("player", 0))
                    if player < 0 or player > 9:
                        raise ValueError(f"steps[{index}].player must be between 0 and 9")
                elif operation == "button_chord":
                    buttons = step.get("buttons")
                    if not isinstance(buttons, list) or not 1 <= len(buttons) <= 16:
                        raise ValueError(f"steps[{index}].buttons must contain 1-16 buttons")
                    if not all(isinstance(item, str) for item in buttons):
                        raise ValueError(f"steps[{index}].buttons must contain strings")
                    for button in buttons:
                        normalize_button(button)
                else:
                    if not isinstance(step.get("key"), str):
                        raise ValueError(f"steps[{index}].key is required")
                    normalize_key(str(step["key"]))
                    if step.get("action", "tap") not in {"tap", "down", "up"}:
                        raise ValueError(f"steps[{index}].action must be tap, down, or up")
                    modifiers = step.get("modifiers", [])
                    if not isinstance(modifiers, list) or not all(
                        isinstance(item, str) for item in modifiers
                    ):
                        raise ValueError(f"steps[{index}].modifiers must contain strings")
                    for modifier in modifiers:
                        normalize_key(modifier)
            elif operation == "touch":
                if step.get("x") is None or step.get("y") is None:
                    raise ValueError(f"steps[{index}].x and y are required")
                action = step.get("action", "tap")
                if action not in {"tap", "long_press", "swipe", "down", "move", "up"}:
                    raise ValueError(f"steps[{index}].action is invalid")
                if action == "swipe" and (step.get("end_x") is None or step.get("end_y") is None):
                    raise ValueError(f"steps[{index}] swipe requires end_x and end_y")
                duration_ms = int(step.get("duration_ms", 100))
                if duration_ms < 0 or duration_ms > 10_000:
                    raise ValueError(f"steps[{index}].duration_ms must be between 0 and 10000")
                finger_id = int(step.get("finger_id", 0))
                if finger_id < 0 or finger_id > 15:
                    raise ValueError(f"steps[{index}].finger_id must be between 0 and 15")
                budget_ms += duration_ms
            elif operation == "wait_visual_change":
                timeout_ms = int(step.get("timeout_ms", 10_000))
                poll_ms = int(step.get("poll_ms", 500))
                threshold = float(step.get("threshold", 0.01))
                if timeout_ms < 50 or timeout_ms > 60_000:
                    raise ValueError(f"steps[{index}].timeout_ms must be between 50 and 60000")
                if poll_ms < 50 or poll_ms > 10_000:
                    raise ValueError(f"steps[{index}].poll_ms must be between 50 and 10000")
                if threshold < 0 or threshold > 0.25:
                    raise ValueError(f"steps[{index}].threshold must be between 0 and 0.25")
                budget_ms += timeout_ms
        if budget_ms < 0 or budget_ms > 300_000:
            raise ValueError("declared input script duration must be between 0 and 300000ms")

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
                try:
                    data, _ = self.screenshot()
                except (
                    OSError,
                    TimeoutError,
                    EdenControlProtocolError,
                    EdenNotRunningError,
                ) as exc:
                    analysis = (
                        analyze_frame_sequence(frames, threshold=threshold)
                        if len(frames) >= 2
                        else {
                            "classification": "inconclusive",
                            "confidence": "low",
                            "reason": "fewer than two frames completed",
                        }
                    )
                    return (
                        {
                            "captured_at": datetime.now(UTC).isoformat(),
                            "count": len(frames),
                            "requested_count": count,
                            "complete": False,
                            "interval_ms": interval_ms,
                            "frames": metadata,
                            "analysis": analysis,
                            "terminal_failure": self.terminal_control_failure(
                                "capture_sequence", exc
                            ),
                        },
                        frames,
                    )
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
                    "requested_count": count,
                    "complete": True,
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
        cursor: str | None = None,
        minimum_level: str = "trace",
        max_bytes: int = 1_000_000,
    ) -> dict[str, Any]:
        control_log_path: Path | None = None
        if self.is_running and self._control is not None:
            result = self._control.request("flush_logs")
            if result.get("path"):
                control_log_path = Path(str(result["path"]))
        executable = self.config.executable
        path = control_log_path or resolve_log_path(self.config.log_path, executable)
        return read_log_page(
            path,
            cursor=cursor,
            limit=tail_lines,
            contains=contains,
            minimum_level=minimum_level,
            max_bytes=max_bytes,
        )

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

    def export_diagnostics(
        self,
        *,
        focus: str = "all",
        tail_lines: int = 2_000,
        context_lines: int = 2,
        max_events: int = 100,
        max_bytes: int = 2_000_000,
        include_screenshot: bool = False,
        redact_paths: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            report = self.diagnose_game_issue(
                focus=focus,
                tail_lines=tail_lines,
                context_lines=context_lines,
                max_events=max_events,
                max_bytes=max_bytes,
            )
            screenshot: bytes | None = None
            screenshot_error: str | None = None
            if include_screenshot:
                try:
                    screenshot, _ = self.screenshot()
                except Exception as exc:
                    screenshot_error = f"{type(exc).__name__}: {exc}"
                    report.setdefault("errors", {})["screenshot"] = screenshot_error
            result = write_evidence_bundle(
                self._diagnostics_root(),
                report,
                screenshot=screenshot,
                redact_paths=redact_paths,
            )
            result["screenshot_included"] = screenshot is not None
            if screenshot_error:
                result["screenshot_error"] = screenshot_error
            return result

    def runtime_metrics(self, *, sample_ms: int = 1_000) -> dict[str, Any]:
        with self._lock:
            if sample_ms < 0 or sample_ms > 10_000:
                raise ValueError("sample_ms must be between 0 and 10000")
            before: dict[str, Any] | None = None
            after: dict[str, Any] | None = None
            status_error: str | None = None
            terminal_failure: dict[str, Any] | None = None
            started = time.monotonic()
            if self.is_running and self._control is not None:
                try:
                    before = self._control.request("status")
                    if sample_ms:
                        time.sleep(sample_ms / 1_000)
                    after = self._control.request("status")
                except (OSError, TimeoutError, EdenControlProtocolError) as exc:
                    status_error = f"{type(exc).__name__}: {exc}"
                    terminal_failure = self.terminal_control_failure("runtime_metrics", exc)
            elapsed = time.monotonic() - started
            frame_before = self._frame_counter(before)
            frame_after = self._frame_counter(after)
            observed_fps = (
                (frame_after - frame_before) / elapsed
                if frame_before is not None
                and frame_after is not None
                and frame_after >= frame_before
                and elapsed > 0
                else None
            )
            log_metrics: dict[str, Any] = {}
            log_error: str | None = None
            try:
                logs = self.get_logs(tail_lines=2_000, max_bytes=2_000_000)
                log_metrics = extract_runtime_metrics(str(logs.get("text", "")))
            except (OSError, ValueError, FileNotFoundError, EdenControlProtocolError) as exc:
                log_error = f"{type(exc).__name__}: {exc}"
            return {
                "sample_ms": sample_ms,
                "elapsed_ms": round(elapsed * 1_000, 3),
                "running": self.is_running,
                "pid": self._process.pid if self.is_running and self._process else None,
                "backend": (
                    "eden-control"
                    if self._control is not None
                    else "windows-desktop"
                    if self._desktop is not None
                    else None
                ),
                "frame_counter_before": frame_before,
                "frame_counter_after": frame_after,
                "observed_fps": observed_fps,
                "status_before": before,
                "status_after": after,
                "logs": log_metrics,
                "errors": {
                    key: value
                    for key, value in {"status": status_error, "logs": log_error}.items()
                    if value
                },
                "terminal_failure": terminal_failure,
            }

    def compatibility_advice(self, *, focus: str = "all") -> dict[str, Any]:
        with self._lock:
            report = self.diagnose_game_issue(focus=focus)
            metrics = self.runtime_metrics(sample_ms=0)
            return build_compatibility_advice(report, metrics)

    def list_artifacts(self) -> dict[str, Any]:
        root = self._diagnostics_root()
        artifacts = list_evidence_artifacts(root)
        return {
            "root": str(root),
            "artifacts": artifacts,
            "total_bytes": sum(int(item["bytes"]) for item in artifacts),
        }

    def cleanup_artifacts(
        self,
        *,
        older_than_days: int = 30,
        keep_latest: int = 5,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        return cleanup_evidence_artifacts(
            self._diagnostics_root(),
            older_than_days=older_than_days,
            keep_latest=keep_latest,
            dry_run=dry_run,
        )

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
    def _frame_counter(status: dict[str, Any] | None) -> int | None:
        if not status:
            return None
        for key in ("frame_number", "frameNumber", "frames", "frame"):
            value = status.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
        return None

    def _diagnostics_root(self) -> Path:
        root = (
            self.config.executable.expanduser().resolve(strict=False).parent
            if self.config.executable is not None
            else self.config.portable_root
            or Path.cwd().resolve(strict=False)
        )
        return root / ".eden-mcp" / "diagnostics"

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

    def _effective_profile_root(self, config: EdenConfig | None = None) -> Path | None:
        selected = config or self.config
        executable = (
            selected.executable.expanduser().resolve(strict=False)
            if selected.executable is not None
            else None
        )
        return selected.effective_profile_root(executable)

    def _configured_load_root(self, config: EdenConfig | None = None) -> Path | None:
        profile = self._effective_profile_root(config)
        return profile / "load" if profile is not None else None

    def _add_profile_context(
        self, result: dict[str, Any], config: EdenConfig | None = None
    ) -> None:
        profile = self._effective_profile_root(config)
        load_root = self._configured_load_root(config)
        result["effective_profile_root"] = str(profile) if profile is not None else None
        result["effective_load_root"] = str(load_root) if load_root is not None else None

    @staticmethod
    def _output_path(value: str | os.PathLike[str]) -> Path:
        path = Path(value).expanduser().resolve(strict=False)
        if path.suffix.casefold() != ".png":
            raise ValueError("Screenshot output path must end with .png")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
