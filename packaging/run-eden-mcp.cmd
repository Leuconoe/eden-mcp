@echo off
setlocal
where uv >nul 2>nul
if errorlevel 1 (
  echo uv was not found. Install it from https://docs.astral.sh/uv/ and try again.
  exit /b 1
)
pushd "%~dp0"
uv run --no-project --with "%~dp0eden_mcp-0.4.0-py3-none-any.whl" eden-mcp
set "EDEN_MCP_EXIT=%ERRORLEVEL%"
popd
exit /b %EDEN_MCP_EXIT%
