import io
from pathlib import Path

import pytest
from PIL import Image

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

    def wait(self, timeout: float | None = None) -> int:
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        self.returncode = 0

    def kill(self) -> None:
        self.returncode = -9


class _ExitedProcess(_RunningProcess):
    pid = 456
    returncode = 9

    @staticmethod
    def poll() -> int:
        return 9


class _ReadyControl:
    def request(self, method: str, **_kwargs):
        assert method == "status"
        return {"running": True, "ready": True}


class _DelayedControl:
    def __init__(self) -> None:
        self.available = False
        self.ready = False
        self.load_requests = 0

    def ping(self) -> bool:
        return self.available

    def request(self, method: str, _params=None, **_kwargs):
        if method == "load_game":
            self.load_requests += 1
            return {}
        if method == "status":
            return {"running": True, "ready": self.ready}
        if method == "screen_size":
            return {"width": 1280, "height": 720}
        if method == "shutdown":
            return {}
        raise AssertionError(method)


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
    assert config.session_retention_keep_latest == 3
    assert config.session_retention_days == 7
    assert config.auto_prune_sessions is True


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
        "session_retention_keep_latest = 5\n"
        "session_retention_days = 14\n"
        "auto_prune_sessions = false\n"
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
    assert config.session_retention_keep_latest == 5
    assert config.session_retention_days == 14
    assert config.auto_prune_sessions is False


def test_effective_profile_root_uses_external_default_profile_when_portable_user_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "bundle" / "eden.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"eden")
    roaming = tmp_path / "roaming" / "eden"
    roaming.mkdir(parents=True)
    monkeypatch.setenv("EDEN_USER_DIR", str(roaming))

    config = EdenConfig(
        executable=executable,
        profile_template=tmp_path / "bundle" / "missing-user",
    )

    assert config.effective_profile_root(executable) == roaming.resolve()
    assert EdenController(config)._configured_load_root() == roaming.resolve() / "load"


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


def test_launch_timeout_is_retryable_without_starting_a_second_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "eden.exe"
    game = tmp_path / "game.nsp"
    executable.write_bytes(b"exe")
    game.write_bytes(b"game")
    process = _RunningProcess()
    control = _DelayedControl()
    controller = EdenController(EdenConfig(executable=executable, require_control=True))
    monkeypatch.setattr("eden_mcp.controller.subprocess.Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr("eden_mcp.controller.ControlClient", lambda **_kwargs: control)
    monkeypatch.setattr("eden_mcp.controller.IS_WINDOWS", False)

    started = controller.start_game(game, timeout_s=0, keep_running_on_timeout=True)

    assert started["running"] is True
    assert started["launch"]["phase"] == "process_started"
    assert started["launch"]["timed_out"] is True
    assert started["launch"]["retryable"] is True
    launch_id = started["launch"]["launch_id"]

    control.available = True
    control.ready = True
    completed = controller.wait_for_state("game_ready", timeout_s=0, launch_id=launch_id)

    assert completed["launch"]["phase"] == "game_ready"
    assert completed["launch"]["target_reached"] is True
    assert completed["launch"]["timed_out"] is False


def test_update_load_request_is_not_duplicated_across_wait_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "eden.exe"
    game = tmp_path / "game.nsp"
    update = tmp_path / "update.nsp"
    for path in (executable, game, update):
        path.write_bytes(b"data")
    process = _RunningProcess()
    control = _DelayedControl()
    control.available = True
    controller = EdenController(EdenConfig(executable=executable, require_control=True))
    monkeypatch.setattr("eden_mcp.controller.subprocess.Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr("eden_mcp.controller.ControlClient", lambda **_kwargs: control)
    monkeypatch.setattr("eden_mcp.controller.IS_WINDOWS", False)

    started = controller.start_game(
        game,
        update_path=update,
        timeout_s=0,
        keep_running_on_timeout=True,
    )
    controller.wait_for_state("game_ready", timeout_s=0)

    assert started["launch"]["phase"] == "load_requested"
    assert control.load_requests == 1


def test_wait_for_state_rejects_stale_launch_id() -> None:
    controller = EdenController(EdenConfig())
    controller._process = _RunningProcess()  # type: ignore[assignment]
    from eden_mcp.launch import LaunchState

    controller._launch = LaunchState("current", "game_ready")
    controller._launch.transition("process_started")

    with pytest.raises(ValueError, match="does not match"):
        controller.wait_for_state("game_ready", timeout_s=0, launch_id="stale")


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


def test_capture_sequence_preserves_frames_when_control_endpoint_disappears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = EdenController(EdenConfig())
    controller._process = _RunningProcess()  # type: ignore[assignment]
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buffer, format="PNG")
    frame = buffer.getvalue()
    calls = 0

    def screenshot(*, save_to=None):
        nonlocal calls
        calls += 1
        if calls <= 2:
            return frame, save_to
        controller._process = _ExitedProcess()  # type: ignore[assignment]
        raise ConnectionResetError("endpoint vanished")

    monkeypatch.setattr(controller, "screenshot", screenshot)

    metadata, frames = controller.capture_sequence(count=4, interval_ms=0)

    assert len(frames) == 2
    assert metadata["complete"] is False
    assert metadata["count"] == 2
    assert metadata["requested_count"] == 4
    assert metadata["analysis"]["classification"] == "frozen"
    assert metadata["terminal_failure"]["terminal"] is True
    assert metadata["terminal_failure"]["return_code"] == 9
    assert metadata["terminal_failure"]["shutdown_attribution"] == "unresolved"


def test_runtime_metrics_attributes_terminal_control_loss(tmp_path: Path) -> None:
    log = tmp_path / "eden_log.txt"
    log.write_text("[Warning] ForceStop", encoding="utf-8")
    controller = EdenController(EdenConfig(log_path=log))
    controller._process = _ExitedProcess()  # type: ignore[assignment]

    class _LostControl:
        @staticmethod
        def request(_method: str, **_kwargs):
            raise ConnectionRefusedError("endpoint vanished")

    controller._control = _LostControl()  # type: ignore[assignment]
    controller._process = _RunningProcess()  # type: ignore[assignment]

    def fail_and_exit(_method: str, **_kwargs):
        controller._process = _ExitedProcess()  # type: ignore[assignment]
        raise ConnectionRefusedError("endpoint vanished")

    controller._control.request = fail_and_exit  # type: ignore[method-assign]
    result = controller.runtime_metrics(sample_ms=0)

    assert result["running"] is False
    assert result["terminal_failure"]["terminal"] is True
    assert result["terminal_failure"]["return_code"] == 9
    assert result["terminal_failure"]["retry_recommended"] is False
