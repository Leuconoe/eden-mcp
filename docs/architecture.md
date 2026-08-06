# Architecture and prior-art analysis

Research snapshot: 2026-08-06.

## Prior art

The tool contract uses patterns from three active automation projects:

| Pattern | mobile-next/mobile-mcp | CursorTouch/Android-MCP | ryubing-mcp | Eden decision |
|---|---|---|---|---|
| Discovery | Devices and screen size | ADB devices | Default plus managed sessions | Default plus isolated managed sessions |
| Input | Touch, text, buttons | Touch, drag, text, keys | Simultaneous Switch buttons and analog sticks | Host keys, direct Switch buttons, and 16-finger touch |
| Observation | PNG and accessibility tree | Screenshot and annotated tree | PNG/JPEG plus cursor logs | Native PNG and bounded log tail |
| Lifecycle | Launch/terminate apps | App and shell control | Isolated profiles and parallel sessions | Base/update launch and parallel managed stop |
| Path safety | Device-scoped | Device-scoped | Configurable game-directory allowlist | Canonical local paths plus configurable allowlist |

Sources inspected:

- <https://github.com/mobile-next/mobile-mcp> at commit
  `36bcb0ef89e0b4ac3dd2c1cf376cdc13b0f66e27`
- <https://github.com/CursorTouch/Android-MCP> at commit
  `5fa453b4d142463bf3cc1a362d03540a16b84774`
- The separately developed RyuBing MCP, including its managed-session and bridge protocol
  implementation

## Eden source integration

Eden master commit `a43664c0fd9bb56d2bb4ef3b4f1943a19b767066` was extended in the downstream
repository <https://github.com/Leuconoe/eden> with an opt-in control endpoint. The patch
touches only the Qt frontend and is inactive unless both `EDEN_MCP_PORT` and `EDEN_MCP_TOKEN` are
present.

The endpoint:

- binds only to `127.0.0.1` and authenticates every JSONL request with a random per-process token;
- reports game readiness rather than treating process startup as a successful boot;
- feeds host keys, virtual Switch buttons, and touch events into Eden's own input subsystems;
- waits for the renderer's native screenshot callback;
- flushes and reports Eden's actual log path;
- installs a supplied update NSP before booting the base file;
- returns a successful automation shutdown without entering Eden's intermittently crashing GUI
  teardown path.

The working Windows build uses Clang 22.1.3. A local MSVC build compiled but failed in guest service
dispatch for the LOOPERS fixture; the stock Eden nightly and working MCP build both use Clang 22.x.

## Layering

```text
MCP client
   |
   | stdio / MCP tools
   v
eden-mcp
   |-- preferred: authenticated 127.0.0.1 JSONL endpoint
   `-- fallback: Windows process/window automation + eden_log.txt
                         |
                         v
                    Eden emulator
```

## Backend capabilities

| Capability | Unmodified Eden/Windows | Patched Eden endpoint |
|---|---:|---:|
| Base launch | Yes | Yes |
| Separate update before boot | No | Yes |
| Host keyboard input | Yes | Yes |
| Direct Switch buttons | No | Yes |
| Single touch | Yes | Yes |
| Multi-touch | No | Yes, IDs 0-15 |
| Native screenshot while occluded | No | Yes |
| Log tail | Yes | Yes, with explicit flush |

`eden_status` reports this matrix dynamically. Unsupported operations fail explicitly.

## Standalone failure handling

| Failure | Result |
|---|---|
| Missing/moved executable or profile template | Configuration error names the missing path |
| Official or mismatched Eden binary | Hard failure in portable mode; reduced fallback only when explicitly enabled |
| Missing keys, NAND, or portable config | Environment check returns a warning before game launch |
| Missing allowlisted root or game outside it | Environment/start check fails without opening the title |
| Insufficient session disk space | Clone is rejected before copying, including the configured reserve |
| Process creation denied or executable invalid | Start error includes the executable path and OS error |
| Partial isolated-profile creation | Only the directory created by that attempt is rolled back |
| Endpoint probe while a managed session runs | Probe is rejected so active test sessions are not disturbed |

`eden_check_environment(probe_control=true)` is the standalone release smoke test. It launches and
stops its own authenticated diagnostic process; it does not discover, attach to, or terminate an
unmanaged Eden process.

## Portable configuration

The default release root contains `eden-mcp.toml`, `eden.exe`, `user/`, and generated `sessions/`.
Every TOML path is relative to `portable.root`, so moving the complete directory does not invalidate
the configuration. Individual `EDEN_*` environment variables override matching TOML values without
discarding the remaining portable settings. The server never mutates its own environment. Before
launching Eden it removes MCP-only configuration variables from the copied child environment and
adds only the random endpoint token and reserved loopback port.

## Update and profile semantics

The current Eden endpoint uses Eden's existing `ContentManager::InstallNSP`, so an update is
installed persistently in the selected Eden profile's NAND before base boot. Managed sessions clone
the configured portable template, rewrite all data paths to the clone, and launch a hardlinked/copied
executable beside it. Updates, saves, screenshots, and logs are therefore isolated per process.

RyuBing's session-only update registration remains the better long-term contract. Eden should replace
persistent update installation when a safe frontend/core registration API exists.

## RyuBing parity roadmap

The active `ryubing-mcp` implementation is now the reference for the next Eden iterations:

Completed parity items are configurable allowed-game-directory roots, isolated managed profiles,
multiple concurrent processes, and explicit profile retention/removal.

Remaining follow-ups are simultaneous button chords, analog sticks, cursor-based structured logs,
JPEG/resize controls, and session-only update application.
