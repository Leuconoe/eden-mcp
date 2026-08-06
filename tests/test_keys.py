import pytest

from eden_mcp.desktop import _is_update_dialog_title
from eden_mcp.errors import ConfigurationError
from eden_mcp.keys import normalize_key, windows_virtual_key


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a", "A"),
        ("page_down", "PAGEDOWN"),
        ("Escape", "ESC"),
        ("control", "CTRL"),
        ("F24", "F24"),
    ],
)
def test_normalize_key(value: str, expected: str) -> None:
    assert normalize_key(value) == expected


def test_windows_virtual_key() -> None:
    assert windows_virtual_key("A") == 0x41
    assert windows_virtual_key("F1") == 0x70
    assert windows_virtual_key("Enter") == 0x0D


@pytest.mark.parametrize("title", ["Update Available", "업데이트 가능", "更新可用"])
def test_update_dialog_titles(title: str) -> None:
    assert _is_update_dialog_title(title)


def test_non_update_dialog_title_is_preserved() -> None:
    assert not _is_update_dialog_title("Missing encryption keys")


def test_rejects_unknown_key() -> None:
    with pytest.raises(ConfigurationError, match="Unsupported key"):
        normalize_key("Switch-A")
