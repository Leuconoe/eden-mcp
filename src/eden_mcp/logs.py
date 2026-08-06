from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DIAGNOSTIC_FOCUSES = {
    "all",
    "game_load_failure",
    "patch_loop",
    "video_loop",
    "patch_not_applied",
}

_LEVELS = ("trace", "debug", "info", "notice", "warning", "error", "critical", "unknown")
_SEVERITY_RANK = {level: index for index, level in enumerate(_LEVELS)}
_EDEN_LINE = re.compile(
    r"^\[\s*(?P<timestamp>[^\]]+)\]\s+"
    r"(?P<category>.*?)\s+<(?P<level>Trace|Debug|Info|Notice|Warning|Error|Critical)>\s*"
    r"(?P<body>.*)$",
    re.IGNORECASE,
)
_SIMPLE_LINE = re.compile(
    r"^\[(?P<level>Trace|Debug|Info|Notice|Warning|Error|Critical)\]\s*(?P<body>.*)$",
    re.IGNORECASE,
)
_SOURCE_PREFIX = re.compile(r"^(?P<source>\S+:\d+:[^:]+):\s*(?P<message>.*)$")
_HEX_VALUE = re.compile(r"\b0x[0-9a-f]+\b", re.IGNORECASE)
_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_WHITESPACE = re.compile(r"\s+")

_LOAD_SUBJECT = re.compile(
    r"\b(?:load(?:er|ing)?|boot|application|program|nca|nsp|xci|rom|title|key|ticket|firmware)\b",
    re.IGNORECASE,
)
_PATCH_SUBJECT = re.compile(
    r"\b(?:patch(?:romfs)?|mod|romfs|exefs|layeredfs|update|translation|locali[sz]ation)\b",
    re.IGNORECASE,
)
_VIDEO_SUBJECT = re.compile(
    r"\b(?:video|movie|cutscene|nvdec|ffmpeg|codec|decoder|demux|media)\b",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(
    r"\b(?:fail(?:ed|ure)?|error|invalid|corrupt(?:ed)?|missing|not found|not applied|"
    r"disabled|skipped|ignored|unsupported|timeout|timed out|retry(?:ing)?|stuck|"
    r"stall(?:ed)?|loop)\b",
    re.IGNORECASE,
)
_PATCH_SUCCESS = re.compile(
    r"\b(?:applied successfully|successfully applied|mounted|enabled|loaded)\b",
    re.IGNORECASE,
)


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


@dataclass(frozen=True, slots=True)
class ParsedLogLine:
    line: int
    raw: str
    timestamp: str | None
    level: str
    category: str | None
    source: str | None
    message: str

    def as_entry(self, *, context: list[str] | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "cursor": str(self.line),
            "timestamp": self.timestamp,
            "level": self.level,
            "category": self.category,
            "source": self.source,
            "message": self.message,
            "raw": self.raw,
        }
        if context is not None:
            result["context"] = context
        return result


def read_log_page(
    path: Path,
    *,
    cursor: str | None = None,
    limit: int = 200,
    contains: str | None = None,
    minimum_level: str = "trace",
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:
    """Read a bounded log page using an opaque byte cursor that survives normal appends."""
    if limit < 1 or limit > 2_000:
        raise ValueError("limit must be between 1 and 2000")
    if max_bytes < 1_024 or max_bytes > 20_000_000:
        raise ValueError("max_bytes must be between 1024 and 20000000")
    normalized_level = minimum_level.casefold()
    if normalized_level not in _SEVERITY_RANK:
        raise ValueError(f"minimum_level must be one of: {', '.join(_LEVELS)}")
    if not path.is_file():
        raise FileNotFoundError(f"Eden log file was not found: {path}")

    resolved = path.resolve(strict=True)
    info = resolved.stat()
    file_id = _log_file_id(resolved, info)
    reset = False
    reset_reason: str | None = None
    if cursor is None:
        start = max(0, info.st_size - max_bytes)
        initial = True
    else:
        payload = _decode_log_cursor(cursor)
        start = int(payload["offset"])
        initial = False
        if payload["file"] != file_id:
            start = 0
            reset = True
            reset_reason = "log_rotated"
        elif start > info.st_size:
            start = 0
            reset = True
            reset_reason = "log_truncated"

    with resolved.open("rb") as handle:
        handle.seek(start)
        raw = handle.read(max_bytes)
    base_offset = start
    if start > 0 and initial:
        chunk_end = start + len(raw)
        newline = raw.find(b"\n")
        if newline < 0:
            raw = b""
            base_offset = chunk_end
        else:
            raw = raw[newline + 1 :]
            base_offset = start + newline + 1

    reached_end = base_offset + len(raw) >= info.st_size
    if raw and not reached_end and not raw.endswith(b"\n"):
        newline = raw.rfind(b"\n")
        raw = raw[: newline + 1] if newline >= 0 else b""

    records: list[tuple[int, ParsedLogLine]] = []
    offset = base_offset
    needle = contains.casefold() if contains else None
    for index, encoded in enumerate(raw.splitlines(keepends=True), start=1):
        offset += len(encoded)
        text = encoded.rstrip(b"\r\n").decode("utf-8", errors="replace")
        parsed = parse_log_line(text, index)
        if _SEVERITY_RANK[parsed.level] < _SEVERITY_RANK[normalized_level]:
            continue
        if needle and needle not in text.casefold():
            continue
        records.append((offset, parsed))

    selected = records[-limit:] if initial else records[:limit]
    consumed_offset = (
        base_offset + len(raw)
        if initial or len(records) <= limit
        else selected[-1][0]
        if selected
        else base_offset + len(raw)
    )
    entries = []
    for entry_offset, parsed in selected:
        entry = parsed.as_entry()
        entry["cursor"] = _encode_log_cursor(file_id, entry_offset)
        entries.append(entry)
    return {
        "path": str(resolved),
        "entries": entries,
        "returned_lines": len(entries),
        "text": "\n".join(item["raw"] for item in entries),
        "next_cursor": _encode_log_cursor(file_id, consumed_offset),
        "truncated": initial and (start > 0 or len(records) > len(selected)),
        "cursor_reset": reset,
        "cursor_reset_reason": reset_reason,
    }


def _log_file_id(path: Path, info: os.stat_result) -> str:
    identity = f"{str(path).casefold()}\0{info.st_dev}\0{info.st_ino or info.st_ctime_ns}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


def _encode_log_cursor(file_id: str, offset: int) -> str:
    payload = json.dumps(
        {"v": 1, "file": file_id, "offset": offset}, separators=(",", ":")
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_log_cursor(cursor: str) -> dict[str, Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if (
            not isinstance(payload, dict)
            or payload.get("v") != 1
            or not isinstance(payload.get("file"), str)
            or not isinstance(payload.get("offset"), int)
            or payload["offset"] < 0
        ):
            raise ValueError
        return payload
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error) as exc:
        raise ValueError("cursor is not a valid Eden opaque log cursor") from exc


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


def parse_log_line(raw: str, line: int) -> ParsedLogLine:
    match = _EDEN_LINE.match(raw)
    timestamp: str | None = None
    category: str | None = None
    if match is not None:
        timestamp = match.group("timestamp").strip()
        category = match.group("category").strip() or None
        level = match.group("level").casefold()
        body = match.group("body").strip()
    else:
        match = _SIMPLE_LINE.match(raw)
        if match is None:
            return ParsedLogLine(line, raw, None, "unknown", None, None, raw)
        level = match.group("level").casefold()
        body = match.group("body").strip()

    source_match = _SOURCE_PREFIX.match(body)
    if source_match is None:
        source = None
        message = body
    else:
        source = source_match.group("source")
        message = source_match.group("message")
    return ParsedLogLine(line, raw, timestamp, level, category, source, message)


def _validate_diagnostic_limits(
    focus: str, tail_lines: int, context_lines: int, max_events: int, max_bytes: int
) -> None:
    if focus not in DIAGNOSTIC_FOCUSES:
        choices = ", ".join(sorted(DIAGNOSTIC_FOCUSES))
        raise ValueError(f"focus must be one of: {choices}")
    if tail_lines < 1 or tail_lines > 10_000:
        raise ValueError("tail_lines must be between 1 and 10000")
    if context_lines < 0 or context_lines > 10:
        raise ValueError("context_lines must be between 0 and 10")
    if max_events < 1 or max_events > 500:
        raise ValueError("max_events must be between 1 and 500")
    if max_bytes < 1_024 or max_bytes > 20_000_000:
        raise ValueError("max_bytes must be between 1024 and 20000000")


def _rotated_log_candidates(path: Path) -> list[Path]:
    return [
        path,
        path.with_name(f"{path.name}.old.txt"),
        path.with_name(f"{path.stem}.old{path.suffix}"),
    ]


def _select_diagnostic_log(path: Path) -> tuple[Path, bool]:
    candidates = _rotated_log_candidates(path)
    for index, candidate in enumerate(candidates):
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate, index > 0
    return path, False


def _bounded_log_text(path: Path, *, tail_lines: int, max_bytes: int) -> tuple[str, dict[str, Any]]:
    size = path.stat().st_size
    start = max(0, size - max_bytes)
    with path.open("rb") as handle:
        handle.seek(start)
        raw = handle.read(max_bytes)
    text = raw.decode("utf-8", errors="replace")
    if start:
        first_newline = text.find("\n")
        text = text[first_newline + 1 :] if first_newline >= 0 else ""
    bounded_lines = text.splitlines()
    selected = bounded_lines[-tail_lines:]
    return "\n".join(selected), {
        "sizeBytes": size,
        "readBytes": len(raw),
        "returnedLines": len(selected),
        "truncated": start > 0 or len(bounded_lines) > len(selected),
    }


def _normalize_message(message: str) -> str:
    normalized = _HEX_VALUE.sub("0x<hex>", message)
    normalized = _NUMBER.sub("<number>", normalized)
    return _WHITESPACE.sub(" ", normalized).strip()[:500]


def _matching_entries(
    entries: list[ParsedLogLine], pattern: re.Pattern[str]
) -> list[ParsedLogLine]:
    return [entry for entry in entries if pattern.search(entry.message)]


def _evidence(entries: list[ParsedLogLine], *, limit: int = 5) -> list[str]:
    return [f"line {entry.line}: {entry.message[:300]}" for entry in entries[-limit:]]


def _hint(
    category: str,
    confidence: str,
    evidence: list[str],
    summary: str,
    recommendations: list[str],
) -> dict[str, Any]:
    return {
        "category": category,
        "confidence": confidence,
        "summary": summary,
        "evidence": evidence,
        "recommendations": recommendations,
    }


def _build_hints(
    entries: list[ParsedLogLine],
    repetitions: list[dict[str, Any]],
    *,
    focus: str,
    status: dict[str, Any],
) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    severe = [
        entry for entry in entries if _SEVERITY_RANK[entry.level] >= _SEVERITY_RANK["warning"]
    ]

    load_entries = [
        entry
        for entry in entries
        if _LOAD_SUBJECT.search(entry.message)
        and (_NEGATIVE.search(entry.message) or entry in severe)
    ]
    start_error = status.get("last_start_error")
    exited = not status.get("running", False) and status.get("return_code") not in {None, 0}
    if load_entries or start_error or exited:
        evidence = _evidence(load_entries)
        if start_error:
            evidence.insert(0, f"last_start_error={start_error}")
        if exited:
            evidence.insert(0, f"process return_code={status.get('return_code')}")
        hints.append(
            _hint(
                "game_load_failure",
                "high"
                if start_error
                or exited
                or any(e.level in {"error", "critical"} for e in load_entries)
                else "medium",
                evidence,
                "Eden did not start cleanly or logged a game-loading failure.",
                [
                    "Check the base title, keys, firmware, and update/title-ID match.",
                    "Inspect the listed loader event with its surrounding context.",
                ],
            )
        )

    repeated_patch = [
        item
        for item in repetitions
        if _PATCH_SUBJECT.search(str(item["sample"]))
        and _NEGATIVE.search(str(item["sample"]))
        and not _PATCH_SUCCESS.search(str(item["sample"]))
    ]
    patch_failures = [
        entry
        for entry in entries
        if _PATCH_SUBJECT.search(entry.message)
        and _NEGATIVE.search(entry.message)
        and not _PATCH_SUCCESS.search(entry.message)
    ]
    if repeated_patch or any(
        re.search(r"\b(?:retry|reload|restart|loop|stall)", e.message, re.I) for e in patch_failures
    ):
        repeat_evidence = [
            f"repeated {item['count']} times "
            f"(lines {item['firstLine']}-{item['lastLine']}): {item['sample']}"
            for item in repeated_patch[:3]
        ]
        hints.append(
            _hint(
                "patch_loop",
                "high" if repeated_patch else "medium",
                repeat_evidence + _evidence(patch_failures),
                "Patch-related failure or retry messages repeat and may prevent progression.",
                [
                    "Verify the patch targets the same title ID and game/update version.",
                    "Compare screenshots over time; log repetition alone cannot prove "
                    "a screen loop.",
                ],
            )
        )

    repeated_video = [
        item
        for item in repetitions
        if _VIDEO_SUBJECT.search(str(item["sample"])) and _NEGATIVE.search(str(item["sample"]))
    ]
    video_failures = [
        entry
        for entry in entries
        if _VIDEO_SUBJECT.search(entry.message)
        and (_NEGATIVE.search(entry.message) or entry.level in {"warning", "error", "critical"})
    ]
    if repeated_video or video_failures:
        repeat_evidence = [
            f"repeated {item['count']} times "
            f"(lines {item['firstLine']}-{item['lastLine']}): {item['sample']}"
            for item in repeated_video[:3]
        ]
        hints.append(
            _hint(
                "video_loop",
                "high" if repeated_video else "medium",
                repeat_evidence + _evidence(video_failures),
                "Video decoder/media errors may explain a cutscene or playback loop.",
                [
                    "Check decoder/backend settings and the first video error in context.",
                    "Capture multiple frames over time to confirm that playback is "
                    "actually looping.",
                ],
            )
        )

    patch_entries = _matching_entries(entries, _PATCH_SUBJECT)
    patch_negative = [
        entry
        for entry in patch_entries
        if _NEGATIVE.search(entry.message) and not _PATCH_SUCCESS.search(entry.message)
    ]
    patch_positive = [entry for entry in patch_entries if _PATCH_SUCCESS.search(entry.message)]
    update_expected = bool(status.get("update_path"))
    if patch_negative or (update_expected and not patch_positive):
        evidence = _evidence(patch_negative or patch_entries)
        if update_expected:
            evidence.insert(0, f"update_path={status.get('update_path')}")
        hints.append(
            _hint(
                "patch_not_applied",
                "high" if patch_negative else "medium",
                evidence,
                "The expected update/localization patch was not observed as successfully applied.",
                [
                    "Confirm title ID, patch directory layout, update version, and enabled "
                    "mod state.",
                    "After mount succeeds, verify Korean text from a fresh screenshot or "
                    "OCR sample.",
                ],
            )
        )
    elif focus == "patch_not_applied" and patch_positive:
        hints.append(
            _hint(
                "patch_not_applied",
                "low",
                _evidence(patch_positive),
                "Patch application is logged, but rendered Korean text cannot be verified "
                "from logs.",
                [
                    "Capture the affected screen and compare it with the expected Korean strings.",
                    "Check language selection, font glyph coverage, and patch precedence.",
                ],
            )
        )

    if focus != "all":
        selected = [item for item in hints if item["category"] == focus]
        if not selected:
            selected.append(
                _hint(
                    focus,
                    "low",
                    ["No matching failure signature was found in the bounded log window."],
                    "The requested issue is inconclusive from the available status and logs.",
                    [
                        "Increase tail_lines/max_bytes and collect screenshots or "
                        "reproduction steps."
                    ],
                )
            )
        return selected
    return hints


def build_game_diagnostic(
    path: Path,
    *,
    focus: str = "all",
    tail_lines: int = 2_000,
    context_lines: int = 2,
    max_events: int = 100,
    max_bytes: int = 2_000_000,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _validate_diagnostic_limits(focus, tail_lines, context_lines, max_events, max_bytes)
    requested = path.expanduser().resolve(strict=False)
    selected, used_rotated = _select_diagnostic_log(requested)
    process_status = status or {}
    report: dict[str, Any] = {
        "reportVersion": "1.0",
        "capturedAt": datetime.now(UTC).isoformat(),
        "focus": focus,
        "status": process_status,
        "logs": {
            "available": False,
            "requestedPath": str(requested),
            "selectedPath": str(selected),
            "usedRotated": used_rotated,
            "text": "",
            "entries": [],
            "truncated": False,
        },
        "observations": {
            "logSummary": {
                "returnedEntries": 0,
                "errorCount": 0,
                "warningCount": 0,
                "levels": {},
                "repeatedMessages": [],
            },
            "events": [],
            "hints": [],
        },
        "limitations": [
            "Log heuristics cannot prove that rendered frames are looping.",
            "A successful patch mount does not prove that Korean text or glyphs are rendered.",
            "Only the bounded local log window shown in this report was analyzed.",
        ],
    }
    if not selected.is_file() or selected.stat().st_size == 0:
        report["errors"] = {"logs": f"Eden log file was not found or was empty: {requested}"}
        report["observations"]["hints"] = [
            _hint(
                focus if focus != "all" else "game_load_failure",
                "low",
                ["No non-empty current or rotated Eden log was available."],
                "Gameplay failure could not be diagnosed because logs are unavailable.",
                ["Reproduce once with Eden logging enabled, then run this diagnostic again."],
            )
        ]
        return report

    text, metadata = _bounded_log_text(selected, tail_lines=tail_lines, max_bytes=max_bytes)
    lines = text.splitlines()
    entries = [parse_log_line(raw, index + 1) for index, raw in enumerate(lines)]
    counts = Counter(entry.level for entry in entries)
    groups: dict[str, list[ParsedLogLine]] = defaultdict(list)
    for entry in entries:
        normalized = _normalize_message(entry.message)
        if normalized:
            groups[normalized].append(entry)
    repetitions = [
        {
            "count": len(group),
            "firstLine": group[0].line,
            "lastLine": group[-1].line,
            "sample": normalized,
        }
        for normalized, group in groups.items()
        if len(group) >= 3
    ]
    repetitions.sort(key=lambda item: (-int(item["count"]), int(item["firstLine"])))
    repetitions = repetitions[:20]

    event_indexes = [
        index
        for index, entry in enumerate(entries)
        if entry.level in {"warning", "error", "critical"} or _NEGATIVE.search(entry.message)
    ][-max_events:]
    events = []
    for index in event_indexes:
        start = max(0, index - context_lines)
        end = min(len(entries), index + context_lines + 1)
        context = [item.raw for item in entries[start:end] if item.line != entries[index].line]
        events.append(entries[index].as_entry(context=context))

    report["logs"] = {
        "available": True,
        "requestedPath": str(requested),
        "selectedPath": str(selected.resolve(strict=False)),
        "usedRotated": used_rotated,
        **metadata,
        "text": text,
        "entries": [entry.as_entry() for entry in entries],
    }
    report["observations"] = {
        "logSummary": {
            "returnedEntries": len(entries),
            "errorCount": counts["error"] + counts["critical"],
            "warningCount": counts["warning"],
            "levels": {level: counts[level] for level in _LEVELS if counts[level]},
            "repeatedMessages": repetitions,
            "truncated": metadata["truncated"],
        },
        "events": events,
        "hints": _build_hints(entries, repetitions, focus=focus, status=process_status),
    }
    return report
