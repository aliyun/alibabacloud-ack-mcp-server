"""Regression tests for the internal security scan fixes (region validation, log gating/redaction)."""
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from models import ExecutionLog, redact_url, enable_execution_log_ctx
from runtime_provider import validate_region_id


@pytest.mark.parametrize("region", ["cn-hangzhou", "cn-beijing", "us-west-1", "a", "x" * 64])
def test_validate_region_id_accepts_valid_regions(region):
    assert validate_region_id(region) == region


def test_validate_region_id_accepts_center_when_allowed():
    assert validate_region_id("CENTER", allow_center=True) == "CENTER"


@pytest.mark.parametrize("region", [
    "CENTER",
    "evil.example#",
    "evil.example/",
    "cn hangzhou",
    "CN-Hangzhou",
    "",
    None,
    "x" * 65,
])
def test_validate_region_id_rejects_invalid_regions(region):
    with pytest.raises(ValueError):
        validate_region_id(region)


def test_cs_client_factory_falls_back_to_config_region(monkeypatch):
    import runtime_provider as rp

    monkeypatch.setattr(rp, "CredentialClient", lambda: object())
    provider = rp.ACKClusterRuntimeProvider()
    providers = provider.initialize_providers({"region_id": "cn-hangzhou"})
    factory = providers["cs_client_factory"]
    assert factory is not None

    assert factory("", {"region_id": "cn-hangzhou"}) is not None
    assert factory("cn-beijing", {}) is not None
    assert factory("CENTER", {}) is not None
    with pytest.raises(ValueError):
        factory("cn hangzhou", {"region_id": "cn-hangzhou"})


def test_redact_url_masks_host_and_query():
    assert redact_url("https://token123abc.cn-hangzhou.arms.aliyuncs.com:9443/api/v1/query?q=up") == \
        "https://***/api/v1/query?***"


def test_redact_url_keeps_short_path_segments():
    assert redact_url("https://host.example.com/api/v1/query") == "https://***/api/v1/query"


def test_redact_url_masks_long_path_segments():
    assert redact_url("https://host.example.com/some/verylongsecrettokenvalue123456") == \
        "https://***/some/***"


def test_redact_url_redacts_embedded_urls_in_text():
    text = "Calling API: https://host.example.com/api/v1/query?token=abc done"
    assert "token=abc" not in redact_url(text)
    assert "https://***/api/v1/query?***" in redact_url(text)


def test_log_to_logger_respects_execution_log_switch():
    messages = []

    def sink(message):
        messages.append(str(message))

    import loguru
    handler_id = loguru.logger.add(sink)
    try:
        log = ExecutionLog(messages=["Calling https://secret-host.example.com/api?token=abc"])
        token = enable_execution_log_ctx.set(False)
        try:
            log.log_to_logger()
            assert messages == []
        finally:
            enable_execution_log_ctx.reset(token)

        token = enable_execution_log_ctx.set(True)
        try:
            log.log_to_logger()
            assert len(messages) == 1
            assert "token=abc" not in messages[0]
            assert "https://***/api?***" in messages[0]
        finally:
            enable_execution_log_ctx.reset(token)
    finally:
        loguru.logger.remove(handler_id)
