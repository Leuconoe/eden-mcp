Eden MCP portable bundle v0.4.0
================================

IMPORTANT: Full MCP functionality requires the control-enabled custom Eden build included in this
archive. Do not replace eden.exe with an official/unpatched build unless the reduced Windows desktop
fallback is intentional.

Custom build: https://github.com/Leuconoe/eden/releases/tag/eden-mcp-v0.4.0
Complete bundle: https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0
Corresponding source: https://github.com/Leuconoe/eden/tree/eden-mcp-v0.4.0

1. Install uv: https://docs.astral.sh/uv/
2. Start eden.exe once if needed so Eden can initialize its portable user folder.
3. Supply your own legally obtained keys and firmware through Eden's normal UI.
4. Run run-eden-mcp.cmd and configure your MCP client to launch that command.
5. Call eden_check_environment with probe_control=true before starting a game.

The bundle intentionally contains no keys, firmware, NAND data, games, updates, saves, or
screenshots. The user folder contains only this notice and is writable.

Configuration
-------------
eden-mcp.toml, eden.exe, user, and sessions use paths relative to the bundle directory. Normal
portable use needs no environment variables. To keep machine-specific configuration elsewhere,
inject only EDEN_CONFIG_FILE from the MCP client.

Source and licenses
-------------------
MCP source: https://github.com/Leuconoe/eden-mcp/tree/v0.4.0
Control-enabled Eden source: https://github.com/Leuconoe/eden/tree/eden-mcp-v0.4.0

eden-mcp is MIT licensed. Eden and the bundled eden.exe are GPL-3.0-or-later; see
LICENSE-Eden-GPL-3.0.txt and the corresponding source link above.
