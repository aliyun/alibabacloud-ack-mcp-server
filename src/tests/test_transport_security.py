import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transport_security import TransportSecurityMiddleware, TransportSecuritySettings


@pytest.mark.parametrize(
    ("bind", "host", "origin", "status"),
    [
        ("127.0.0.1", "localhost", None, 200),
        ("localhost", "LOCALHOST:8000", "http://localhost:3000", 200),
        ("127.0.0.1", "127.0.0.1:8000", "https://127.0.0.1", 200),
        ("::1", "[::1]:8000", "http://[::1]:3000", 200),
        ("127.0.0.1", "localhost", "https://other.invalid", 403),
        ("127.0.0.1", "localhost", "http://localhost.invalid", 403),
        ("127.0.0.1", "localhost", "http://localhost:65536", 403),
        ("127.0.0.1", "localhost", "http://localhost/path", 403),
        ("127.0.0.1", "localhost", "", 403),
        ("127.0.0.1", "localhost", "null", 403),
        ("127.0.0.1", "", None, 421),
        ("127.0.0.1", "other.invalid", None, 421),
        ("127.0.0.1", "localhost:65536", None, 421),
        ("0.0.0.0", "localhost", None, 421),
        ("0.0.0.0", "localhost", "http://localhost", 421),
        ("::", "127.0.0.1:8000", None, 421),
        ("::", "localhost", "http://localhost", 421),
        ("0.0.0.0", "0.0.0.0:8000", None, 421),
        ("::", "[::]:8000", None, 421),
        ("192.0.2.1", "192.0.2.1:8000", None, 200),
        ("192.0.2.1", "192.0.2.1:8000", "http://192.0.2.1:8000", 403),
        ("2001:db8::1", "[2001:db8::1]:8000", None, 200),
    ],
)
def test_default_header_policy(bind, host, origin, status):
    app = TransportSecurityMiddleware(PlainTextResponse("ok"), TransportSecuritySettings(bind_host=bind))
    headers = [("host", host)]
    if origin is not None:
        headers.append(("origin", origin))
    assert TestClient(app).get("/", headers=headers).status_code == status


def test_configured_allowlists():
    settings = TransportSecuritySettings(
        allowed_hosts=["mcp.example.invalid:*", "*.example.invalid"],
        allowed_origins=["https://app.example.invalid", "http://localhost:*"],
    )
    client = TestClient(TransportSecurityMiddleware(PlainTextResponse("ok"), settings))
    host = ("host", "mcp.example.invalid:443")
    assert client.get("/", headers=[host]).status_code == 200
    assert client.get("/", headers=[host, ("origin", "https://app.example.invalid")]).status_code == 200
    assert client.get("/", headers=[host, ("origin", "http://localhost:3000")]).status_code == 200
    assert client.get("/", headers=[host, ("origin", "https://localhost")]).status_code == 403
    assert client.get("/", headers={"host": "other.example.invalid"}).status_code == 421
    assert client.get("/", headers=[host, host]).status_code == 421
    origin = ("origin", "https://app.example.invalid")
    assert client.get("/", headers=[host, origin, origin]).status_code == 403


def test_absolute_dns_names_with_root_dot():
    settings = TransportSecuritySettings(
        allowed_hosts=["ack-mcp-server.default.svc.cluster.local:8000"],
        allowed_origins=["http://ack-mcp-server.default.svc.cluster.local:8000"],
    )
    client = TestClient(TransportSecurityMiddleware(PlainTextResponse("ok"), settings))
    host = ("host", "ack-mcp-server.default.svc.cluster.local.:8000")
    assert client.get("/", headers=[host]).status_code == 200
    assert client.get("/", headers=[host, ("origin", "http://ack-mcp-server.default.svc.cluster.local.:8000")]).status_code == 200
    assert client.get("/", headers=[host, ("origin", "http://other.invalid.:8000")]).status_code == 403
    assert client.get("/", headers={host[0]: "ack-mcp-server.default.svc..:8000"}).status_code == 421


def test_allowlist_entries_with_root_dot():
    settings = TransportSecuritySettings(
        allowed_hosts=["svc.example.invalid.:8000"],
        allowed_origins=["http://svc.example.invalid.:8000"],
    )
    client = TestClient(TransportSecurityMiddleware(PlainTextResponse("ok"), settings))
    assert client.get("/", headers={"host": "svc.example.invalid.:8000"}).status_code == 200
    assert client.get("/", headers={"host": "svc.example.invalid:8000"}).status_code == 200
    assert client.get("/", headers=[("host", "svc.example.invalid.:8000"), ("origin", "http://svc.example.invalid.:8000")]).status_code == 200
    # The trailing dot is the absolute-name spelling of the same DNS name, so
    # origins are matched on their DNS-equivalent form in both directions.
    assert client.get("/", headers=[("host", "svc.example.invalid:8000"), ("origin", "http://svc.example.invalid:8000")]).status_code == 200
    assert client.get("/", headers=[("host", "svc.example.invalid:8000"), ("origin", "http://other.invalid:8000")]).status_code == 403


def test_wildcard_allowlist_entries_with_root_dot():
    # A wildcard entry written with a trailing root dot must still match, with
    # or without the dot in the request Host.
    settings = TransportSecuritySettings(allowed_hosts=["svc.example.invalid.:*"])
    client = TestClient(TransportSecurityMiddleware(PlainTextResponse("ok"), settings))
    assert client.get("/", headers={"host": "svc.example.invalid.:8000"}).status_code == 200
    assert client.get("/", headers={"host": "svc.example.invalid:8000"}).status_code == 200
    assert client.get("/", headers={"host": "other.invalid:8000"}).status_code == 421


@pytest.mark.parametrize(
    ("transport", "routes"),
    [("http", [("POST", "/mcp")]), ("sse", [("GET", "/sse"), ("POST", "/messages/")])],
)
def test_fastmcp_checks_headers_before_routing(transport, routes):
    server = FastMCP("transport-security-test")

    @server.custom_route("/health", methods=["GET"])
    async def health(request):
        return PlainTextResponse("ok")

    middleware = [Middleware(TransportSecurityMiddleware, settings=TransportSecuritySettings())]
    with TestClient(server.http_app(transport=transport, middleware=middleware)) as client:
        for method, path in routes:
            assert client.request(method, path, headers={"host": "other.invalid"}).status_code == 421
            assert client.request(
                method, path, headers={"host": "localhost", "origin": "https://other.invalid"}
            ).status_code == 403
        assert client.get("/health", headers={"host": "localhost"}).text == "ok"


@pytest.mark.parametrize("transport", ["stdio", "http", "sse"])
def test_cli_attaches_security_only_for_http_transports(monkeypatch, transport):
    import main_server

    server = Mock()
    monkeypatch.setattr(main_server, "create_main_server", Mock(return_value=server))
    monkeypatch.setattr(main_server, "DOTENV_AVAILABLE", False)
    monkeypatch.setattr(main_server, "logger", Mock())
    monkeypatch.delenv("ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("ACCESS_KEY_SECRET", raising=False)
    monkeypatch.setenv("ALLOWED_HOSTS", "one.invalid, two.invalid")
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://unused.invalid")
    monkeypatch.setattr(sys, "argv", [
        "main_server", "--transport", transport, "--host", "0.0.0.0",
        "--allowed-origins", "https://app.example.invalid",
    ])

    main_server.main()

    if transport == "stdio":
        server.run.assert_called_once_with()
    else:
        assert server.run.call_count == 1
        kwargs = server.run.call_args.kwargs
        assert kwargs["transport"] == transport
        middleware, = kwargs["middleware"]
        assert middleware.cls is TransportSecurityMiddleware
        assert middleware.kwargs["settings"] == TransportSecuritySettings(
            bind_host="0.0.0.0",
            allowed_hosts=["one.invalid", "two.invalid"],
            allowed_origins=["https://app.example.invalid"],
        )
