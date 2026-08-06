from pathlib import Path

from eden_mcp.content import inspect_launch, normalize_application_id


def _content(path: Path, marker: bytes = b"content") -> Path:
    path.write_bytes(marker)
    return path


def test_update_title_id_normalizes_to_base_application(tmp_path: Path) -> None:
    base = _content(tmp_path / "Game [0100071022110000][v0].nsp")
    update = _content(tmp_path / "Game [0100071022110800][v131072].nsp")

    result = inspect_launch(base, update)

    assert normalize_application_id("0100071022110800") == "0100071022110000"
    assert result["overall"] == "ok"
    assert result["application_id"] == "0100071022110000"
    assert result["update"]["version_candidates"] == [131072]


def test_mismatched_base_and_update_are_rejected(tmp_path: Path) -> None:
    base = _content(tmp_path / "Base [0100000000000000].nsp")
    update = _content(tmp_path / "Update [0100000000010800].nsp")

    result = inspect_launch(base, update)

    assert result["overall"] == "error"
    assert any(item["name"] == "title_id_match" for item in result["checks"])


def test_sample_fingerprint_is_bounded_and_detects_tail_change(tmp_path: Path) -> None:
    first = _content(tmp_path / "first.nsp", b"a" * 70_000 + b"first")
    second = _content(tmp_path / "second.nsp", b"a" * 70_000 + b"other")

    left = inspect_launch(first)["base"]["sample_fingerprint"]
    right = inspect_launch(second)["base"]["sample_fingerprint"]

    assert left.startswith("sha256-sampled:")
    assert left != right


def test_patch_layout_and_title_are_reported(tmp_path: Path) -> None:
    base = _content(tmp_path / "Base [0100000000000000].nsp")
    patch = tmp_path / "0100000000000000" / "Korean" / "romfs"
    patch.mkdir(parents=True)
    _content(patch / "script.bin")

    result = inspect_launch(base, patch_path=patch.parents[1], expect_patch=True)

    assert result["overall"] == "ok"
    assert result["patch"]["recognized_components"] == ["romfs"]


def test_expected_missing_patch_is_an_error(tmp_path: Path) -> None:
    base = _content(tmp_path / "Base [0100000000000000].nsp")

    result = inspect_launch(
        base,
        expect_patch=True,
        load_root=tmp_path / "load",
    )

    assert result["overall"] == "error"
    assert result["patch"]["exists"] is False
