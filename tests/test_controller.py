from pathlib import Path

import pytest

from eden_mcp.config import EdenConfig
from eden_mcp.control import ControlClient
from eden_mcp.controller import EdenController
from eden_mcp.desktop import Rect, WindowsDesktopAdapter
from eden_mcp.errors import ConfigurationError, EdenNotRunningError


class _RunningProcess:
    pid = 123
    returncode = None

    @staticmethod
    def poll() -> None:
        return None


class _ReadyControl:
    def request(self, method: str, **_kwargs):
        assert method == "status"
        return {"running": True, "ready": True}


def test_config_requires_executable() -> None:
    with pytest.raises(ConfigurationError, match="EDEN_EXECUTABLE"):
        EdenConfig().resolve_executable()


def test_standalone_guard_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EDEN_REQUIRE_CONTROL", "yes")
    monkeypatch.setenv("EDEN_SESSION_MIN_FREE_MB", "768")
    config = EdenConfig.from_env()
    assert config.require_control is True
    assert config.session_min_free_mb == 768


def test_portable_layout_is_the_environment_free_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (
        "EDEN_CONFIG_FILE",
        "EDEN_PORTABLE_ROOT",
        "EDEN_EXECUTABLE",
        "EDEN_PROFILE_TEMPLATE",
        "EDEN_SESSION_ROOT",
        "EDEN_ALLOWED_GAME_DIRS",
        "EDEN_REQUIRE_CONTROL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)

    config = EdenConfig.from_env()

    assert config.portable_root == tmp_path.resolve()
    assert config.config_file is None
    assert config.executable == (tmp_path / "eden.exe").resolve()
    assert config.profile_template == (tmp_path / "user").resolve()
    assert config.session_root == (tmp_path / "sessions").resolve()
    assert config.require_control is True


def test_portable_toml_paths_and_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "custom.toml"
    config_file.write_text(
        "[portable]\n"
        'root = "bundle"\n'
        'executable = "bin/eden.exe"\n'
        'profile_template = "profile"\n'
        'session_root = "state/sessions"\n'
        'allowed_game_dirs = ["games"]\n'
        "require_control = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDEN_CONFIG_FILE", str(config_file))
    monkeypatch.setenv("EDEN_EXECUTABLE", "override/eden.exe")
    monkeypatch.delenv("EDEN_ALLOWED_GAME_DIRS", raising=False)

    config = EdenConfig.from_env()
    root = (tmp_path / "bundle").resolve()

    assert config.portable_root == root
    assert config.config_file == config_file.resolve()
    assert config.executable == root / "override" / "eden.exe"
    assert config.profile_template == root / "profile"
    assert config.session_root == root / "state" / "sessions"
    assert config.allowed_game_dirs == (root / "games",)
    assert config.require_control is False


def test_invalid_portable_toml_value_is_actionable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "eden-mcp.toml"
    config_file.write_text(
        '[portable]\nmax_sessions = "many"\n', encoding="utf-8"
    )
    monkeypatch.setenv("EDEN_CONFIG_FILE", str(config_file))
    with pytest.raises(ConfigurationError, match="EDEN_MAX_SESSIONS"):
        EdenConfig.from_env()


def test_unknown_portable_toml_setting_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_file = tmp_path / "eden-mcp.toml"
    config_file.write_text(
        "[portable]\nmax_sesions = 4\n", encoding="utf-8"
    )
    monkeypatch.setenv("EDEN_CONFIG_FILE", str(config_file))
    with pytest.raises(ConfigurationError, match="max_sesions"):
        EdenConfig.from_env()


def test_control_ping_requires_matching_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    client = ControlClient(port=1, token="test")
    monkeypatch.setattr(
        ControlClient,
        "request",
        lambda *_args, **_kwargs: {"service": "eden-control", "version": 2},
    )
    assert client.ping() is True

    monkeypatch.setattr(
        ControlClient,
        "request",
        lambda *_args, **_kwargs: {"service": "eden-control", "version": 1},
    )
    assert client.ping() is False


def test_existing_file_validation(tmp_path: Path) -> None:
    game = tmp_path / "game.nsp"
    game.write_bytes(b"game")
    assert EdenController._existing_file(game, "base game") == game.resolve()
    with pytest.raises(FileNotFoundError):
        EdenController._existing_file(tmp_path / "missing.nsp", "base game")


def test_game_path_allowlist(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    game = allowed / "game.nsp"
    game.write_bytes(b"game")
    outside = tmp_path / "outside.nsp"
    outside.write_bytes(b"game")
    controller = EdenController(EdenConfig(allowed_game_dirs=(allowed.resolve(),)))
    assert controller._game_file(game, "base game") == game.resolve()
    with pytest.raises(PermissionError, match="EDEN_ALLOWED_GAME_DIRS"):
        controller._game_file(outside, "base game")


def test_screenshot_output_validation(tmp_path: Path) -> None:
    path = EdenController._output_path(tmp_path / "shots" / "frame.png")
    assert path.parent.is_dir()
    with pytest.raises(ValueError, match=".png"):
        EdenController._output_path(tmp_path / "frame.jpg")


def test_touch_coordinate_mapping() -> None:
    rect = Rect(left=100, top=200, right=1380, bottom=920)
    assert WindowsDesktopAdapter._map_point(rect, 640, 360, 1280, 720) == (740, 560)
    with pytest.raises(ValueError, match="outside"):
        WindowsDesktopAdapter._map_point(rect, 1300, 360, 1280, 720)


def test_operations_require_running_process() -> None:
    controller = EdenController(EdenConfig())
    with pytest.raises(EdenNotRunningError):
        controller.screen_size()


def test_wait_for_game_ready() -> None:
    controller = EdenController(EdenConfig())
    controller._process = _RunningProcess()  # type: ignore[assignment]
    controller._control = _ReadyControl()  # type: ignore[assignment]
    assert controller._wait_for_game_ready(timeout_s=0.1) == {
        "running": True,
        "ready": True,
    }


def test_diagnostic_status_preserves_last_launch_context(tmp_path: Path) -> None:
    base = tmp_path / "base.nsp"
    update = tmp_path / "update.nsp"
    controller = EdenController(EdenConfig())
    controller._last_base_path = base
    controller._last_update_path = update
    controller._last_pid = 1234
    controller._last_return_code = 7
    controller._last_start_error = "EdenControlRequiredError: endpoint unavailable"

    status = controller.diagnostic_status()

    assert status["running"] is False
    assert status["pid"] == 1234
    assert status["return_code"] == 7
    assert status["base_path"] == str(base)
    assert status["update_path"] == str(update)
    assert "endpoint unavailable" in status["last_start_error"]


def test_controller_diagnostic_keeps_report_when_log_flush_fails(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Warning] NVDEC decoder failed", encoding="utf-8")
    controller = EdenController(EdenConfig(log_path=log))
    controller._process = _RunningProcess()  # type: ignore[assignment]

    class _FailingControl:
        @staticmethod
        def request(method: str, **_kwargs):
            if method == "flush_logs":
                raise OSError("flush unavailable")
            if method == "status":
                return {"running": True}
            if method == "screen_size":
                return {"width": 1280, "height": 720}
            raise AssertionError(method)

    controller._control = _FailingControl()  # type: ignore[assignment]
    report = controller.diagnose_game_issue(focus="video_loop")

    assert report["logs"]["available"] is True
    assert "flush unavailable" in report["errors"]["logFlush"]
    assert report["observations"]["hints"][0]["category"] == "video_loop"


def test_controller_diagnostic_keeps_logs_when_status_fails(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Error] NCA game load failed", encoding="utf-8")
    controller = EdenController(EdenConfig(log_path=log))
    controller._process = _RunningProcess()  # type: ignore[assignment]

    class _StatusFailingControl:
        @staticmethod
        def request(method: str, **_kwargs):
            if method == "flush_logs":
                return {}
            raise OSError("status unavailable")

    controller._control = _StatusFailingControl()  # type: ignore[assignment]
    report = controller.diagnose_game_issue(focus="game_load_failure")

    assert report["logs"]["available"] is True
    assert report["status"]["running"] is True
    assert "status unavailable" in report["errors"]["status"]
