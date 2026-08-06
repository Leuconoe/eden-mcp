# Eden control protocol

This is the version 2 contract implemented in the local Eden source worktree. It is not present in
upstream Eden yet.

## Activation and security

- Eden starts the endpoint only when both `EDEN_MCP_PORT` and `EDEN_MCP_TOKEN` are present.
- Bind only to `127.0.0.1`.
- Every request must contain the full random token inherited from the MCP-launched process.
- Accept newline-delimited UTF-8 JSON, one response per request, with a 32 MiB response limit.
- Do not expose arbitrary shell or filesystem APIs.

Request:

```json
{"id":"opaque","token":"secret","method":"ping","params":{}}
```

Success response:

```json
{"id":"opaque","ok":true,"result":{"service":"eden-control","version":2}}
```

Error response:

```json
{"id":"opaque","ok":false,"error":"actionable message"}
```

## Version 2 methods

| Method | Required parameters | Result/behavior |
|---|---|---|
| `ping` | none | service and protocol version |
| `status` | none | whether a game is running and first-frame preparation is complete |
| `screen_size` | none | screenshot/render `width`, `height` |
| `key` | `key`, `action`, `hold_ms`, `modifiers` | inject through Eden input subsystem |
| `button` | Switch button, action, hold duration, player | inject a native virtual gamepad button |
| `touch` | coordinates, action, source size, finger ID | map screenshot pixels to normalized Eden touch |
| `screenshot` | writable `.png` `path` | complete only after native renderer saved the PNG |
| `load_game` | `base_path`, optional `update_path` | persist update in profile NAND, refresh providers, then boot base |
| `flush_logs` | none | flush and return Eden's actual log path |
| `shutdown` | none | acknowledge, flush logs, and terminate the automation process successfully |

All handlers must execute on the Qt GUI thread. `screenshot` and update installation may respond
asynchronously; the request ID remains pending until completion. A failed update must prevent base
boot and return a structured error.

`screenshot` rejects requests until `status.ready` is true. The MCP waits for this state during
`eden_start_game`, preventing a renderer request from hanging behind Eden's loading screen.

## Eden contribution boundaries

The local patch is confined to the Qt frontend:

- add `automation_server.{h,cpp}` and Qt Network linkage;
- instantiate it only when the environment variables are set;
- expose narrow `MainWindow`/`GRenderWindow` automation methods;
- call existing `InputCommon`, renderer screenshot, and `ContentManager::InstallNSP` APIs;
- document the endpoint as local testing automation, disabled by default.

Normal Qt guest teardown intermittently hung or access-violated during repeated automation stops.
The endpoint therefore exits after its response and log flush instead of entering that path. This
tradeoff is isolated to opt-in automation launches and should be revisited with Eden maintainers
before upstreaming.
