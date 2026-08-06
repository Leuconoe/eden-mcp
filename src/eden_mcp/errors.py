class EdenMcpError(RuntimeError):
    """Base class for actionable Eden MCP errors."""


class ConfigurationError(EdenMcpError):
    """The local Eden installation or MCP configuration is invalid."""


class EdenNotRunningError(EdenMcpError):
    """An operation requires a running Eden process."""


class EdenWindowError(EdenMcpError):
    """The Eden render window could not be located or controlled."""


class EdenControlRequiredError(EdenMcpError):
    """The operation needs the optional in-process Eden control endpoint."""


class EdenControlProtocolError(EdenMcpError):
    """The optional Eden control endpoint returned an invalid response."""
