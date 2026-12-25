# 安全策略

- [安全策略](#安全策略)
  - [报告安全问题](#报告安全问题)
  - [漏洞管理计划](#漏洞管理计划)
    - [关键更新和安全通知](#关键更新和安全通知)
  - [Kubectl Connection Settings](#kubectl-connection-settings)
  - [Network Security Configuration](#network-security-configuration)
    - [Host Binding](#host-binding)
    - [DNS Rebinding Protection](#dns-rebinding-protection)
    - [Authentication Recommendations](#authentication-recommendations)
    - [Transport Security (TLS/HTTPS)](#transport-security-tlshttps)

## 报告安全问题

**请勿创建 ISSUE** 来报告安全问题。请您发送邮件至 **kubernetes-security@service.aliyun.com**，相关安全团队将第一时间启动评估并及时回复。

请您遵循[保密政策](./embargo-policy.md)处理所有与安全相关的问题。

## 漏洞管理计划

### 关键更新和安全通知

我们从以下来源了解关键软件更新和安全威胁：

1. GitHub Security Alerts
2. [Dependabot](https://dependabot.com/) 依赖更新
3. 自动化的Trivy安全扫描

## Kubectl Connection Settings

`ack_kubectl` uses the kubeconfig selected by the server. It rejects caller-supplied overrides for the API server, credentials, and TLS trust settings in both read-only and write modes. Benign short-option values work in any form (e.g., `-n kube-system`, `-n=kube-system`, or `-nmonitoring-system`); only actual restricted shorthands such as `-s` are rejected.

## Network Security Configuration

### Host Binding

By default, the server binds to `127.0.0.1` (localhost), which only allows local access. This is the recommended configuration for development environments.

- **Development**: Use `localhost` or `127.0.0.1` (default) for local-only access.
- **Production**: If network access is required, configure the bind address, the trusted Host and Origin allowlists, and authentication (e.g., through a reverse proxy). Host and Origin validation do not authenticate callers.

### DNS Rebinding Protection

The server checks Host and Origin before routing requests on the HTTP and SSE transports.

- When bound to a loopback address, Host must match `localhost`, `127.0.0.1`, or `[::1]`. On any other bind, the loopback Host names are not trusted: Host must match the concrete bind IP or a configured trusted Host. Binding a concrete non-loopback IP adds that IP to the trusted Host set by default, so clients sending the bind IP as Host pass without configuration. A wildcard bind (`0.0.0.0`, `::`) trusts no Host value by default and requires `--allowed-hosts` entries for the Host value clients actually send. Missing or invalid Host receives `421 Misdirected Request`; wildcard bind addresses are not trusted Host values by default.
- A request without Origin can proceed only if Host is valid. An explicit Origin list replaces the Origin defaults.
- Without an explicit Origin list, a loopback bind accepts HTTP(S) origins on `localhost`, `127.0.0.1`, and `[::1]`, with or without a port. A non-loopback bind rejects every request that carries Origin. Invalid Origin receives `403 Forbidden` when Host is valid.

**Configuration:**

Use `--allowed-hosts` or `ALLOWED_HOSTS` to add comma-separated trusted authorities as received by the backend. Specify an exact hostname or IP (bracket IPv6), with or without an explicit port as sent by the client. A `:*` suffix accepts any valid explicit port for that exact hostname or IP; hostname wildcards are not supported. For example, `mcp.example.com,mcp.example.com:443` allows both forms. Configure this for Service or proxy names before upgrading existing networked deployments.

Use the `--allowed-origins` CLI parameter (comma-separated list):

```bash
python -m src.main_server --transport http --host 127.0.0.1 --port 8000 \
  --allowed-origins "http://localhost:3000,https://myapp.example.com"
```

Or set the `ALLOWED_ORIGINS` environment variable:

```bash
export ALLOWED_ORIGINS="http://localhost:3000,https://myapp.example.com"
python -m src.main_server --transport http --host 127.0.0.1 --port 8000
```

### Authentication Recommendations

The [MCP 2025-11-25 Authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) defines an optional OAuth 2.1 authorization framework for HTTP/SSE transport. The current version of this server does not include built-in authentication.

For production deployments, we recommend the following approaches to secure your MCP server:

- **Reverse Proxy**: Use Nginx or Envoy in front of the server with authentication modules
- **API Gateway**: Use an API Gateway with built-in authentication and authorization
- **Kubernetes NetworkPolicy / Service Mesh**: Restrict network access at the infrastructure level
- **VPN / Private Network**: Limit access to trusted networks (e.g., VPC boundaries)

### Transport Security (TLS/HTTPS)

- **Production environments should always use HTTPS/TLS** to encrypt traffic between clients and the server.
- TLS termination is best handled by a reverse proxy (e.g., Nginx, Envoy, or a cloud load balancer).
- The MCP specification requires that authorization endpoints **must** use HTTPS.
