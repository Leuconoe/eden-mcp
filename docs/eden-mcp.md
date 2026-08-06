# Eden MCP

`eden-mcp` is a local Model Context Protocol server for automating the Eden Nintendo Switch
emulator. It supports a patched in-process backend and a reduced Windows desktop fallback.

## Required Eden build for full MCP support

To use Eden MCP properly, use the matching control-enabled custom Eden build:

- [Download the standalone Eden control build](https://github.com/Leuconoe/eden/releases/tag/eden-mcp-v0.4.0)
- [Download the complete Eden MCP portable bundle](https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0)
- [Inspect the corresponding Eden source](https://github.com/Leuconoe/eden/tree/eden-mcp-v0.4.0)

The portable MCP bundle already contains the correct `eden.exe`. Keep `require_control=true` to
detect accidental replacement with an official, unpatched, or incompatible build.

An upstream/unpatched Eden executable is supported only as a reduced Windows fallback. It can
launch a base game and approximate host-key, single-pointer touch, visible-window screenshots, and
log access. It cannot provide direct Switch-controller buttons, multi-touch, native screenshots
while occluded, reliable game readiness, or non-interactive separate-update installation. These are
endpoint capabilities, not features the Python MCP server can recreate externally.

## Tools

| Tool | Purpose |
|---|---|
| `eden_start_game` | Start Eden with a base file and optional separate update |
| `eden_stop` | Stop the process managed by this server |
| `eden_create_session` | Clone a portable profile and create an isolated idle session |
| `eden_list_sessions` | List default/managed sessions, state, PID, and profile |
| `eden_check_environment` | Diagnose a standalone install and optionally probe eden-control |
| `eden_stop_session` | Stop/forget a managed session and optionally remove its profile |
| `eden_status` | Report backend, process, game, screen, readiness, and capabilities |
| `eden_get_screen_size` | Return the touch/screenshot coordinate space |
| `eden_press_key` | Send host keyboard down/up/tap input |
| `eden_press_button` | Send a direct Nintendo Switch button to player 0-9 |
| `eden_touch_screen` | Tap, long-press, swipe, or issue down/move/up for finger 0-15 |
| `eden_take_screenshot` | Return a native PNG and optionally save it |
| `eden_get_logs` | Flush, tail, bound, and filter `eden_log.txt` |

Every normal control tool accepts an optional `session_id`. Omit it for the backward-compatible
`default` controller, or pass an ID returned by `eden_create_session`. Managed sessions use separate
Eden processes, NAND, saves, load directories, screenshots, and logs.

The desktop fallback supports base launch, host keys, one touch pointer, cropped screenshots, and
logs. Direct Switch buttons, multi-touch, native screenshots, readiness, and separate updates require
the custom build's patched endpoint.

## Portable layout

Version 0.4.0 uses a portable layout by default. A release can be unpacked as follows and started
without setting path environment variables:

```text
eden-mcp-portable/
|-- eden-mcp.toml
|-- eden.exe
|-- user/
|   |-- config/qt-config.ini
|   |-- keys/
|   `-- nand/
`-- sessions/                 # created automatically
```

The supplied [`eden-mcp.toml`](../eden-mcp.toml) defines this layout. Relative paths in the file and
relative path environment overrides are resolved from `portable.root`. When no TOML exists, the
same names are used as built-in defaults, rooted at `EDEN_PORTABLE_ROOT`, the frozen executable's
directory, or the current working directory in that order.

Configuration precedence is a per-setting environment variable, then `[portable]` in TOML, then
the built-in portable default. `EDEN_CONFIG_FILE` selects another TOML file; its absence is an error
when explicitly set. `EDEN_PORTABLE_ROOT` selects the discovery root for the default TOML.

The portable default requires the matching control endpoint. Set `require_control=false` in TOML or
`EDEN_REQUIRE_CONTROL=false` only when intentionally using an official/unpatched Eden binary with
the reduced Windows fallback.

## Install and run

Python 3.11 or later and an Eden desktop build are required for the source distribution.

```powershell
uv sync --extra dev
uv run eden-mcp
```

Example Codex configuration:

```toml
[mcp_servers.eden]
command = "uv"
args = ["--directory", "D:\\workspace\\____personal____\\eden-mcp", "run", "eden-mcp"]
```

No environment block is needed for the standard portable layout. To keep machine-specific settings
outside the MCP directory, inject only a config-file pointer from the MCP client:

```toml
[mcp_servers.eden.env]
EDEN_CONFIG_FILE = "D:\\private-config\\eden-mcp.toml"
```

Any individual `EDEN_*` setting may still be injected externally for a temporary override. The MCP
does not write these values into its own process environment. It reads them once during startup and
does not forward MCP-only configuration to the Eden child. The child receives the host environment
plus only two MCP-added values: a reserved `EDEN_MCP_PORT` and random one-process
`EDEN_MCP_TOKEN`. These are required by the private loopback control protocol.

Optional externally injected environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `EDEN_CONFIG_FILE` | Explicit portable TOML path | `<portable-root>\eden-mcp.toml` |
| `EDEN_PORTABLE_ROOT` | TOML discovery and built-in-default root | Frozen executable directory or CWD |
| `EDEN_EXECUTABLE` | Full or portable-root-relative path to `eden.exe` | `eden.exe` |
| `EDEN_LOG_PATH` | Explicit `eden_log.txt` path | Auto-detected |
| `EDEN_STARTUP_TIMEOUT` | Window/game-readiness timeout in seconds | `20` |
| `EDEN_CONTROL_TIMEOUT` | Time to detect the optional endpoint | `3` |
| `EDEN_REQUEST_TIMEOUT` | Normal endpoint request timeout | `30` |
| `EDEN_UPDATE_TIMEOUT` | Update installation/load timeout | `600` |
| `EDEN_ALLOWED_GAME_DIRS` | `;`-delimited allowed base/update roots on Windows | Unrestricted |
| `EDEN_PROFILE_TEMPLATE` | Portable profile cloned for each session | `user` |
| `EDEN_SESSION_ROOT` | Parent directory for managed session files | `sessions` |
| `EDEN_MAX_SESSIONS` | Concurrent managed-session limit, maximum 32 | `4` |
| `EDEN_SESSION_MIN_FREE_MB` | Free-space reserve after cloning a managed profile | `512` |
| `EDEN_REQUIRE_CONTROL` | Reject an unpatched binary instead of using desktop fallback | `true` in portable mode |

## Standalone release safeguards

The supplied portable config sets `EDEN_REQUIRE_CONTROL=true` for a release that bundles the patched
Eden binary. This turns a
missing or mismatched endpoint into an actionable start error instead of silently reducing the
available controls. Set it to `false` explicitly when an upstream, unpatched Eden installation
should use the Windows desktop fallback deliberately.

Before first use and after replacing `eden.exe`, call `eden_check_environment` with
`probe_control=true`. The probe starts one new diagnostic Eden process, authenticates protocol 2,
requests its shutdown, and reports the exit code. It never attaches to an existing user-run Eden
process and is rejected while an MCP-managed session is active. Calling it with the default
`probe_control=false` performs only filesystem and configuration checks.

An `overall=ok` report means the executable and profile exist, the session root is writable, all
configured game roots exist, and no profile prerequisite warning was found. Key or NAND warnings
usually mean encrypted games cannot boot. An unrestricted game root is also reported as a warning.
For a guarded standalone release, additionally require `control.available=true`, `protocol=2`, and
`return_code=0` from the active probe.

Managed-session creation calculates the profile-template size before copying and preserves the
configured free-space reserve. A failed hardlink/copy/profile rewrite removes only the newly created
session directory; pre-existing paths are never cleaned up as part of that rollback.

Typical parallel flow:

1. call `eden_create_session` twice;
2. call `eden_start_game` for each returned `session_id` (calls may run concurrently);
3. pass the same ID to input, screenshot, status, and log tools;
4. call `eden_stop_session`, setting `remove_profile=true` for disposable test sessions.

## Patched Eden build

The control-enabled source is published at <https://github.com/Leuconoe/eden>, based on Eden master
`a43664c0fd9bb56d2bb4ef3b4f1943a19b767066`. In the portable release the working binary is:

```text
<portable-root>\eden.exe
```

Build from a Visual Studio developer environment with the configured Clang toolchain:

```powershell
cmake --build build-mcp-clang --target eden.exe --parallel 8
```

The endpoint activates only when the MCP launcher supplies a random `EDEN_MCP_TOKEN` and reserved
`EDEN_MCP_PORT`; ordinary Eden launches do not expose it.

## Safety and semantics

- The server stops only the Eden process it started. Existing user-run Eden processes are ignored.
- Managed sessions hardlink/copy the configured executable and clone the profile template. Profile
  data is retained by default and removed only when `remove_profile=true` is explicit.
- Base/update paths are rejected outside `EDEN_ALLOWED_GAME_DIRS` when that policy is configured.
- Touch coordinates are pixels in the latest screenshot/screen-size space. Pass `source_width` and
  `source_height` when reusing coordinates from a resized image.
- The update path currently invokes Eden's existing Install NSP operation and persists in the
  selected profile NAND. Managed sessions keep this mutation isolated from the template and other
  sessions.
- Source base/update files are opened read-only by the workflow and are not copied or redistributed.
- Automation shutdown deliberately exits after response/log flush because Eden's normal Qt teardown
  was observed to hang or access-violate intermittently under automated guest shutdown.

See [architecture.md](architecture.md), [control-protocol.md](control-protocol.md), and
[pdca.md](pdca.md) for design details and acceptance evidence.
