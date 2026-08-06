from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

BASE_EXTENSIONS = frozenset({".nsp", ".xci", ".nca", ".nro"})
UPDATE_EXTENSIONS = frozenset({".nsp", ".nca"})
TITLE_ID_PATTERN = re.compile(r"(?<![0-9a-f])([0-9a-f]{16})(?![0-9a-f])", re.I)
VERSION_PATTERN = re.compile(r"\[v(\d+)\]", re.I)
PATCH_COMPONENTS = frozenset({"romfs", "exefs", "cheats"})
SAMPLE_BYTES = 64 * 1024
MAX_PATCH_ENTRIES = 2_000


def normalize_application_id(title_id: str) -> str:
    value = int(title_id, 16)
    if value & 0xFFF == 0x800:
        value -= 0x800
    return f"{value:016X}"


def title_id_candidates(value: str) -> list[str]:
    return sorted({match.group(1).upper() for match in TITLE_ID_PATTERN.finditer(value)})


def inspect_launch(
    base: Path,
    update: Path | None = None,
    *,
    application_id: str | None = None,
    patch_path: Path | None = None,
    expect_patch: bool = False,
    load_root: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, str]] = []
    normalized_id = _validate_application_id(application_id)
    base_info = inspect_content_path(base, "base", checks)
    update_info = inspect_content_path(update, "update", checks) if update else None

    if update is not None and base.resolve() == update.resolve():
        _check(checks, "content_pair", "error", "Base and update resolve to the same file")

    base_apps = set(base_info["application_id_candidates"])
    update_apps = set(update_info["application_id_candidates"]) if update_info else set()
    if normalized_id:
        _check(checks, "application_id", "ok", normalized_id)
        if base_apps and normalized_id not in base_apps:
            _check(
                checks,
                "base_application_id",
                "error",
                f"Explicit application ID {normalized_id} conflicts with base IDs "
                f"{', '.join(sorted(base_apps))}",
            )
        if update_apps and normalized_id not in update_apps:
            _check(
                checks,
                "update_application_id",
                "error",
                f"Explicit application ID {normalized_id} conflicts with update IDs "
                f"{', '.join(sorted(update_apps))}",
            )

    if update_info:
        if base_apps and update_apps and not base_apps.intersection(update_apps):
            _check(
                checks,
                "title_id_match",
                "error",
                f"Base applications {', '.join(sorted(base_apps))} do not match update "
                f"applications {', '.join(sorted(update_apps))}",
            )
        elif not update_apps and not normalized_id:
            _check(
                checks,
                "title_id_match",
                "warning",
                "Update application ID could not be inferred; provide application_id",
            )
        else:
            _check(
                checks,
                "title_id_match",
                "ok",
                "No normalized filename-level application mismatch detected",
            )

    selected_id = normalized_id or _single_candidate(base_apps) or _single_candidate(update_apps)
    selected_patch = patch_path
    if selected_patch is None and load_root is not None and selected_id:
        selected_patch = load_root / selected_id
    patch_info = None
    if selected_patch is not None and (patch_path is not None or expect_patch):
        patch_info = inspect_patch_path(selected_patch, selected_id, checks, expect_patch)
    elif expect_patch:
        _check(
            checks,
            "patch_path",
            "error",
            "A patch was expected but no application ID or patch path was available",
        )

    states = {item["status"] for item in checks}
    return {
        "overall": "error" if "error" in states else "warning" if "warning" in states else "ok",
        "application_id": selected_id,
        "base": base_info,
        "update": update_info,
        "patch": patch_info,
        "checks": checks,
    }


def inspect_content_path(path: Path, kind: str, checks: list[dict[str, str]]) -> dict[str, Any]:
    resolved = path.expanduser().resolve(strict=True)
    info = resolved.stat()
    extension = resolved.suffix.casefold()
    supported = BASE_EXTENSIONS if kind == "base" else UPDATE_EXTENSIONS
    if not resolved.is_file():
        _check(checks, f"{kind}_path", "error", f"{resolved} is not a regular file")
    elif info.st_size == 0:
        _check(checks, f"{kind}_size", "error", f"{resolved} is empty")
    else:
        _check(checks, f"{kind}_path", "ok", str(resolved))
    if extension not in supported:
        _check(
            checks,
            f"{kind}_extension",
            "error",
            f"Unsupported {kind} extension {extension or '<none>'}; expected "
            f"{', '.join(sorted(supported))}",
        )

    ids = title_id_candidates(resolved.name)
    applications = sorted({normalize_application_id(item) for item in ids})
    versions = sorted({int(item) for item in VERSION_PATTERN.findall(resolved.name)})
    if not ids:
        _check(
            checks,
            f"{kind}_metadata",
            "warning",
            "No 16-digit title ID was found in the filename",
        )
    if kind == "base" and ids and all(int(item, 16) & 0xFFF == 0x800 for item in ids):
        _check(
            checks,
            "base_role",
            "warning",
            "Every filename title ID has the update (+0x800) suffix",
        )
    if kind == "update" and ids and all(int(item, 16) & 0xFFF != 0x800 for item in ids):
        _check(
            checks,
            "update_role",
            "warning",
            "No filename title ID has the usual update (+0x800) suffix",
        )
    return {
        "kind": kind,
        "path": str(resolved),
        "extension": extension,
        "bytes": info.st_size,
        "sample_fingerprint": _sample_fingerprint(resolved, info.st_size)
        if resolved.is_file() and info.st_size > 0
        else None,
        "title_id_candidates": ids,
        "application_id_candidates": applications,
        "version_candidates": versions,
    }


def inspect_patch_path(
    path: Path,
    application_id: str | None,
    checks: list[dict[str, str]],
    expect_patch: bool,
) -> dict[str, Any]:
    resolved = path.expanduser().resolve(strict=False)
    if not resolved.is_dir():
        _check(
            checks,
            "patch_path",
            "error" if expect_patch else "warning",
            f"Patch directory was not found: {resolved}",
        )
        return {"path": str(resolved), "exists": False, "files": 0, "bytes": 0}

    files = 0
    total_bytes = 0
    components: set[str] = set()
    truncated = False
    for entry in resolved.rglob("*"):
        relative = entry.relative_to(resolved)
        components.update(part.casefold() for part in relative.parts)
        if not entry.is_file():
            continue
        files += 1
        if files > MAX_PATCH_ENTRIES:
            truncated = True
            break
        total_bytes += entry.stat().st_size

    recognized = sorted(components.intersection(PATCH_COMPONENTS))
    if files == 0:
        _check(checks, "patch_contents", "error", f"Patch directory is empty: {resolved}")
    elif not recognized:
        _check(
            checks,
            "patch_layout",
            "warning",
            "No romfs, exefs, or cheats directory was found under the patch path",
        )
    else:
        _check(checks, "patch_layout", "ok", f"Detected: {', '.join(recognized)}")

    path_ids = title_id_candidates(resolved.name)
    if application_id and path_ids:
        path_apps = {normalize_application_id(item) for item in path_ids}
        if application_id not in path_apps:
            _check(
                checks,
                "patch_application_id",
                "error",
                f"Patch path IDs {', '.join(sorted(path_apps))} do not match {application_id}",
            )
    return {
        "path": str(resolved),
        "exists": True,
        "files": min(files, MAX_PATCH_ENTRIES),
        "bytes": total_bytes,
        "recognized_components": recognized,
        "truncated": truncated,
    }


def _sample_fingerprint(path: Path, size: int) -> str:
    digest = hashlib.sha256()
    digest.update(b"eden-mcp-content-sample-v1\0")
    digest.update(str(size).encode("ascii"))
    with path.open("rb") as handle:
        digest.update(handle.read(SAMPLE_BYTES))
        if size > SAMPLE_BYTES:
            handle.seek(max(0, size - SAMPLE_BYTES))
            digest.update(handle.read(SAMPLE_BYTES))
    return f"sha256-sampled:{digest.hexdigest()}"


def _validate_application_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{16}", value):
        raise ValueError("application_id must be exactly 16 hexadecimal digits")
    return normalize_application_id(value.upper())


def _single_candidate(values: set[str]) -> str | None:
    return next(iter(values)) if len(values) == 1 else None


def _check(checks: list[dict[str, str]], name: str, status: str, detail: str) -> None:
    checks.append({"name": name, "status": status, "detail": detail})
