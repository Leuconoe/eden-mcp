import json
import zipfile
from pathlib import Path

from eden_mcp.bundle import sanitize_evidence, write_evidence_bundle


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
