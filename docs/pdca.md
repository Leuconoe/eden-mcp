# PDCA delivery record

Snapshot: 2026-08-06. User-provided test content was read only; emulator state was kept in a
portable test profile. No game, update, key, firmware, NAND, save, or screenshot data is distributed.

## Cycle 1 — research and common contract

- Plan: inventory mobile MCP patterns, Eden internals, and the active RyuBing MCP.
- Do: define lifecycle, input, touch, screenshot, log, capability, and error contracts.
- Check: pin upstream commits and map each requested capability to a concrete backend.
- Act: keep desktop fallback limitations visible through `eden_status`; use RyuBing sessions as the
  next parity baseline.

Status: complete.

## Cycle 2 — unmodified Eden Windows adapter

- Plan: provide useful automation before requiring an emulator patch.
- Do: implement launch/window discovery, foreground keyboard and touch injection, render-area crop,
  log discovery, and bounded tails.
- Check: stock nightly booted LOOPERS; host key and touch changed rendered frames; screenshots and
  logs were captured.
- Act: retain this backend as a capability-reduced fallback.

Status: complete.

## Cycle 3 — Eden control endpoint

- Plan: remove focus/occlusion limits and support separate updates.
- Do: add an authenticated loopback JSONL endpoint to the Qt frontend for readiness, screen size,
  host keys, Switch buttons, touch, native screenshot, update/base load, log flush, and shutdown.
- Check: build with Clang 22.1.3; unit/protocol tests; native 1920x1080 screenshots; direct A button,
  host C key, and touch all changed real game frames.
- Act: replace unstable normal GUI teardown with an automation-only successful exit after response
  and log flush. Five consecutive boot/stop runs returned code 0 in 0.78-1.03 seconds.

Status: complete in the local `eden-source` worktree; upstream review remains a separate action.

## Cycle 4 — fixture acceptance

### LOOPERS base-only fixture

- Base: `LOOPERS [010062A0178A8000][v0][Base].nsp`
- Backend: `eden-control`
- Evidence: ready state true; native 1920x1080 captures; direct Switch A, host C, and touch changed
  frame output; logs returned from the portable profile.

### Harmonic Reflections base + update fixture

- Base title ID: `0100071022110000`
- Update package: `0100071022110800`, update version `v0.2.0`
- Evidence: Eden logs report both RomFS and ExeFS update application; the window reports title
  version `1.0.2`; button/touch input advanced to the language-selection screen; native screenshot
  and logs were retained.

Status: complete for every top-level title currently present in the supplied waiting directory.

## Cycle 5 — isolated parallel sessions

- Plan: add path allowlisting and isolated profiles before broadening unattended test coverage.
- Do: add three session tools and optional `session_id` routing to every control tool; clone portable
  profiles, hardlink/copy the executable, rewrite data paths, and enforce an optional game allowlist.
- Check: run LOOPERS and Harmonic Reflections 1.0.2 concurrently. Both processes were simultaneously
  ready on distinct PIDs, accepted direct A input, produced independent native captures and log
  paths, then exited with code 0. Disposable profiles were removed and the session root was empty.
- Act: retain profiles by default for diagnosis; remove only on explicit request; cap sessions at a
  configurable maximum of 4 by default and 32 absolutely.

Status: complete. The MCP exposed 12 tools at this checkpoint.

## Cycle 6 — standalone release hardening

- Plan: prevent a forked standalone release from silently running with a mismatched official Eden
  binary or an incomplete portable profile.
- Do: add an environment diagnostic tool, an optional control-endpoint requirement, process-spawn
  error translation, profile-size/free-space preflight, and race-safe partial-copy rollback.
- Check: run the static diagnostic and a live authenticated protocol-2 probe against the Clang
  build. The diagnostic process shut down with code 0. Unit tests cover valid/error reports,
  environment parsing, and low-disk rejection.
- Act: recommend `EDEN_REQUIRE_CONTROL=true` for bundled releases while retaining the fallback as an
  explicit compatibility option. Run the probe before first use and after replacing `eden.exe`.

Status: complete. Version 0.3.0 exposes 13 tools.

## Cycle 7 — portable configuration defaults

- Plan: make a forked release relocatable and usable without machine-specific environment paths.
- Do: add `eden-mcp.toml`, portable-root discovery, relative-path resolution, per-setting environment
  overrides, in-folder executable/profile/session defaults, and filtered child-process inheritance.
- Check: verify no-config defaults, TOML root/path handling, environment precedence, invalid-value
  errors, and the complete existing suite.
- Act: ship the TOML beside `eden.exe` and `user/`; keep the matching control endpoint mandatory in
  the release default. Prefer zero external variables for a normal portable run or inject only
  `EDEN_CONFIG_FILE` when machine-specific settings must live elsewhere.

Status: complete. Version 0.4.0 uses the portable layout by default.

## Cycle 8 — remaining RyuBing parity

- Plan: add simultaneous button chords and analog sticks next, followed by cursor logs.
- Check: extend the two-session smoke test with held-stick/chord behavior and bounded incremental log
  reads.
- Act: pursue JPEG/resize controls and session-only update registration as separate iterations.

Status: planned follow-up; not required for the current acceptance set.
