from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

LAUNCH_TARGETS = frozenset({"process_started", "control_ready", "game_ready"})
TERMINAL_PHASES = frozenset({"exited", "failed", "stopped"})


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class LaunchState:
    """Retryable lifecycle state for one MCP-owned emulator process."""

    launch_id: str
    target: str
    phase: str = "idle"
    phase_timestamps: dict[str, str] = field(default_factory=lambda: {"idle": _now()})
    reached: set[str] = field(default_factory=set)
    timed_out: bool = False
    last_error: str | None = None

    def transition(self, phase: str) -> None:
        self.phase = phase
        self.phase_timestamps.setdefault(phase, _now())
        if phase == "process_started":
            self.reached.add("process_started")
        elif phase == "control_ready":
            self.reached.update({"process_started", "control_ready"})
        elif phase == "game_ready":
            self.reached.update({"process_started", "control_ready", "game_ready"})
        elif phase == "desktop_ready":
            self.reached.update({"process_started", "game_ready"})

    def begin_wait(self, target: str) -> None:
        self.target = target
        self.timed_out = False
        if self.phase not in TERMINAL_PHASES:
            self.last_error = None

    def timeout(self, timeout_s: float) -> None:
        self.timed_out = True
        self.last_error = f"Timed out after {timeout_s:.1f}s waiting for {self.target}"

    def fail(self, message: str, *, phase: str = "failed") -> None:
        self.last_error = message
        self.transition(phase)

    def target_reached(self) -> bool:
        return self.target in self.reached

    def as_dict(self) -> dict[str, Any]:
        return {
            "launch_id": self.launch_id,
            "phase": self.phase,
            "target": self.target,
            "target_reached": self.target_reached(),
            "timed_out": self.timed_out,
            "phase_timestamps": dict(self.phase_timestamps),
            "last_error": self.last_error,
            "retryable": not self.target_reached() and self.phase not in TERMINAL_PHASES,
        }
