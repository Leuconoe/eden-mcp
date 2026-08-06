from __future__ import annotations

from .errors import ConfigurationError

ALIASES = {
    "RETURN": "ENTER",
    "ESCAPE": "ESC",
    "CONTROL": "CTRL",
    "WINDOWS": "META",
    "WIN": "META",
    "CMD": "META",
    "OPTION": "ALT",
    "PGUP": "PAGEUP",
    "PGDN": "PAGEDOWN",
    "DEL": "DELETE",
    "INS": "INSERT",
    "BKSP": "BACKSPACE",
}


SPECIAL_VIRTUAL_KEYS = {
    "BACKSPACE": 0x08,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "SHIFT": 0x10,
    "CTRL": 0x11,
    "ALT": 0x12,
    "PAUSE": 0x13,
    "CAPSLOCK": 0x14,
    "ESC": 0x1B,
    "SPACE": 0x20,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "END": 0x23,
    "HOME": 0x24,
    "LEFT": 0x25,
    "UP": 0x26,
    "RIGHT": 0x27,
    "DOWN": 0x28,
    "PRINTSCREEN": 0x2C,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "META": 0x5B,
    "NUMLOCK": 0x90,
    "SCROLLLOCK": 0x91,
}


def normalize_key(key: str) -> str:
    normalized = key.strip().upper().replace("-", "").replace("_", "").replace(" ", "")
    normalized = ALIASES.get(normalized, normalized)
    if len(normalized) == 1 and normalized.isascii() and normalized.isalnum():
        return normalized
    if normalized in SPECIAL_VIRTUAL_KEYS:
        return normalized
    if normalized.startswith("F") and normalized[1:].isdigit():
        number = int(normalized[1:])
        if 1 <= number <= 24:
            return normalized
    raise ConfigurationError(
        f"Unsupported key {key!r}. Use A-Z, 0-9, F1-F24, arrows, Enter, Escape, "
        "Space, Tab, Backspace, Delete, Insert, Home, End, PageUp/PageDown, or modifiers."
    )


def windows_virtual_key(key: str) -> int:
    normalized = normalize_key(key)
    if len(normalized) == 1:
        return ord(normalized)
    if normalized.startswith("F"):
        return 0x70 + int(normalized[1:]) - 1
    return SPECIAL_VIRTUAL_KEYS[normalized]
