import json
import zipfile
from pathlib import Path

from eden_mcp.bundle import (
    cleanup_evidence_artifacts,
    list_evidence_artifacts,
    sanitize_evidence,
    write_evidence_bundle,
)


def test_evidence_sanitizer_redacts_paths_and_secret_assignments() -> None:
    result = sanitize_evidence(
        {
            "base_path": "E:/Private Games/title.nsp",
            "message": "loaded E:/Private Games/title.nsp token=very-secret",
        }
    )

    assert result["base_path"] == "<path>/title.nsp"
    assert "E:/Private" not in result["message"]
    assert "very-secret" not in result["message"]


def test_bundle_contains_only_allowlisted_generated_files(tmp_path: Path) -> None:
    report = {
        "status": {"base_path": "E:/Games/title.nsp"},
        "logs": {"entries": [{"message": "failed token=hidden"}]},
    }

    result = write_evidence_bundle(tmp_path, report, screenshot=b"png")

    archive = Path(result["archive_path"])
    with zipfile.ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {
            "report.json",
            "logs.ndjson",
            "screenshot.png",
            "manifest.json",
        }
        manifest = json.loads(bundle.read("manifest.json"))
        serialized = bundle.read("report.json").decode("utf-8")
    assert "console keys and secrets" in manifest["excluded"]
    assert "E:/Games" not in serialized
    assert "hidden" not in serialized
    assert len(result["archive_sha256"]) == 64


def test_artifact_cleanup_is_dry_run_by_default_and_ignores_other_files(tmp_path: Path) -> None:
    old_dir = tmp_path / "20200101T000000-deadbeef"
    old_dir.mkdir()
    (old_dir / "report.json").write_text("{}", encoding="utf-8")
    unrelated = tmp_path / "user-data"
    unrelated.mkdir()
    (unrelated / "save.bin").write_bytes(b"save")

    preview = cleanup_evidence_artifacts(
        tmp_path,
        older_than_days=0,
        keep_latest=0,
    )

    assert preview["dry_run"] is True
    assert old_dir.exists()
    assert unrelated.exists()
    assert [item["name"] for item in list_evidence_artifacts(tmp_path)] == [old_dir.name]

    removed = cleanup_evidence_artifacts(
        tmp_path,
        older_than_days=0,
        keep_latest=0,
        dry_run=False,
    )
    assert removed["removed"] == [str(old_dir.resolve())]
    assert not old_dir.exists()
    assert unrelated.exists()
