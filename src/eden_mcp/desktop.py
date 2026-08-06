from __future__ import annotations

import ctypes
import io
import os
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass

from PIL import ImageGrab

from .errors import EdenWindowError
from .keys import windows_virtual_key

IS_WINDOWS = os.name == "nt"


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass(frozen=True, slots=True)
class WindowInfo:
    top_hwnd: int
    target_hwnd: int
    title: str
    rect: Rect


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class WINRECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("union",)
        _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(WINRECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]

    INPUT_MOUSE = 0
    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    SW_RESTORE = 9
    WM_CLOSE = 0x0010


def _require_windows() -> None:
    if not IS_WINDOWS:
        raise EdenWindowError(
            "The desktop fallback currently supports Windows only. Use an Eden build with the "
            "eden-control endpoint on this platform."
        )


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _client_rect_on_screen(hwnd: int) -> Rect | None:
    raw = WINRECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(raw)):
        return None
    origin = POINT(raw.left, raw.top)
    opposite = POINT(raw.right, raw.bottom)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    if not user32.ClientToScreen(hwnd, ctypes.byref(opposite)):
        return None
    rect = Rect(origin.x, origin.y, opposite.x, opposite.y)
    if rect.width <= 0 or rect.height <= 0:
        return None
    return rect


def _top_windows_for_pid(pid: int) -> list[int]:
    top_windows: list[int] = []

    @WNDENUMPROC
    def visit_top(hwnd: int, _parameter: int) -> bool:
        if _window_pid(hwnd) == pid and user32.IsWindowVisible(hwnd):
            rect = _client_rect_on_screen(hwnd)
            if rect and rect.width >= 160 and rect.height >= 90:
                top_windows.append(int(hwnd))
        return True

    user32.EnumWindows(visit_top, 0)
    return top_windows


def _is_update_dialog_title(title: str) -> bool:
    normalized = title.casefold().strip()
    return any(marker in normalized for marker in ("update", "업데이트", "更新"))


def find_window_for_pid(pid: int) -> WindowInfo | None:
    _require_windows()
    top_windows = _top_windows_for_pid(pid)
    if not top_windows:
        return None

    top_hwnd = max(
        top_windows,
        key=lambda handle: (
            (_client_rect_on_screen(handle) or Rect(0, 0, 0, 0)).width
            * (_client_rect_on_screen(handle) or Rect(0, 0, 0, 0)).height
        ),
    )
    top_rect = _client_rect_on_screen(top_hwnd)
    if top_rect is None:
        return None

    children: list[tuple[int, Rect]] = []

    @WNDENUMPROC
    def visit_child(hwnd: int, _parameter: int) -> bool:
        if _window_pid(hwnd) == pid and user32.IsWindowVisible(hwnd):
            rect = _client_rect_on_screen(hwnd)
            if rect and rect.width >= 160 and rect.height >= 90:
                children.append((int(hwnd), rect))
        return True

    user32.EnumChildWindows(top_hwnd, visit_child, 0)
    target_hwnd = top_hwnd
    target_rect = top_rect
    if children:
        child_hwnd, child_rect = max(children, key=lambda item: item[1].width * item[1].height)
        if child_rect.width * child_rect.height >= top_rect.width * top_rect.height * 0.45:
            target_hwnd, target_rect = child_hwnd, child_rect

    return WindowInfo(
        top_hwnd=top_hwnd,
        target_hwnd=target_hwnd,
        title=_window_title(top_hwnd),
        rect=target_rect,
    )


class WindowsDesktopAdapter:
    def __init__(self, pid: int) -> None:
        _require_windows()
        self.pid = pid
        self._pressed_keys: list[int] = []
        self._touch_down = False
        self._lock = threading.RLock()

    def wait_for_window(self, timeout_s: float) -> WindowInfo:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            info = find_window_for_pid(self.pid)
            if info is not None:
                return info
            time.sleep(0.1)
        raise EdenWindowError(
            f"Timed out after {timeout_s:.1f}s waiting for Eden window (pid={self.pid})"
        )

    def window_info(self) -> WindowInfo:
        info = find_window_for_pid(self.pid)
        if info is None:
            raise EdenWindowError(f"Eden window is not available (pid={self.pid})")
        return info

    def dismiss_update_dialogs(self) -> list[str]:
        """Close only Eden's updater dialogs, leaving other diagnostics visible."""
        dismissed: list[str] = []
        for hwnd in _top_windows_for_pid(self.pid):
            title = _window_title(hwnd)
            if _is_update_dialog_title(title) and user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                dismissed.append(title)
        return dismissed

    def close_window(self) -> bool:
        info = find_window_for_pid(self.pid)
        if info is None or not user32.PostMessageW(info.top_hwnd, WM_CLOSE, 0, 0):
            return False

        # Qt's QMessageBox can be a non-native child of the main HWND. Confirm the default
        # affirmative button after requesting close; no separate top-level HWND exists then.
        time.sleep(0.25)
        user32.ShowWindow(info.top_hwnd, SW_RESTORE)
        user32.SetForegroundWindow(info.top_hwnd)
        self._send_key(0x25, key_up=False)
        self._send_key(0x25, key_up=True)
        self._send_key(0x0D, key_up=False)
        self._send_key(0x0D, key_up=True)

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            for hwnd in _top_windows_for_pid(self.pid):
                if hwnd == info.top_hwnd or _window_title(hwnd).strip() != "Eden":
                    continue
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
                self._send_key(0x0D, key_up=False)
                self._send_key(0x0D, key_up=True)
                return True
            time.sleep(0.05)
        return True

    def focus(self) -> WindowInfo:
        self.dismiss_update_dialogs()
        info = self.window_info()
        user32.ShowWindow(info.top_hwnd, SW_RESTORE)
        user32.SetForegroundWindow(info.top_hwnd)
        return info

    def screen_size(self) -> tuple[int, int]:
        rect = self.window_info().rect
        return rect.width, rect.height

    def press_key(
        self,
        key: str,
        *,
        action: str,
        hold_ms: int,
        modifiers: list[str] | None = None,
    ) -> None:
        if action not in {"tap", "down", "up"}:
            raise ValueError("action must be tap, down, or up")
        if hold_ms < 0 or hold_ms > 10_000:
            raise ValueError("hold_ms must be between 0 and 10000")
        modifier_codes = [windows_virtual_key(item) for item in (modifiers or [])]
        key_code = windows_virtual_key(key)

        with self._lock:
            self.focus()
            if action in {"tap", "down"}:
                for code in [*modifier_codes, key_code]:
                    self._send_key(code, key_up=False)
                    if code not in self._pressed_keys:
                        self._pressed_keys.append(code)
            if action == "tap":
                time.sleep(hold_ms / 1000)
            if action in {"tap", "up"}:
                for code in [key_code, *reversed(modifier_codes)]:
                    self._send_key(code, key_up=True)
                    if code in self._pressed_keys:
                        self._pressed_keys.remove(code)

    def touch(
        self,
        x: float,
        y: float,
        *,
        action: str,
        source_width: int,
        source_height: int,
        end_x: float | None = None,
        end_y: float | None = None,
        duration_ms: int = 100,
    ) -> None:
        if action not in {"tap", "long_press", "swipe", "down", "move", "up"}:
            raise ValueError("unsupported touch action")
        if source_width <= 0 or source_height <= 0:
            raise ValueError("source dimensions must be greater than zero")
        if duration_ms < 0 or duration_ms > 30_000:
            raise ValueError("duration_ms must be between 0 and 30000")

        with self._lock:
            info = self.focus()
            start = self._map_point(info.rect, x, y, source_width, source_height)
            self._move_cursor(*start)

            if action == "move":
                return
            if action == "down":
                if not self._touch_down:
                    self._send_mouse(MOUSEEVENTF_LEFTDOWN)
                    self._touch_down = True
                return
            if action == "up":
                if self._touch_down:
                    self._send_mouse(MOUSEEVENTF_LEFTUP)
                    self._touch_down = False
                return

            self._send_mouse(MOUSEEVENTF_LEFTDOWN)
            self._touch_down = True
            try:
                if action == "swipe":
                    if end_x is None or end_y is None:
                        raise ValueError("end_x and end_y are required for swipe")
                    end = self._map_point(info.rect, end_x, end_y, source_width, source_height)
                    steps = max(2, min(60, duration_ms // 16 or 2))
                    delay = duration_ms / steps / 1000
                    for index in range(1, steps + 1):
                        ratio = index / steps
                        point_x = round(start[0] + (end[0] - start[0]) * ratio)
                        point_y = round(start[1] + (end[1] - start[1]) * ratio)
                        self._move_cursor(point_x, point_y)
                        time.sleep(delay)
                else:
                    time.sleep(duration_ms / 1000)
            finally:
                self._send_mouse(MOUSEEVENTF_LEFTUP)
                self._touch_down = False

    def screenshot_png(self) -> bytes:
        if self.dismiss_update_dialogs():
            time.sleep(0.5)
        info = self.window_info()
        rect = info.rect
        image = ImageGrab.grab(
            bbox=(rect.left, rect.top, rect.right, rect.bottom),
            include_layered_windows=True,
            all_screens=True,
        )
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()

    def release_all(self) -> None:
        with self._lock:
            for code in reversed(self._pressed_keys):
                self._send_key(code, key_up=True)
            self._pressed_keys.clear()
            if self._touch_down:
                self._send_mouse(MOUSEEVENTF_LEFTUP)
                self._touch_down = False

    @staticmethod
    def _map_point(
        rect: Rect, x: float, y: float, source_width: int, source_height: int
    ) -> tuple[int, int]:
        if not 0 <= x <= source_width or not 0 <= y <= source_height:
            raise ValueError(
                f"touch coordinates ({x}, {y}) are outside {source_width}x{source_height}"
            )
        mapped_x = rect.left + round((x / source_width) * max(0, rect.width - 1))
        mapped_y = rect.top + round((y / source_height) * max(0, rect.height - 1))
        return mapped_x, mapped_y

    @staticmethod
    def _send_key(virtual_key: int, *, key_up: bool) -> None:
        flags = KEYEVENTF_KEYUP if key_up else 0
        event = INPUT(
            type=INPUT_KEYBOARD,
            union=INPUT_UNION(
                ki=KEYBDINPUT(
                    wVk=virtual_key,
                    wScan=0,
                    dwFlags=flags,
                    time=0,
                    dwExtraInfo=0,
                )
            ),
        )
        sent = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
        if sent != 1:
            raise EdenWindowError(f"Windows SendInput failed for virtual key {virtual_key:#x}")

    @staticmethod
    def _send_mouse(flags: int) -> None:
        event = INPUT(
            type=INPUT_MOUSE,
            union=INPUT_UNION(
                mi=MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=0,
                    dwFlags=flags,
                    time=0,
                    dwExtraInfo=0,
                )
            ),
        )
        sent = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT))
        if sent != 1:
            raise EdenWindowError("Windows SendInput failed for mouse event")

    @staticmethod
    def _move_cursor(x: int, y: int) -> None:
        if not user32.SetCursorPos(x, y):
            raise EdenWindowError(f"Windows SetCursorPos failed for ({x}, {y})")
        WindowsDesktopAdapter._send_mouse(MOUSEEVENTF_MOVE)
