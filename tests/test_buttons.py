import pytest

from eden_mcp.buttons import normalize_button
from eden_mcp.errors import ConfigurationError


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a", "A"),
        ("dpad_left", "LEFT"),
        ("stick-r", "RSTICK"),
        ("screenshot", "CAPTURE"),
        ("-", "MINUS"),
    ],
)
def test_normalize_button(value: str, expected: str) -> None:
    assert normalize_button(value) == expected


def test_reject_unknown_button() -> None:
    with pytest.raises(ConfigurationError, match="Unsupported Switch button"):
        normalize_button("Turbo")
