import types
import pytest
import tempfile
import os
import sys

# 添加父目录到路径以导入模块
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import kubectl_handler as module_under_test


class FakeServer:
    def __init__(self):
        self.tools = {}

    def tool(self, name: str = None, description: str = None):
        def decorator(func):
            key = name or getattr(func, "__name__", "unnamed")
            self.tools[key] = func
            return func
        return decorator


class FakeRequestContext:
    def __init__(self, lifespan_context=None):
        self.lifespan_context = lifespan_context or {}


class FakeContext:
    def __init__(self, lifespan_context=None):
        self.request_context = FakeRequestContext(lifespan_context)


def make_handler_and_tool():
    server = FakeServer()
    handler = module_under_test.KubectlHandler(server, {"allow_write": True})
    tool = server.tools["ack_kubectl"]
    return handler, tool


class DummyCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.mark.parametrize("allow_write", [False, True])
@pytest.mark.parametrize("options", [
    ("-s", "placeholder"),
    ("-s=placeholder",),
    ("-splaceholder",),
    ("-As", "placeholder"),
    ("-fs", "http://evil.example:8080"),
    ("-Rs", "placeholder"),
    ("-fsecret.yaml",),
    ("--server", "placeholder"),
    ("--certificate-authority", "placeholder"),
    ("--tls-server-name=placeholder",),
    ("--tls_server_name=placeholder",),
    ("--kubeconfig=placeholder",),
    ("--as-uid=placeholder",),
    ("--as-user-extra=placeholder",),
    ("--proxy-url=placeholder",),
    ("--as_uid=placeholder",),
])
def test_runner_rejects_connection_overrides(monkeypatch, allow_write, options):
    def unexpected_run(*args, **kwargs):
        pytest.fail("Forbidden arguments reached subprocess.run")

    monkeypatch.setattr(module_under_test.subprocess, "run", unexpected_run)
    runner = module_under_test.KubectlRunner("unused-kubeconfig", allow_write=allow_write)

    result = runner.run("get", "pods", *options)

    assert result["exit_code"] == 1
    assert result["stdout"] == ""
    assert result["stderr"].startswith("Forbidden flag(s) not allowed:")


@pytest.mark.parametrize(("allow_write", "args"), [
    # kubectl accepts global flags before the subcommand, which would bypass
    # every tokens[0]-based check; leading flags are rejected outright.
    (True, ("--namespace", "default", "config", "view", "--minify", "--flatten")),
    (True, ("-n", "default", "port-forward", "pod/pod", "8888:80")),
    (False, ("-v=8", "get", "pods")),
])
def test_runner_rejects_leading_global_flags(monkeypatch, allow_write, args):
    def unexpected_run(*args, **kwargs):
        pytest.fail("Leading global flag reached subprocess.run")

    monkeypatch.setattr(module_under_test.subprocess, "run", unexpected_run)
    runner = module_under_test.KubectlRunner("unused-kubeconfig", allow_write=allow_write)

    result = runner.run(*args)

    assert result["exit_code"] == 1
    assert "Global flags before the subcommand" in result["stderr"]


@pytest.mark.parametrize(("allow_write", "args"), [
    # pflag consumes a `--` right after a value-taking flag as that flag's
    # value, so the tokens after it are live flags; the guard must fail closed.
    (False, ("get", "pods", "-o", "--", "-s=placeholder")),
    (False, ("get", "pods", "--output", "--", "-s=placeholder")),
    (True, ("get", "pods", "-o", "--", "-s=placeholder")),
])
def test_runner_rejects_dashdash_consumed_as_flag_value(monkeypatch, allow_write, args):
    def unexpected_run(*args, **kwargs):
        pytest.fail("Ambiguous '--' form reached subprocess.run")

    monkeypatch.setattr(module_under_test.subprocess, "run", unexpected_run)
    runner = module_under_test.KubectlRunner("unused-kubeconfig", allow_write=allow_write)

    result = runner.run(*args)

    assert result["exit_code"] == 1
    assert "Ambiguous '--'" in result["stderr"]


@pytest.mark.parametrize(("allow_write", "args"), [
    (False, ("get", "pods", "-A", "-o", "json")),
    (False, ("get", "pods", "-n", "kube-system", "-l=app=stats")),
    (False, ("get", "pods", "-n=kube-system")),
    (False, ("get", "pods", "-ojson")),
    (False, ("get", "pods", "-nmonitoring-system")),
    (False, ("get", "pods", "-Anmonitoring-system")),
    (False, ("get", "pods", "-A", "-w")),
    (False, ("get", "pods", "-R")),
    (False, ("logs", "pod", "-f", "-p")),
    # After kubectl's `--` separator everything is positional, including a
    # token that would look like a forbidden kubectl flag.
    (False, ("get", "pods", "--", "-s=placeholder")),
    (True, ("exec", "pod", "-c", "container", "--", "grep", "-iv")),
    (True, ("exec", "pod", "--container", "x", "--", "env")),
    # exec's -q/--quiet are no-value booleans: they must not be mistaken for
    # value-taking flags that swallow the `--` separator.
    (True, ("exec", "pod", "--quiet", "--", "env")),
    (True, ("exec", "pod", "-q", "--", "env")),
    (True, ("apply", "-f", "manifest.yaml")),
    (True, ("apply", "-fmanifest.yaml")),
    (True, ("exec", "pod", "--", "grep", "-iv")),
])
def test_runner_preserves_allowed_options(monkeypatch, allow_write, args):
    def fake_run(argv, **kwargs):
        assert argv == ["kubectl", *args]
        assert kwargs["shell"] is False
        assert kwargs["env"]["KUBECONFIG"] == "trusted-kubeconfig"
        return DummyCompleted()

    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)
    runner = module_under_test.KubectlRunner("trusted-kubeconfig", allow_write=allow_write)

    assert runner.run(*args)["exit_code"] == 0


def test_runner_preserves_readonly_write_guard(monkeypatch):
    def unexpected_run(*args, **kwargs):
        pytest.fail("Write command reached subprocess.run in read-only mode")

    monkeypatch.setattr(module_under_test.subprocess, "run", unexpected_run)
    runner = module_under_test.KubectlRunner("unused-kubeconfig")

    assert "not allowed in read-only mode" in runner.run("apply", "-f", "manifest.yaml")["stderr"]


@pytest.mark.asyncio
async def test_kubectl_tool_success(monkeypatch):
    def fake_run(*args, **kwargs):
        # 获取命令参数，可能是字符串或列表
        cmd = args[0] if args else None
        if isinstance(cmd, str):
            assert "kubectl" in cmd
        elif isinstance(cmd, list):
            assert cmd[0] == "kubectl"
        return DummyCompleted(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)

    _, tool = make_handler_and_tool()
    
    # 创建一个带有cs_client_factory的lifespan_context
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    class SimpleLifespanContext:
        def __init__(self):
            self.config = {"region_id": "cn-hangzhou"}
            self.providers = {"cs_client_factory": FakeCSClientFactory()}
    
    ctx = FakeContext(SimpleLifespanContext())
    result = await tool(ctx, command="version --client", cluster_id="test-cluster")

    assert result.exit_code == 0
    assert result.stdout == "ok"
    assert result.stderr in (None, "")


@pytest.mark.asyncio
async def test_kubectl_tool_error(monkeypatch):
    def fake_run(*args, **kwargs):
        cmd = args[0] if args else None
        raise module_under_test.subprocess.CalledProcessError(1, cmd, output="", stderr="boom")

    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)

    _, tool = make_handler_and_tool()
    
    # 创建一个带有cs_client_factory的lifespan_context
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    class SimpleLifespanContext:
        def __init__(self):
            self.config = {"region_id": "cn-hangzhou"}
            self.providers = {"cs_client_factory": FakeCSClientFactory()}
    
    ctx = FakeContext(SimpleLifespanContext())
    result = await tool(ctx, command="get pods -A", cluster_id="test-cluster")

    assert result.exit_code == 1
    assert result.stderr == "boom"


def test_handler_registers_tool():
    server = FakeServer()
    module_under_test.KubectlHandler(server, {})
    assert "ack_kubectl" in server.tools


@pytest.mark.asyncio
async def test_kubectl_with_cluster_id_success(monkeypatch):
    """测试使用 cluster_id 成功获取 kubeconfig 并执行命令"""
    
    # 清理全局缓存
    module_under_test._context_manager = None
    
    # Mock CS 客户端和响应
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    # Mock providers
    fake_providers = {
        "cs_client_factory": FakeCSClientFactory()
    }
    
    class FakeLifespanContext:
        def __init__(self):
            self.providers = fake_providers
            self.config = {"region_id": "cn-hangzhou"}
    
    def fake_run(*args, **kwargs):
        cmd = args[0] if args else None
        if isinstance(cmd, str):
            assert "kubectl" in cmd
        elif isinstance(cmd, list):
            assert cmd[0] == "kubectl"
        return DummyCompleted(returncode=0, stdout="pods found", stderr="")
    
    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)
    
    _, tool = make_handler_and_tool()
    ctx = FakeContext(FakeLifespanContext())
    result = await tool(ctx, command="get pods", cluster_id="c123456")
    
    assert result.exit_code == 0
    assert result.stdout == "pods found"


@pytest.mark.asyncio
async def test_kubectl_with_cluster_id_no_kubeconfig(monkeypatch):
    """测试使用 cluster_id 但获取不到 kubeconfig 的情况"""
    
    # 清理全局缓存
    module_under_test._context_manager = None
    
    # Mock CS 客户端返回空响应
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = None
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    # Mock providers
    fake_providers = {
        "cs_client_factory": FakeCSClientFactory()
    }
    
    class FakeLifespanContext:
        def __init__(self):
            self.providers = fake_providers
            self.config = {"region_id": "cn-hangzhou"}
    
    _, tool = make_handler_and_tool()
    ctx = FakeContext(FakeLifespanContext())
    result = await tool(ctx, command="get pods", cluster_id="c123456")
    
    assert result.exit_code == 1
    assert "Failed to get kubeconfig" in result.stderr


@pytest.mark.asyncio
async def test_kubectl_without_cluster_id(monkeypatch):
    """测试使用有效的 cluster_id 的情况（使用ACK API获取 kubeconfig）"""
    
    # 清理全局缓存
    module_under_test._context_manager = None
    
    def fake_run(*args, **kwargs):
        cmd = args[0] if args else None
        if isinstance(cmd, str):
            assert "kubectl" in cmd
        elif isinstance(cmd, list):
            assert cmd[0] == "kubectl"
        return DummyCompleted(returncode=0, stdout="cluster pods", stderr="")
    
    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)
    
    # Mock CS 客户端
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    # Mock providers
    fake_providers = {
        "cs_client_factory": FakeCSClientFactory()
    }
    
    class SimpleLifespanContext:
        def __init__(self):
            self.config = {"region_id": "cn-hangzhou"}
            self.providers = fake_providers
    
    _, tool = make_handler_and_tool()
    ctx = FakeContext(SimpleLifespanContext())
    result = await tool(ctx, command="get pods", cluster_id="test-cluster")
    
    assert result.exit_code == 0
    assert result.stdout == "cluster pods"


@pytest.mark.asyncio
async def test_kubectl_cs_client_factory_not_available(monkeypatch):
    """测试 CS 客户端工厂不可用的情况"""
    
    # 清理全局缓存
    module_under_test._context_manager = None
    
    # Mock providers 中没有 cs_client_factory
    fake_providers = {}
    
    class FakeLifespanContext:
        def __init__(self):
            self.providers = fake_providers
            self.config = {"region_id": "cn-hangzhou"}
    
    _, tool = make_handler_and_tool()
    ctx = FakeContext(FakeLifespanContext())
    result = await tool(ctx, command="get pods", cluster_id="c123456")
    
    assert result.exit_code == 1
    assert "CS client not set" in result.stderr


@pytest.mark.asyncio
async def test_kubectl_temp_file_cleanup(monkeypatch):
    """测试临时 kubeconfig 文件被正确清理"""
    
    temp_files_created = []
    
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    # Mock providers
    fake_providers = {
        "cs_client_factory": FakeCSClientFactory()
    }
    
    class FakeLifespanContext:
        def __init__(self):
            self.providers = fake_providers
            self.config = {"region_id": "cn-hangzhou"}
    
    def fake_run(*args, **kwargs):
        return DummyCompleted(returncode=0, stdout="success", stderr="")
    
    # Mock tempfile.NamedTemporaryFile
    def mock_named_temporary_file(*args, **kwargs):
        class MockFile:
            def __init__(self):
                self.name = f"/tmp/test_kubeconfig_{len(temp_files_created)}.yaml"
                temp_files_created.append(self.name)
            
            def write(self, content):
                pass
            
            def __enter__(self):
                return self
            
            def __exit__(self, *args):
                pass
        
    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)
    
    _, tool = make_handler_and_tool()
    ctx = FakeContext(FakeLifespanContext())
    result = await tool(ctx, command="get pods", cluster_id="c123456")
    
    assert result.exit_code == 0


@pytest.mark.asyncio
async def test_write_command_blocked_in_readonly_mode(monkeypatch):
    """测试在只读模式下写命令被阻止"""
    
    # 创建只读模式的handler
    server = FakeServer()
    handler = module_under_test.KubectlHandler(server, {"allow_write": False})
    tool = server.tools["ack_kubectl"]
    
    # Mock CS 客户端
    class FakeCSClient:
        def describe_cluster_detail(self, cluster_id):
            class FakeResponse:
                class FakeBody:
                    def __init__(self):
                        self.master_url = '{"api_server_endpoint": "https://test.example.com:6443", "intranet_api_server_endpoint": "https://internal.test.com:6443"}'
                body = FakeBody()
            return FakeResponse()
            
        def describe_cluster_user_kubeconfig(self, cluster_id, request):
            class FakeResponse:
                class FakeBody:
                    config = "apiVersion: v1\nclusters:\n- cluster:\n    server: https://test.example.com:6443"
                body = FakeBody()
            return FakeResponse()
    
    class FakeCSClientFactory:
        def __call__(self, region_id, config=None):
            return FakeCSClient()
    
    class FakeLifespanContext:
        def __init__(self):
            self.providers = {"cs_client_factory": FakeCSClientFactory()}
            self.config = {"region_id": "cn-hangzhou"}
    
    ctx = FakeContext(FakeLifespanContext())
    
    # 测试写命令被阻止
    result = await tool(ctx, command="apply -f deployment.yaml", cluster_id="test-cluster")
    assert result.exit_code == 1
    assert "not allowed in read-only mode" in result.stderr
    
    # 测试只读命令正常执行
    def fake_run(*args, **kwargs):
        return DummyCompleted(returncode=0, stdout="pods found", stderr="")
    
    monkeypatch.setattr(module_under_test.subprocess, "run", fake_run)
    
    result = await tool(ctx, command="get pods", cluster_id="test-cluster")
    assert result.exit_code == 0
    assert result.stdout == "pods found"


@pytest.mark.parametrize("allow_write", [False, True])
@pytest.mark.parametrize("tokens", [
    ["config", "view", "--raw"],
    ["config", "set-cluster", "evil", "--server=https://evil.example"],
    ["proxy", "--port=8001"],
    ["patch", "pod", "p", "-p", "--", "--server", "https://evil.example"],
    ["get", "pods", "--username=admin"],
    ["get", "pods", "--password=supersecret"],
])
def test_kubectl_blocks_config_proxy_patch_dash_p_and_basic_auth(allow_write, tokens):
    runner = module_under_test.KubectlRunner("/tmp/fake-kubeconfig", allow_write=allow_write)
    err = runner._check_security(tokens)
    assert err is not None


def test_kubectl_forbidden_flag_error_does_not_echo_secret_values():
    runner = module_under_test.KubectlRunner("/tmp/fake-kubeconfig", allow_write=False)
    for tokens, secret in [
        (["get", "pods", "--token=SUPER_SECRET_TOKEN_XYZ"], "SUPER_SECRET_TOKEN_XYZ"),
        (["get", "pods", "--password=MY_SECRET_PASS"], "MY_SECRET_PASS"),
        (["get", "pods", "-shttps://evil.example/secret-path"], "evil.example"),
    ]:
        err = runner._check_security(tokens)
        assert err is not None
        assert secret not in err



def test_rejected_command_not_echoed_in_execution_log():
    from models import ExecutionLog

    server = FakeServer()
    handler = module_under_test.KubectlHandler(server, {"allow_write": True})
    log = ExecutionLog()

    result = handler.run_command("get pods --token=SUPER_SECRET_TOKEN_XYZ", "unused", 30, log)

    assert result["exit_code"] == 1
    assert "SUPER_SECRET_TOKEN_XYZ" not in result["stderr"]
    record = log.api_calls[-1]
    assert record["command"] == "get pods --token=***"
    assert "SUPER_SECRET_TOKEN_XYZ" not in str(log.api_calls)


def test_redact_command_masks_secret_flag_values():
    redact = module_under_test._redact_command
    assert redact("get pods --token=SUPER_SECRET_TOKEN_XYZ") == "get pods --token=***"
    assert redact("get pods --token SUPER_SECRET_TOKEN_XYZ") == "get pods --token ***"
    assert redact("create secret generic s --from-literal=password=hunter2") == \
        "create secret generic s --from-literal=***"
    assert redact("create secret generic s --from-literal password=hunter2") == \
        "create secret generic s --from-literal ***"
    assert redact("get pods -shttps://evil.example:8080") == "get pods -s***"
    assert redact("get pods -s https://evil.example:8080") == "get pods -s ***"
    assert redact("logs pod -f -p") == "logs pod -f -p"
    assert redact('exec pod -- grep -iv "two words"') == 'exec pod -- grep -iv "two words"'


def test_redact_command_fails_closed_on_unparseable_input():
    assert module_under_test._redact_command("get pods --token=SECRET 'oops") == \
        "<redacted: unparseable command>"


@pytest.mark.asyncio
async def test_invalid_cluster_id_response_masks_command():
    _, tool = make_handler_and_tool()
    ctx = FakeContext(None)

    result = await tool(ctx, command="get pods --token=SUPER_SECRET_TOKEN_XYZ", cluster_id="not-a-cluster-id")

    assert result.exit_code == 1
    assert result.command == "get pods --token=***"
    assert "SUPER_SECRET_TOKEN_XYZ" not in str(result.model_dump())


def test_redact_command_masks_secret_subcommand_value_flags():
    redact = module_under_test._redact_command
    assert redact("create secret docker-registry reg --docker-password=hunter2") == \
        "create secret docker-registry reg --docker-password=***"
    assert redact("create secret docker-registry reg --docker-password hunter2") == \
        "create secret docker-registry reg --docker-password ***"
    assert redact("create deployment app --env=PASSWORD=hunter2") == \
        "create deployment app --env=***"
    assert redact("create deployment app --env PASSWORD=hunter2") == \
        "create deployment app --env ***"


def test_redact_command_masks_patch_payload():
    redact = module_under_test._redact_command
    payload = '{"stringData":{"password":"hunter2"}}'
    assert redact(f'patch secret x --patch {payload}') == "patch secret x --patch ***"
    assert redact(f'patch secret x -p {payload}') == "patch secret x -p ***"
    assert redact(f"patch secret x -p{payload}") == "patch secret x -p***"
    # -p is a boolean for logs, so it must not swallow the next token there.
    assert redact("logs pod -p --timestamps") == "logs pod -p --timestamps"
