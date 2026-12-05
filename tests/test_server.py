import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import server


class KubectlTests(unittest.TestCase):
    def test_context_is_explicit_and_never_switches_shared_config(self):
        with patch.object(server, "_run_kubectl", return_value="ok") as run:
            server.k8s_get_resources("deployments.apps", namespace="prod", context="arn:aws:eks:cluster/example")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["get", "deployments.apps", "--namespace", "prod", "-o", "wide"])
        self.assertEqual(kwargs["context"], "arn:aws:eks:cluster/example")

    def test_context_passed_as_single_argument(self):
        def fake_run(cmd, **kwargs):
            self.assertEqual(cmd, ["kubectl", "--context=-other", "get", "pods"])
            kwargs["stdout"].write(b"ok")
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(server.subprocess, "run", side_effect=fake_run):
            self.assertEqual(server._run_kubectl(["get", "pods"], context="-other"), "ok")

    def test_kubectl_failure_timeout_and_truncation(self):
        def failed(cmd, **kwargs):
            kwargs["stderr"].write(b"forbidden")
            return subprocess.CompletedProcess(cmd, 1)

        with patch.object(server.subprocess, "run", side_effect=failed):
            with self.assertRaisesRegex(RuntimeError, "forbidden"):
                server._run_kubectl(["get", "pods"])
        with patch.object(server.subprocess, "run", side_effect=subprocess.TimeoutExpired("kubectl", 1)):
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                server._run_kubectl(["get", "pods"], timeout=1)

        def large_output(cmd, **kwargs):
            kwargs["stdout"].write(b"x" * (server._MAX_OUTPUT_BYTES + 1))
            return subprocess.CompletedProcess(cmd, 0)

        with patch.object(server.subprocess, "run", side_effect=large_output):
            result = server._run_kubectl(["get", "pods"])
        self.assertTrue(result.endswith("[stdout truncated at 1000000 bytes]"))

    def test_auth_denial_is_not_a_command_error(self):
        def denied(cmd, **kwargs):
            kwargs["stdout"].write(b"no\n")
            return subprocess.CompletedProcess(cmd, 1)

        with patch.object(server.subprocess, "run", side_effect=denied):
            self.assertEqual(server.k8s_can_i("get", "pods"), "no")
            with self.assertRaises(RuntimeError):
                server._run_kubectl(["get", "pods"])

    def test_invalid_inputs_are_rejected_before_kubectl(self):
        with patch.object(server, "_run_kubectl") as run:
            with self.assertRaises(ValueError):
                server.k8s_get_resources("pods", namespace="default", all_namespaces=True)
            with self.assertRaises(ValueError):
                server.k8s_get_resources("--help")
            with self.assertRaises(ValueError):
                server.k8s_get_pod_logs("pod", tail_lines=5001)
            with self.assertRaises(ValueError):
                server.k8s_top("nodes", namespace="default")
            run.assert_not_called()

    def test_log_options_and_keyword_analysis(self):
        with patch.object(server, "_run_kubectl", return_value="INFO ready\nERROR boom\nwarning retry") as run:
            summary = json.loads(server.k8s_analyze_pod_logs(
                "web-1", container="app", previous=True, since_seconds=60, context="prod"
            ))
        self.assertEqual((summary["lines_examined"], summary["error_lines"], summary["warning_lines"]), (3, 1, 1))
        args, kwargs = run.call_args
        self.assertIn("--previous", args[0])
        self.assertIn("--since=60s", args[0])
        self.assertIn("--limit-bytes=1000000", args[0])
        self.assertEqual(kwargs["context"], "prod")

    def test_write_and_exec_require_explicit_opt_in(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(server, "_run_kubectl") as run:
            for operation in (
                lambda: server.k8s_apply_manifest("kind: Pod"),
                lambda: server.k8s_scale_deployment("app", 1),
                lambda: server.k8s_scale_resource("statefulset", "app", 1),
                lambda: server.k8s_rollout_restart("app"),
                lambda: server.k8s_restart_workload("daemonset", "app"),
                lambda: server.k8s_rollout_undo("deployment", "app"),
                lambda: server.k8s_exec_pod("app", ["id"]),
            ):
                with self.assertRaises(PermissionError):
                    operation()
            run.assert_not_called()

    def test_exec_passes_argv_without_shell_interpretation(self):
        with patch.dict(os.environ, {"KUBE_MCP_ENABLE_WRITE": "true"}), \
                patch.object(server, "_run_kubectl", return_value="ok") as run:
            server.k8s_exec_pod("web", ["printf", "%s", "$(whoami)", ""], container="app", context="prod")
        args, kwargs = run.call_args
        self.assertEqual(args[0], [
            "exec", "web", "--namespace", "default", "--container", "app",
            "--", "printf", "%s", "$(whoami)", "",
        ])
        self.assertEqual(kwargs["context"], "prod")

    def test_apply_dry_run_and_scaling_validation(self):
        with patch.dict(os.environ, {"KUBE_MCP_ENABLE_WRITE": "true"}), \
                patch.object(server, "_run_kubectl", return_value="ok") as run:
            server.k8s_apply_manifest("kind: Pod", dry_run=True, context="test")
            self.assertIn("--dry-run=server", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["stdin"], "kind: Pod")
            run.reset_mock()
            with self.assertRaises(ValueError):
                server.k8s_scale_deployment("app", -1)
            run.assert_not_called()
            server.k8s_scale_resource("statefulset", "app", 2, context="test")
            self.assertIn("statefulset/app", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs["context"], "test")

    def test_mcp_discovery_has_no_delete_tool_and_marks_mutations(self):
        tools = asyncio.run(server.mcp.list_tools())
        by_name = {tool.name: tool for tool in tools}
        self.assertFalse(any("delete" in name for name in by_name))
        self.assertTrue(by_name["k8s_get_resources"].annotations.readOnlyHint)
        self.assertFalse(by_name["k8s_exec_pod"].annotations.readOnlyHint)
        self.assertTrue(by_name["k8s_exec_pod"].annotations.destructiveHint)


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_discovery_read_and_denied_write(self):
        with tempfile.TemporaryDirectory() as directory:
            kubeconfig = Path(directory) / "config"
            kubeconfig.write_text(
                json.dumps({
                    "apiVersion": "v1", "kind": "Config",
                    "clusters": [{"name": "local", "cluster": {"server": "https://127.0.0.1:1"}}],
                    "users": [{"name": "local", "user": {}}],
                    "contexts": [{"name": "test-context", "context": {"cluster": "local", "user": "local"}}],
                    "current-context": "test-context",
                }),
                encoding="utf-8",
            )
            env = dict(os.environ, KUBECONFIG=str(kubeconfig))
            env.pop("KUBE_MCP_ENABLE_WRITE", None)
            params = StdioServerParameters(
                command=sys.executable,
                args=[str(Path(server.__file__).resolve())],
                env=env,
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertIn("k8s_get_resources", {tool.name for tool in tools.tools})
                    result = await session.call_tool("k8s_get_current_context", {})
                    self.assertFalse(result.isError)
                    self.assertEqual(result.content[0].text, "test-context")
                    denied = await session.call_tool("k8s_exec_pod", {"pod_name": "pod", "command": ["id"]})
                    self.assertTrue(denied.isError)
                    self.assertIn("disabled", denied.content[0].text)


if __name__ == "__main__":
    unittest.main()
