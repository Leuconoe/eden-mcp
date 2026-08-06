from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class LogResult:
    path: Path
    text: str
    returned_lines: int
    truncated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "text": self.text,
            "returned_lines": self.returned_lines,
            "truncated": self.truncated,
        }


def candidate_log_paths(executable: Path | None = None) -> list[Path]:
    candidates: list[Path] = []
    if executable is not None:
        candidates.append(executable.resolve(strict=False).parent / "user" / "log" / "eden_log.txt")

    appdata = os.getenv("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / "Eden" / "log" / "eden_log.txt")

    xdg_data = os.getenv("XDG_DATA_HOME")
    if xdg_data:
        candidates.append(Path(xdg_data) / "eden" / "log" / "eden_log.txt")
    else:
        candidates.append(Path.home() / ".local" / "share" / "eden" / "log" / "eden_log.txt")

    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate.resolve(strict=False)).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def resolve_log_path(configured: Path | None, executable: Path | None = None) -> Path:
    if configured is not None:
        return configured.expanduser().resolve(strict=False)
    candidates = candidate_log_paths(executable)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve(strict=False)
    if candidates:
        return candidates[0].resolve(strict=False)
    return (Path.cwd() / "eden_log.txt").resolve(strict=False)


def read_log_tail(
    path: Path,
    *,
    tail_lines: int = 200,
    contains: str | None = None,
    max_bytes: int = 1_000_000,
) -> LogResult:
    if tail_lines < 1 or tail_lines > 10_000:
        raise ValueError("tail_lines must be between 1 and 10000")
    if max_bytes < 1_024 or max_bytes > 20_000_000:
        raise ValueError("max_bytes must be between 1024 and 20000000")
    if not path.is_file():
        raise FileNotFoundError(f"Eden log file was not found: {path}")

    size = path.stat().st_size
    start = max(0, size - max_bytes)
    with path.open("rb") as handle:
        handle.seek(start)
        raw = handle.read(max_bytes)

    text = raw.decode("utf-8", errors="replace")
    if start:
        first_newline = text.find("\n")
        text = text[first_newline + 1 :] if first_newline >= 0 else ""
    lines = text.splitlines()
    if contains:
        needle = contains.casefold()
        lines = [line for line in lines if needle in line.casefold()]
    selected = lines[-tail_lines:]
    return LogResult(
        path=path,
        text="\n".join(selected),
        returned_lines=len(selected),
        truncated=start > 0 or len(lines) > len(selected),
    )
