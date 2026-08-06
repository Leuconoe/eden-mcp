from eden_mcp.config import EdenConfig
from eden_mcp.controller import EdenController


class _Process:
    pid = 42
    returncode = None

    @staticmethod
    def poll():
        return None


class _Control:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def request(self, method: str, params=None, **_kwargs):
        self.calls.append((method, params or {}))
        return {}


def _controller() -> tuple[EdenController, _Control]:
    controller = EdenController(EdenConfig())
    control = _Control()
    controller._process = _Process()  # type: ignore[assignment]
    controller._control = control  # type: ignore[assignment]
    return controller, control


def test_button_chord_presses_then_releases_in_reverse_order() -> None:
    controller, control = _controller()

    result = controller.press_button_chord(["A", "B"], hold_ms=0)

    assert result["buttons"] == ["A", "B"]
    assert [(params["button"], params["action"]) for _, params in control.calls] == [
        ("A", "down"),
        ("B", "down"),
        ("B", "up"),
        ("A", "up"),
    ]


def test_script_releases_explicit_down_at_end() -> None:
    controller, control = _controller()

    result = controller.run_input_script(
        [
            {"op": "button", "button": "A", "action": "down", "hold_ms": 0},
            {"op": "wait", "duration_ms": 0},
        ]
    )

    assert result["completed"] is True
    assert [(params["button"], params["action"]) for _, params in control.calls] == [
        ("A", "down"),
        ("A", "up"),
    ]


def test_script_validation_happens_before_any_input() -> None:
    controller, control = _controller()

    try:
        controller.run_input_script(
            [
                {"op": "button", "button": "A"},
                {"op": "analog", "left_x": 1.0},
            ]
        )
    except ValueError as exc:
        assert "Unsupported" in str(exc)
    else:
        raise AssertionError("invalid script was accepted")

    assert control.calls == []


def test_script_returns_partial_evidence_and_releases_after_failure() -> None:
    controller, control = _controller()

    original_request = control.request

    def fail_on_b(method: str, params=None, **kwargs):
        if method == "button" and params and params.get("button") == "B":
            raise OSError("input transport failed")
        return original_request(method, params, **kwargs)

    control.request = fail_on_b  # type: ignore[method-assign]

    result = controller.run_input_script(
        [
            {"op": "button", "button": "A", "action": "down", "hold_ms": 0},
            {"op": "button", "button": "B"},
        ]
    )

    assert result["completed"] is False
    assert result["error"]["step"] == 1
    assert control.calls[-1][1]["action"] == "up"
