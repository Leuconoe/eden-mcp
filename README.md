# Eden MCP

Local Model Context Protocol server for automating the Eden Nintendo Switch emulator.

Version 0.4.0 supports a relocatable Windows layout, isolated parallel sessions, native screenshots,
host-key and virtual-controller input, touch, bounded logs, and optional base-plus-update boot.

> [!IMPORTANT]
> Full MCP automation requires the control-enabled custom Eden build. An official or otherwise
> unpatched Eden binary provides only the reduced Windows desktop fallback and cannot provide direct
> Switch buttons, multi-touch, native occlusion-safe screenshots, game readiness, or separate update
> installation. Download the matching build from the
> [Eden control build release](https://github.com/Leuconoe/eden/releases/tag/eden-mcp-v0.4.0), or use
> the [Eden MCP portable release](https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0), which
> already includes it.

See [the full documentation](docs/eden-mcp.md) for installation, configuration, tool contracts,
safety behavior, and test evidence.

The corresponding control-enabled Eden source is available at
<https://github.com/Leuconoe/eden/tree/eden-mcp-v0.4.0>. Releases never include console keys,
firmware, NAND data, game files, updates, saves, or screenshots.
