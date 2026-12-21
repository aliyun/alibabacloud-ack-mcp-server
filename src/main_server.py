# Copyright aliyun.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Main MCP Server with FastMCP Proxy Mount Architecture.

This is the main entry point for the AlibabaCloud Container Service MCP Server.
It implements a microservices architecture using FastMCP proxy mount mechanism
to connect various sub-MCP servers.
"""

import argparse
import json
import os
import sys
from typing import Dict, Any, Optional, Literal
from loguru import logger
from fastmcp import FastMCP
from starlette.middleware import Middleware

from ack_audit_log_handler import ACKAuditLogHandler
from ack_controlplane_log_handler import ACKControlPlaneLogHandler
from ack_cost_analysis_handler import ACKCostAnalysisHandler
from transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from ack_autoscaling_handler import ACKAutoscalingHandler

# 尝试导入python-dotenv
try:
    from dotenv import load_dotenv

    DOTENV_AVAILABLE = True
except ImportError:
    DOTENV_AVAILABLE = False
    logger.warning("python-dotenv not available, environment variables will be read from system")

from config import Configs
from runtime_provider import ACKClusterRuntimeProvider
from ack_cluster_handler import ACKClusterHandler
from kubectl_handler import KubectlHandler
from ack_prometheus_handler import PrometheusHandler
from ack_diagnose_handler import DiagnoseHandler
from ack_inspect_handler import InspectHandler

# Define main server configuration
MAIN_SERVER_NAME = "alibabacloud-cs-main-server"
MAIN_SERVER_INSTRUCTIONS = """
AlibabaCloud Container Service Main MCP Server

This is the main MCP server that orchestrates multiple specialized sub-MCP servers
through FastMCP proxy mount mechanism. It provides comprehensive Kubernetes 
cluster management capabilities:

## Available Sub-Services:

1. **ACK Cluster Management** (/ack-cluster): 
   - Cluster task status queries
   - Cluster diagnostics creation and results

2. **ACK Addon Management** (/ack-addon):
   - List cluster addons
   - Install/uninstall cluster addons

3. **ACK NodePool Management** (/ack-nodepool):
   - Scale node pools
   - Remove nodes from node pools

4. **Kubernetes Client** (/kubernetes): 
   - Get/List/Create/Delete/Patch K8s resources
   - Get pod logs and events
   - Describe resources in detail

5. **ACK Diagnostics** (/ack-diagnose):
   - Cluster health diagnosis
   - Pod issue diagnosis  
   - Network connectivity diagnosis

6. **AlibabaCloud ACK Prometheus** (/observability-prometheus):
   - Execute PromQL queries
   - Natural language to PromQL translation
   - Get available metrics

7. **ACK APIServer Log Analysis** (/observability-sls):
   - Execute SLS SQL queries
   - Natural language to SLS SQL translation
   - APIServer error analysis

8. **AlibabaCloud ACK CloudResource Monitor** (/observability-cloudmonitor):
   - Get resource metrics
   - Create alert rules
   - Monitor resource health status

9. **Audit Log Querying** (/audit-log):
   - Query Kubernetes audit logs from SLS
   - Filter by namespace, resource type, user, time range
   - Support wildcard patterns and multiple value filters

Each sub-service is implemented as an independent MCP server that can also
run standalone. The main server coordinates these services and provides
a unified interface for comprehensive Kubernetes operations.

Use this server to streamline your Kubernetes operations and monitoring workflows.
"""

MAIN_SERVER_DEPENDENCIES = [
    "fastmcp",
    "pydantic", 
    "loguru",
    "kubernetes",
    "requests",
    "pyyaml",
    "cachetools",
    "aliyun-log-python-sdk",
    "pydantic-settings",
]


def create_main_server(
    settings_dict: Optional[Dict[str, Any]] = None,
    transport: Literal["stdio", "sse"] = "stdio",
    host: str = "127.0.0.1", 
    port: int = 8000,
) -> FastMCP:
    """Create and configure the main MCP server instance with proxy mounts.
    
    Args:
        settings_dict: Main server settings for sub-servers
        transport: Transport method ("stdio" or "sse")
        host: Host for SSE transport
        port: Port for SSE transport
        
    Returns:
        Configured main FastMCP server instance with mounted sub-servers
    """
    # Normalize settings
    settings: Dict[str, Any] = settings_dict or {}

    # Create runtime provider for main server (reuse ACK cluster runtime)
    runtime_provider = ACKClusterRuntimeProvider()

    # Create main MCP server
    main_mcp = FastMCP(
        name=MAIN_SERVER_NAME,
        instructions=MAIN_SERVER_INSTRUCTIONS,
        lifespan=runtime_provider.init_runtime,
    )

    # Attach config for lifespan provider access
    setattr(main_mcp, "_config", settings)

    # Register ACK Cluster tools directly on main server
    ACKClusterHandler(main_mcp, settings)
    # Register kubectl tool
    KubectlHandler(main_mcp, settings)
    # Register prometheus tools
    PrometheusHandler(main_mcp, settings)
    # Register diagnose tools
    DiagnoseHandler(main_mcp, settings)
    # Register inspect tools
    InspectHandler(main_mcp, settings)
    # Register audit log tools
    ACKAuditLogHandler(main_mcp, settings)
    # Register control plane log tools
    ACKControlPlaneLogHandler(main_mcp, settings)
    # Register cost analysis tools
    ACKCostAnalysisHandler(main_mcp, settings)
    # Register autoscaling tools
    ACKAutoscalingHandler(main_mcp, settings)

    return main_mcp


def main():
    """Run the main MCP server with CLI argument support."""
    # 加载.env文件
    if DOTENV_AVAILABLE:
        load_dotenv()
        logger.info("Loaded configuration from .env file")
    
    parser = argparse.ArgumentParser(
        description="AlibabaCloud Container Service Main MCP Server with Microservices Architecture"
    )
    parser.add_argument(
        "--allow-write",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Enable write access mode (allow mutating operations)",
    )
    parser.add_argument(
        "--transport",
        "-t",
        type=str,
        choices=["stdio", "sse", "http"],
        default="stdio",
        help="Transport method (default: stdio)"
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Host for SSE transport (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--port",
        "-p",
        type=int,
        default=8000,
        help="Port for SSE transport (default: 8000)"
    )
    parser.add_argument(
        "--region",
        "-r",
        type=str,
        help="AlibabaCloud region (default: from env REGION_ID or cn-hangzhou)"
    )
    parser.add_argument(
        "--access-key-id",
        type=str,
        help="[DEPRECATED] AlibabaCloud Access Key ID (default: from env ACCESS_KEY_ID). Use --access-key-file or environment variables instead."
    )
    parser.add_argument(
        "--access-key-secret",
        type=str,
        help="[DEPRECATED] AlibabaCloud Access Key Secret (default: from env ACCESS_KEY_SECRET). Use --access-key-file or environment variables instead."
    )
    parser.add_argument(
        "--access-key-file",
        type=str,
        help="Path to JSON file containing access credentials: {'access_key_id': '...', 'access_key_secret': '...'}"
    )
    parser.add_argument(
        "--kubeconfig-mode",
        type=str,
        choices=["ACK_PUBLIC", "ACK_PRIVATE", "INCLUSTER", "LOCAL"],
        help="Mode to obtain kubeconfig for ACK clusters (default: from env KUBECONFIG_MODE)"
    )
    parser.add_argument(
        "--kubeconfig-path",
        type=str,
        help="Path to local kubeconfig file when KUBECONFIG_MODE is LOCAL (default: from env KUBECONFIG_PATH)"
    )
    parser.add_argument(
        "--prometheus-endpoint-mode",
        type=str,
        choices=["ARMS_PUBLIC", "ARMS_PRIVATE", "LOCAL"],
        help="Prometheus endpoint resolution mode: 'ARMS_PUBLIC' (use ARMS API to get public endpoint, default), 'ARMS_PRIVATE' (use ARMS API to get private endpoint), or 'LOCAL' (use static config/env vars) (default: from env PROMETHEUS_ENDPOINT_MODE or ARMS_PUBLIC)"
    )
    parser.add_argument(
        "--enable-execution-log",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Enable ExecutionLog in tool responses for detailed execution tracking (default: false)"
    )
    parser.add_argument(
        "--audit-config",
        "-c",
        type=str,
        help="Path to audit log configuration file (YAML format)"
    )
    parser.add_argument(
        "--allowed-origins",
        type=str,
        default=os.environ.get("ALLOWED_ORIGINS", ""),
        help="Comma-separated list of allowed origins for Origin header validation (env: ALLOWED_ORIGINS)"
    )
    parser.add_argument(
        "--allowed-hosts",
        type=str,
        default=os.environ.get("ALLOWED_HOSTS", ""),
        help="Comma-separated list of additional trusted Host authorities (env: ALLOWED_HOSTS)"
    )
    parser.add_argument(
        "--version",
        "-v",
        action="version",
        version="%(prog)s 1.0.0"
    )
    
    args = parser.parse_args()

    if args.access_key_secret or args.access_key_id:
        logger.warning(
            "DEPRECATED: --access-key-id and --access-key-secret CLI flags are deprecated. "
            "Use --access-key-file or environment variables (ACCESS_KEY_ID, ACCESS_KEY_SECRET) instead. "
            "CLI credentials are visible in process listings (ps aux)."
        )
    # NOTE: sys.argv reassignment does not hide credentials from /proc/PID/cmdline on Linux.
    sys.argv = [sys.argv[0]]

    access_key_id = os.getenv("ACCESS_KEY_ID")
    access_key_secret = os.getenv("ACCESS_KEY_SECRET")

    if args.access_key_file:
        try:
            fd = os.open(args.access_key_file, os.O_RDONLY)
            file_mode = os.fstat(fd).st_mode
            if file_mode & 0o077:
                logger.error(
                    f"Access key file {args.access_key_file} is group/world accessible. "
                    f"Please restrict permissions (e.g., chmod 600)."
                )
                os.close(fd)
                sys.exit(1)
            with os.fdopen(fd, 'r') as f:
                creds = json.load(f)
            if not isinstance(creds, dict):
                logger.error(f"Access key file {args.access_key_file} must contain a JSON object")
                sys.exit(1)
            file_ak = creds.get("access_key_id")
            file_sk = creds.get("access_key_secret")
            if file_ak is not None and not isinstance(file_ak, str):
                logger.error(f"Access key file {args.access_key_file}: 'access_key_id' must be a string")
                sys.exit(1)
            if file_sk is not None and not isinstance(file_sk, str):
                logger.error(f"Access key file {args.access_key_file}: 'access_key_secret' must be a string")
                sys.exit(1)
            access_key_id = access_key_id or file_ak
            access_key_secret = access_key_secret or file_sk
            if not file_ak and not file_sk:
                logger.error(
                    f"Access key file {args.access_key_file} does not contain "
                    f"'access_key_id' or 'access_key_secret'"
                )
                sys.exit(1)
        except (OSError, json.JSONDecodeError) as e:
            logger.error(f"Failed to read access key file {args.access_key_file}: {e}")
            sys.exit(1)

    access_key_id = access_key_id or args.access_key_id
    access_key_secret = access_key_secret or args.access_key_secret

    if args.port < 1 or args.port > 65535:
        logger.error(f"Invalid port: {args.port}. Must be between 1 and 65535.")
        sys.exit(1)

    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.getenv(name, str(default)))
        except ValueError:
            logger.warning(f"{name} is not a valid integer, using default of {default}")
            return default

    kubectl_timeout = _env_int("KUBECTL_TIMEOUT", 30)
    if kubectl_timeout < 5:
        logger.warning(f"KUBECTL_TIMEOUT={kubectl_timeout} is too low, using minimum value of 5")
        kubectl_timeout = 5

    cache_ttl = _env_int("CACHE_TTL", 300)
    if cache_ttl < 60:
        logger.warning(f"CACHE_TTL={cache_ttl} is too low, using minimum value of 60")
        cache_ttl = 60

    cache_max_size = _env_int("CACHE_MAX_SIZE", 1000)
    if cache_max_size < 1:
        logger.warning(f"CACHE_MAX_SIZE={cache_max_size} is too low, using minimum value of 1")
        cache_max_size = 1
    
    # Configure logging
    logger.remove()
    logger.add(sys.stderr, level=os.getenv('FASTMCP_LOG_LEVEL', 'INFO'))
    
    # 构建完整的配置字典，优先级：命令行参数 > 环境变量 > 默认值
    settings_dict = {
        # 基本配置
        "allow_write": args.allow_write,
        "transport": args.transport,
        "host": args.host,
        "port": args.port,
        
        # ExecutionLog 配置
        "enable_execution_log": args.enable_execution_log or os.getenv("ENABLE_EXECUTION_LOG", "false").lower() == "true",
        
        # 阿里云认证配置
        "region_id": args.region or os.getenv("REGION_ID", "cn-hangzhou"),
        "access_key_id": access_key_id,
        "access_key_secret": access_key_secret,

        # 审计日志配置
        "audit_config_path": args.audit_config,
        "audit_config_dict": None,
        
        # 额外的环境配置
        "cache_ttl": cache_ttl,
        "cache_max_size": cache_max_size,
        "fastmcp_log_level": os.getenv("FASTMCP_LOG_LEVEL", "INFO"),
        "development": os.getenv("DEVELOPMENT", "false").lower() == "true",
        
        # 超时配置
        "diagnose_timeout": _env_int("DIAGNOSE_TIMEOUT", 600),  # 诊断超时时间（秒）
        "diagnose_poll_interval": _env_int("DIAGNOSE_POLL_INTERVAL", 15),  # 诊断轮询间隔（秒）
        "kubectl_timeout": kubectl_timeout,  # kubectl命令超时（秒）
        "api_timeout": _env_int("API_TIMEOUT", 60),  # API调用超时（秒）
        
        # 兼容性配置
        "access_secret_key": access_key_secret,  # 兼容旧字段名
        "original_settings": Configs({k: v for k, v in vars(args).items() if k not in ("access_key_id", "access_key_secret")}),

        # ACK kubectl 配置
        "kubeconfig_mode": args.kubeconfig_mode or os.getenv("KUBECONFIG_MODE", "ACK_PUBLIC"),
        "kubeconfig_path": args.kubeconfig_path or os.getenv("KUBECONFIG_PATH", "~/.kube/config"),
        
        # Prometheus 配置
        "prometheus_endpoint_mode": args.prometheus_endpoint_mode or os.getenv("PROMETHEUS_ENDPOINT_MODE", "ARMS_PUBLIC"),
}

    if args.transport in ("http", "sse") and args.host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            f"Binding to non-loopback address {args.host} without authentication configured. "
            "Use an authenticated reverse proxy and configure trusted Hosts and Origins."
        )

    # 验证必要的配置
    if not settings_dict.get("access_key_id"):
        logger.warning("⚠️  未配置ACCESS_KEY_ID，部分功能可能无法使用")
    if not settings_dict.get("access_key_secret"):
        logger.warning("⚠️  未配置ACCESS_KEY_SECRET，部分功能可能无法使用")

    # Log startup info with configuration
    mode_info = []
    if not args.allow_write:
        mode_info.append("read-only mode")
    if args.audit_config:
        mode_info.append("audit log enabled")

    mode_str = " in " + ", ".join(mode_info) if mode_info else ""
    logger.info(f"Starting AlibabaCloud Container Service Main MCP Server{mode_str}")
    logger.info(f"Region: {settings_dict['region_id']}")

    # 记录敏感信息（隐藏部分内容）
    if settings_dict.get('access_key_id'):
        logger.info(f"Access Key ID: {settings_dict['access_key_id'][:8]}***")

    try:
        # Create the main MCP server with proxy mounts
        main_server = create_main_server(
            settings_dict=settings_dict,
            transport=args.transport,
            host=args.host,
            port=args.port,
        )

        # Run server with specified transport
        logger.info(f"Starting main server with {args.transport} transport...")
        if args.transport == "stdio":
            logger.info("Starting stdio server...")
            main_server.run()
        elif args.transport in ("http", "sse"):
            security = TransportSecuritySettings(
                bind_host=args.host,
                allowed_hosts=[value.strip() for value in args.allowed_hosts.split(",") if value.strip()],
                allowed_origins=[value.strip() for value in args.allowed_origins.split(",") if value.strip()],
            )
            logger.info(
                "HTTP header validation enabled (Host: {}; Origin: {})",
                "default plus configured entries" if security.allowed_hosts else "bind-based default",
                "configured allowlist" if security.allowed_origins else "bind-based default",
            )
            logger.info(f"Server will be available at http://{args.host}:{args.port}")
            main_server.run(
                transport=args.transport,
                host=args.host,
                port=args.port,
                middleware=[Middleware(TransportSecurityMiddleware, settings=security)],
            )

    except KeyboardInterrupt:
        logger.info("Received shutdown signal...")
        sys.exit(0)
    except Exception as e:
        logger.error(f"Main server error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
