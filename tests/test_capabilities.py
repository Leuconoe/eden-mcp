from eden_mcp.capabilities import CONTRACT_NAME, CONTRACT_VERSION, eden_capabilities


def test_idle_capabilities_keep_runtime_preconditions_explicit() -> None:
    result = eden_capabilities(
        backend=None,
        running=False,
        require_control=True,
    )

    assert result["contract"] == {"name": CONTRACT_NAME, "version": CONTRACT_VERSION}
    assert result["operations"]["launch"]["base"] == "available"
    assert result["operations"]["input"]["buttons"] == "conditional"
    assert result["operations"]["input"]["analog"] == "unavailable"
    assert result["operations"]["capture"]["terminalFailureEvidence"] == "available"
    assert result["operations"]["sessions"]["managedTitleKeyInjection"] == "available"
    assert result["operations"]["sessions"]["titleScopedReuse"] == "available"
    assert result["operations"]["sessions"]["defaultProfileSeeding"] == "available"
    assert result["operations"]["sessions"]["explicitRetentionApply"] == "available"
    assert result["operations"]["diagnostics"]["singleActivePatchDefault"] == "available"
    assert result["tools"]["createSession"] == "eden_create_session"
    assert result["tools"]["injectTitleKey"] == "eden_inject_title_key"


def test_active_control_backend_advertises_full_protocol_two_features() -> None:
    result = eden_capabilities(
        backend="eden-control",
        running=True,
        require_control=True,
        session_id="qa",
    )

    assert result["session"] == {"id": "qa", "running": True}
    assert result["operations"]["launch"]["update"] == "available"
    assert result["operations"]["capture"]["visualLoopDetection"] == "available"
