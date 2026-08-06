from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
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
_ARTIFACT_NAME = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{8}$")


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


def list_evidence_artifacts(root: Path) -> list[dict[str, Any]]:
    resolved = root.expanduser().resolve(strict=False)
    if not resolved.is_dir():
        return []
    artifacts: list[dict[str, Any]] = []
    for entry in resolved.iterdir():
        stem = entry.stem if entry.is_file() and entry.suffix.casefold() == ".zip" else entry.name
        if not _ARTIFACT_NAME.fullmatch(stem):
            continue
        if not (entry.is_dir() or (entry.is_file() and entry.suffix.casefold() == ".zip")):
            continue
        info = entry.stat()
        artifacts.append(
            {
                "name": entry.name,
                "path": str(entry),
                "kind": "directory" if entry.is_dir() else "archive",
                "bytes": _directory_bytes(entry) if entry.is_dir() else info.st_size,
                "modified_at": datetime.fromtimestamp(info.st_mtime, UTC).isoformat(),
                "_mtime": info.st_mtime,
            }
        )
    artifacts.sort(key=lambda item: float(item["_mtime"]), reverse=True)
    for item in artifacts:
        item.pop("_mtime", None)
    return artifacts


def cleanup_evidence_artifacts(
    root: Path,
    *,
    older_than_days: int = 30,
    keep_latest: int = 5,
    dry_run: bool = True,
) -> dict[str, Any]:
    if older_than_days < 0 or older_than_days > 3_650:
        raise ValueError("older_than_days must be between 0 and 3650")
    if keep_latest < 0 or keep_latest > 1_000:
        raise ValueError("keep_latest must be between 0 and 1000")
    resolved = root.expanduser().resolve(strict=False)
    artifacts = list_evidence_artifacts(resolved)
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in artifacts:
        stem = Path(str(item["name"])).stem
        groups.setdefault(stem, []).append(item)
    ordered = sorted(groups, reverse=True)
    cutoff = datetime.now(UTC).timestamp() - older_than_days * 86_400
    selected: list[dict[str, Any]] = []
    for stem in ordered[keep_latest:]:
        entries = groups[stem]
        if all(Path(str(item["path"])).stat().st_mtime <= cutoff for item in entries):
            selected.extend(entries)
    removed: list[str] = []
    if not dry_run:
        root_exact = resolved.resolve(strict=True)
        for item in selected:
            target = Path(str(item["path"])).resolve(strict=True)
            if target.parent != root_exact:
                raise ValueError(f"Artifact escaped the diagnostics root: {target}")
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            removed.append(str(target))
    return {
        "root": str(resolved),
        "dry_run": dry_run,
        "older_than_days": older_than_days,
        "keep_latest": keep_latest,
        "selected": [item["path"] for item in selected],
        "removed": removed,
        "reclaimable_bytes": sum(int(item["bytes"]) for item in selected),
    }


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


def _directory_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())
