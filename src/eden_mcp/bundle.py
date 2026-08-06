from __future__ import annotations

import hashlib
import json
import re
import secrets
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BUNDLE_VERSION = "1.0"
EXCLUDED_DATA = [
    "console keys and secrets",
    "firmware, NAND, and system archives",
    "games, updates, DLC, and patches",
    "save data",
    "environment variables and MCP authentication tokens",
    "emulator and MCP configuration files",
]
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(token|password|authorization|secret|api[_-]?key)\b(\s*[=:]\s*)([^\s,;]+)"
)
_WINDOWS_PATH = re.compile(r"(?i)\b[A-Z]:[\\/][^\r\n\t\"']+")


def write_evidence_bundle(
    root: Path,
    report: dict[str, Any],
    *,
    screenshot: bytes | None = None,
    redact_paths: bool = True,
) -> dict[str, Any]:
    created_at = datetime.now(UTC)
    identifier = f"{created_at.strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(4)}"
    directory = root.expanduser().resolve(strict=False) / identifier
    directory.mkdir(parents=True, exist_ok=False)

    sanitized = sanitize_evidence(report, redact_paths=redact_paths)
    report_path = directory / "report.json"
    report_path.write_text(
        json.dumps(sanitized, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    generated = [report_path]

    entries = sanitized.get("logs", {}).get("entries", [])
    if isinstance(entries, list):
        logs_path = directory / "logs.ndjson"
        logs_path.write_text(
            "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries),
            encoding="utf-8",
        )
        generated.append(logs_path)

    if screenshot is not None:
        screenshot_path = directory / "screenshot.png"
        screenshot_path.write_bytes(screenshot)
        generated.append(screenshot_path)

    manifest = {
        "bundle_version": BUNDLE_VERSION,
        "created_at": created_at.isoformat(),
        "redacted_paths": redact_paths,
        "files": [_file_record(path) for path in generated],
        "excluded": EXCLUDED_DATA,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    generated.append(manifest_path)

    archive_path = directory.with_suffix(".zip")
    with zipfile.ZipFile(
        archive_path,
        mode="x",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as archive:
        for path in generated:
            archive.write(path, arcname=path.name)

    return {
        "bundle_version": BUNDLE_VERSION,
        "directory": str(directory),
        "archive_path": str(archive_path),
        "archive_bytes": archive_path.stat().st_size,
        "archive_sha256": _sha256(archive_path),
        "created_at": created_at.isoformat(),
        "files": [_file_record(path) for path in generated],
        "excluded": EXCLUDED_DATA,
    }


def sanitize_evidence(value: Any, *, redact_paths: bool = True) -> Any:
    known_paths: set[str] = set()

    def collect(item: Any, key: str = "") -> None:
        if isinstance(item, dict):
            for child_key, child in item.items():
                collect(child, str(child_key))
        elif isinstance(item, list):
            for child in item:
                collect(child, key)
        elif isinstance(item, str) and "path" in key.casefold() and Path(item).is_absolute():
            known_paths.add(item)

    collect(value)

    def scrub(item: Any, key: str = "") -> Any:
        if isinstance(item, dict):
            return {child_key: scrub(child, str(child_key)) for child_key, child in item.items()}
        if isinstance(item, list):
            return [scrub(child, key) for child in item]
        if not isinstance(item, str):
            return item
        result = _SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", item)
        if not redact_paths:
            return result
        for known in sorted(known_paths, key=len, reverse=True):
            result = result.replace(known, _redacted_path(known))
        if "path" in key.casefold() and Path(item).is_absolute():
            return _redacted_path(item)
        return _WINDOWS_PATH.sub(lambda match: _redacted_path(match.group(0)), result)

    return scrub(value)


def _redacted_path(value: str) -> str:
    normalized = value.rstrip("\\/")
    name = re.split(r"[\\/]", normalized)[-1]
    return f"<path>/{name}" if name else "<path>"


def _file_record(path: Path) -> dict[str, Any]:
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": _sha256(path)}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
