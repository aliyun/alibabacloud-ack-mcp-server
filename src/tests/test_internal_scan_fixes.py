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


def test_validate_region_id_error_echoes_input_capped_and_quoted():
    region = "a" + "LONGVALUE" * 20
    with pytest.raises(ValueError) as exc_info:
        validate_region_id(region)
    message = str(exc_info.value)
    assert len(message) < 120
    assert region not in message
    assert message.endswith(repr(region[:32]))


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


def _log_with_secret():
    return ExecutionLog(
        messages=["Resolved endpoint https://secret-host.example.com:9090/api/v1/query?token=abc"],
        api_calls=[{"url": "https://secret-host.example.com:9090/api/v1/query?token=abc", "status": 200},
                   {"endpoint": "https://secret-host.example.com:9090/api/v1/query", "mode": "LOCAL"}],
    )


def test_execution_log_serialization_is_redacted():
    data = _log_with_secret().model_dump()
    dumped = str(data)
    assert "secret-host.example.com" not in dumped
    assert "token=abc" not in dumped
    assert "https://***/api/v1/query?***" in dumped


def test_output_model_execution_log_response_is_redacted():
    from models import BaseOutputModel

    class Out(BaseOutputModel):
        result: str = "ok"

    token = enable_execution_log_ctx.set(True)
    try:
        out = Out(execution_log=_log_with_secret())
        data = out.model_dump()
    finally:
        enable_execution_log_ctx.reset(token)

    assert "execution_log" in data
    dumped = str(data["execution_log"])
    assert "secret-host.example.com" not in dumped
    assert "token=abc" not in dumped


def test_dict_error_response_execution_log_is_redacted():
    import json
    from pydantic import TypeAdapter

    token = enable_execution_log_ctx.set(True)
    try:
        body = {"error_code": "X", "error_message": "boom", "execution_log": _log_with_secret()}
        dumped = json.dumps(body, default=TypeAdapter(ExecutionLog).dump_python)
    finally:
        enable_execution_log_ctx.reset(token)

    assert "secret-host.example.com" not in dumped
    assert "token=abc" not in dumped


@pytest.mark.parametrize("argv_suffix", [
    ["--access-key-id", "AKIAFAKEID123", "--access-key-secret", "FAKESECRET"],
    ["--access-key-id=AKIAFAKEID123", "--access-key-secret=FAKESECRET"],
])
def test_removed_credential_flags_rejected_without_echo(monkeypatch, capsys, argv_suffix):
    import main_server

    monkeypatch.setattr(main_server, "DOTENV_AVAILABLE", False)
    monkeypatch.setattr(sys, "argv", ["main_server"] + argv_suffix)
    with pytest.raises(SystemExit) as exc:
        main_server.main()
    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "AKIAFAKEID123" not in stderr
    assert "FAKESECRET" not in stderr
    assert "ACCESS_KEY_ID" in stderr


@pytest.mark.parametrize("argv_suffix", [
    # argparse resolves unambiguous long-option prefixes, so abbreviations of
    # the removed credential flags reach the generic parser error path.
    ["--access-key-i=AKIAFAKEID123"],
    ["--access-key-i", "AKIAFAKEID123"],
    ["--access-key-sec", "FAKESECRET"],
    ["--access-key-sec=FAKESECRET"],
])
def test_abbreviated_unknown_args_rejected_without_echo(monkeypatch, capsys, argv_suffix):
    import main_server

    monkeypatch.setattr(main_server, "DOTENV_AVAILABLE", False)
    monkeypatch.setattr(sys, "argv", ["main_server"] + argv_suffix)
    with pytest.raises(SystemExit) as exc:
        main_server.main()
    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "AKIAFAKEID123" not in stderr
    assert "FAKESECRET" not in stderr
    # The fixed message must keep argparse usage, not a literal None.
    assert "usage:" in stderr
    assert "None" not in stderr


def test_invalid_choice_error_shows_usage_without_values(monkeypatch, capsys):
    import main_server

    monkeypatch.setattr(main_server, "DOTENV_AVAILABLE", False)
    monkeypatch.setattr(sys, "argv", ["main_server", "--transport", "bogus"])
    with pytest.raises(SystemExit) as exc:
        main_server.main()
    assert exc.value.code == 2
    stderr = capsys.readouterr().err
    assert "usage:" in stderr
    assert "None" not in stderr
    assert "bogus" not in stderr


def test_redact_url_handles_uppercase_scheme_and_fragment():
    from models import redact_url

    redacted = redact_url("HTTPS://prom.internal.example/api/v1/query?token=abc#access_token=secret123")
    assert redacted == "https://***/api/v1/query?***#***"
    assert "prom.internal.example" not in redacted
    assert "abc" not in redacted
    assert "secret123" not in redacted


def test_security_packaging_and_deploy_invariants():
    from pathlib import Path
    import tomllib

    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    py_modules = pyproject["tool"]["setuptools"]["py-modules"]
    assert "transport_security" in py_modules
    assert len(py_modules) == len(set(py_modules))

    dockerfile = (repo_root / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "ARG KUBECTL_VERSION=" in dockerfile
    assert "FROM registry.k8s.io/kubectl:${KUBECTL_VERSION} AS kubectl-image" in dockerfile

    rbac = (repo_root / "deploy" / "helm" / "templates" / "rbac.yaml").read_text(encoding="utf-8")
    assert '{{ if .Values.allowWrite }}, "create", "update", "patch", "delete"{{ end }}' in rbac

    benchmark = (repo_root / "benchmarks" / "run_benchmark.sh").read_text(encoding="utf-8")
    assert 'echo "$full_command"' not in benchmark
