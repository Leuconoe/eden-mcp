from __future__ import annotations

from .errors import ConfigurationError

BUTTONS = {
    "A",
    "B",
    "X",
    "Y",
    "L",
    "R",
    "ZL",
    "ZR",
    "PLUS",
    "MINUS",
    "LEFT",
    "UP",
    "RIGHT",
    "DOWN",
    "LSTICK",
    "RSTICK",
    "SL",
    "SR",
    "HOME",
    "CAPTURE",
}

ALIASES = {
    "+": "PLUS",
    "-": "MINUS",
    "DPADLEFT": "LEFT",
    "DPADUP": "UP",
    "DPADRIGHT": "RIGHT",
    "DPADDOWN": "DOWN",
    "STICKL": "LSTICK",
    "STICKR": "RSTICK",
    "SCREENSHOT": "CAPTURE",
}


def normalize_button(button: str) -> str:
    if button.strip() in {"+", "-"}:
        return "PLUS" if button.strip() == "+" else "MINUS"
    normalized = button.strip().upper().replace("_", "").replace("-", "").replace(" ", "")
    normalized = ALIASES.get(normalized, normalized)
    if normalized in BUTTONS:
        return normalized
    raise ConfigurationError(
        f"Unsupported Switch button {button!r}. Use A/B/X/Y, L/R/ZL/ZR, Plus/Minus, "
        "D-pad directions, LStick/RStick, SL/SR, Home, or Capture."
    )
