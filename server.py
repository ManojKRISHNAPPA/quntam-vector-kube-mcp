from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

mcp = FastMCP("kubernetes-tools")

_SAFE_NAME_RE = re.compile(r"^[a-z0-9]([-.a-z0-9]*[a-z0-9])?$")
_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
_MAX_OUTPUT_BYTES = 1_000_000


def _validate_name(value: str, field_name: str) -> str:
    value = value.strip()
    if not value or len(value) > 253 or not _SAFE_NAME_RE.fullmatch(value):
        raise ValueError(f"Invalid {field_name}: use lowercase letters, numbers, '-' or '.'.")
    return value


def _validate_kind(value: str) -> str:
    return _validate_name(value.lower(), "resource_type")


def _validate_context(context: str) -> str:
    if len(context) > 1024 or any(ord(char) < 32 or ord(char) == 127 for char in context):
        raise ValueError("Invalid context.")
    return context


def _bounded_int(value: int, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}.")
    return value


def _require_write() -> None:
    if os.environ.get("KUBE_MCP_ENABLE_WRITE", "").lower() != "true":
        raise PermissionError("Write and exec tools are disabled. Set KUBE_MCP_ENABLE_WRITE=true to enable them.")


def _run_kubectl(
    args: list[str], stdin: str | None = None, timeout: int = 60, context: str = "",
    allow_auth_denial: bool = False,
) -> str:
    cmd = ["kubectl"]
    if context:
        cmd.append(f"--context={_validate_context(context)}")
    cmd.extend(args)
    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        try:
            result = subprocess.run(
                cmd, input=stdin.encode() if stdin is not None else None,
                stdout=stdout_file, stderr=stderr_file, timeout=timeout, check=False,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("kubectl was not found. Install kubectl and configure kubeconfig.") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"kubectl timed out after {timeout} seconds.") from exc
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout_bytes = stdout_file.read(_MAX_OUTPUT_BYTES + 1)
        stderr_bytes = stderr_file.read(_MAX_OUTPUT_BYTES + 1)
    stdout = stdout_bytes[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    stderr = stderr_bytes[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
    if len(stdout_bytes) > _MAX_OUTPUT_BYTES:
        stdout += "\n[stdout truncated at 1000000 bytes]"
    if len(stderr_bytes) > _MAX_OUTPUT_BYTES:
        stderr += "\n[stderr truncated at 1000000 bytes]"
    if result.returncode and not (allow_auth_denial and result.returncode == 1 and stdout == "no" and not stderr):
        raise RuntimeError(f"kubectl failed (exit {result.returncode}):\n{stderr or stdout or 'No output.'}")
    if stderr:
        return f"{stdout}\n\nkubectl stderr:\n{stderr}".strip()
    return stdout


def _namespace_args(namespace: str, all_namespaces: bool = False) -> list[str]:
    if all_namespaces:
        if namespace:
            raise ValueError("Specify either namespace or all_namespaces, not both.")
        return ["--all-namespaces"]
    return ["--namespace", _validate_name(namespace, "namespace")] if namespace else []


def _selector_args(label_selector: str, field_selector: str) -> list[str]:
    args = []
    for flag, value in (("--selector", label_selector), ("--field-selector", field_selector)):
        if value:
            if len(value) > 2048 or any(ord(c) < 32 for c in value):
                raise ValueError(f"Invalid {flag} value.")
            args.append(f"{flag}={value}")
    return args


def _output(value: str) -> str:
    if value not in ("wide", "yaml", "json", "name"):
        raise ValueError("output must be wide, yaml, json, or name.")
    return value


@mcp.tool(annotations=_READ)
def k8s_get_contexts() -> str:
    """List kubeconfig context names without exposing credentials."""
    return _run_kubectl(["config", "get-contexts", "-o", "name"])


@mcp.tool(annotations=_READ)
def k8s_get_current_context() -> str:
    """Get the default kubeconfig context; this server never changes it."""
    return _run_kubectl(["config", "current-context"])


@mcp.tool(annotations=_READ)
def k8s_cluster_info(context: str = "") -> str:
    """Get cluster control-plane and service endpoints for an optional context."""
    return _run_kubectl(["cluster-info"], context=context)


@mcp.tool(annotations=_READ)
def k8s_api_resources(context: str = "", api_group: str = "", namespaced: str = "") -> str:
    """Discover supported resource types, including custom resources. namespaced is true, false, or empty."""
    args = ["api-resources", "-o", "wide"]
    if api_group:
        args.append(f"--api-group={_validate_kind(api_group)}")
    if namespaced:
        if namespaced not in ("true", "false"):
            raise ValueError("namespaced must be true, false, or empty.")
        args.append(f"--namespaced={namespaced}")
    return _run_kubectl(args, context=context)


@mcp.tool(annotations=_READ)
def k8s_explain(resource: str, context: str = "") -> str:
    """Explain a resource or dotted field using the cluster's schema."""
    return _run_kubectl(["explain", _validate_kind(resource)], context=context)


@mcp.tool(annotations=_READ)
def k8s_can_i(verb: str, resource_type: str, namespace: str = "", context: str = "") -> str:
    """Check whether the current Kubernetes identity can perform an API verb."""
    verb = _validate_name(verb, "verb")
    resource = _validate_kind(resource_type)
    return _run_kubectl(
        ["auth", "can-i", verb, resource, *_namespace_args(namespace)],
        context=context, allow_auth_denial=True,
    )


@mcp.tool(annotations=_READ)
def k8s_list_namespaces(context: str = "") -> str:
    """List namespaces in the selected cluster."""
    return _run_kubectl(["get", "namespaces", "-o", "wide"], context=context)


@mcp.tool(annotations=_READ)
def k8s_list_nodes(context: str = "") -> str:
    """List nodes with status details."""
    return _run_kubectl(["get", "nodes", "-o", "wide"], context=context)


@mcp.tool(annotations=_READ)
def k8s_list_pods(namespace: str = "default", context: str = "") -> str:
    """List pods in a namespace."""
    return _run_kubectl(["get", "pods", *_namespace_args(namespace), "-o", "wide"], context=context)


@mcp.tool(annotations=_READ)
def k8s_get_resources(
    resource_type: str, name: str = "", namespace: str = "", all_namespaces: bool = False,
    output: str = "wide", label_selector: str = "", field_selector: str = "", context: str = "",
) -> str:
    """Get or list any discovered resource, including CRDs. Secret output may contain sensitive data."""
    args = ["get", _validate_kind(resource_type)]
    if name:
        if all_namespaces:
            raise ValueError("A named resource cannot be requested across all namespaces.")
        args.append(_validate_name(name, "name"))
    args.extend(_namespace_args(namespace, all_namespaces))
    args.extend(_selector_args(label_selector, field_selector))
    args.extend(["-o", _output(output)])
    return _run_kubectl(args, context=context)


@mcp.tool(annotations=_READ)
def k8s_describe_resource(resource_type: str, name: str, namespace: str = "default", context: str = "") -> str:
    """Describe a namespaced or cluster-scoped resource; use an empty namespace for cluster scope."""
    return _run_kubectl(
        ["describe", _validate_kind(resource_type), _validate_name(name, "name"), *_namespace_args(namespace)],
        context=context,
    )


@mcp.tool(annotations=_READ)
def k8s_get_events(
    namespace: str = "", all_namespaces: bool = False, field_selector: str = "", context: str = ""
) -> str:
    """List events ordered by creation time; filter by involvedObject.name using field_selector."""
    return _run_kubectl(
        ["get", "events", *_namespace_args(namespace, all_namespaces),
         *_selector_args("", field_selector), "--sort-by=.metadata.creationTimestamp"],
        context=context,
    )


def _logs(
    pod_name: str, namespace: str, tail_lines: int, container: str, previous: bool,
    since_seconds: int, timestamps: bool, context: str,
) -> str:
    args = ["logs", _validate_name(pod_name, "pod_name"), *_namespace_args(namespace),
            f"--tail={_bounded_int(tail_lines, 'tail_lines', 1, 5000)}", "--limit-bytes=1000000"]
    if container:
        args.extend(["--container", _validate_name(container, "container")])
    if previous:
        args.append("--previous")
    if since_seconds:
        args.append(f"--since={_bounded_int(since_seconds, 'since_seconds', 1, 604800)}s")
    if timestamps:
        args.append("--timestamps")
    return _run_kubectl(args, context=context)


@mcp.tool(annotations=_READ)
def k8s_get_pod_logs(
    pod_name: str, namespace: str = "default", tail_lines: int = 100, container: str = "",
    previous: bool = False, since_seconds: int = 0, timestamps: bool = False, context: str = "",
) -> str:
    """Fetch bounded pod logs, optionally from a specific or previous container instance."""
    return _logs(pod_name, namespace, tail_lines, container, previous, since_seconds, timestamps, context)


@mcp.tool(annotations=_READ)
def k8s_analyze_pod_logs(
    pod_name: str, namespace: str = "default", tail_lines: int = 1000, container: str = "",
    previous: bool = False, since_seconds: int = 0, context: str = "",
) -> str:
    """Summarize bounded logs by literal error/warning keywords; this is not root-cause analysis."""
    logs = _logs(pod_name, namespace, tail_lines, container, previous, since_seconds, True, context)
    lines = logs.splitlines()
    error_pattern = re.compile(r"\b(error|fatal|exception|panic)\b", re.IGNORECASE)
    warning_pattern = re.compile(r"\b(warn|warning)\b", re.IGNORECASE)
    errors = [line for line in lines if error_pattern.search(line)]
    warnings = [line for line in lines if warning_pattern.search(line)]
    return json.dumps({
        "lines_examined": len(lines), "error_lines": len(errors), "warning_lines": len(warnings),
        "error_examples": errors[:10], "warning_examples": warnings[:10],
        "note": "Keyword counts only; logs may be truncated and examples may contain sensitive data.",
    }, ensure_ascii=False)


@mcp.tool(annotations=_READ)
def k8s_top(resource_type: str, name: str = "", namespace: str = "", all_namespaces: bool = False, context: str = "") -> str:
    """Get current pod or node CPU/memory usage; requires metrics-server."""
    if resource_type not in ("pod", "pods", "node", "nodes"):
        raise ValueError("resource_type must be pod or node.")
    if resource_type in ("node", "nodes") and (namespace or all_namespaces):
        raise ValueError("Nodes are cluster-scoped.")
    args = ["top", resource_type]
    if name:
        if all_namespaces:
            raise ValueError("A named resource cannot be requested across all namespaces.")
        args.append(_validate_name(name, "name"))
    args.extend(_namespace_args(namespace, all_namespaces))
    return _run_kubectl(args, context=context)


@mcp.tool(annotations=_READ)
def k8s_rollout_status(resource_type: str, name: str, namespace: str = "default", context: str = "") -> str:
    """Get the current rollout status without waiting."""
    if resource_type not in ("deployment", "daemonset", "statefulset"):
        raise ValueError("resource_type must be deployment, daemonset, or statefulset.")
    return _run_kubectl(
        ["rollout", "status", f"{resource_type}/{_validate_name(name, 'name')}",
         *_namespace_args(namespace), "--watch=false"], context=context,
    )


@mcp.tool(annotations=_READ)
def k8s_rollout_history(resource_type: str, name: str, namespace: str = "default", context: str = "") -> str:
    """Get rollout revision history for a deployment, daemonset, or statefulset."""
    if resource_type not in ("deployment", "daemonset", "statefulset"):
        raise ValueError("resource_type must be deployment, daemonset, or statefulset.")
    return _run_kubectl(
        ["rollout", "history", f"{resource_type}/{_validate_name(name, 'name')}", *_namespace_args(namespace)],
        context=context,
    )


@mcp.tool(annotations=_WRITE)
def k8s_apply_manifest(manifest: str, namespace: str = "", context: str = "", dry_run: bool = False) -> str:
    """Create or update resources from YAML/JSON. Requires KUBE_MCP_ENABLE_WRITE=true, including dry runs."""
    _require_write()
    if not manifest.strip():
        raise ValueError("Manifest content is required.")
    if len(manifest.encode("utf-8")) > 1_000_000:
        raise ValueError("Manifest must not exceed 1000000 bytes.")
    args = ["apply", "-f", "-", *_namespace_args(namespace)]
    if dry_run:
        args.append("--dry-run=server")
    return _run_kubectl(args, stdin=manifest, timeout=120, context=context)


@mcp.tool(annotations=_WRITE)
def k8s_rollout_restart(name: str, namespace: str = "default", context: str = "") -> str:
    """Restart a deployment. Requires KUBE_MCP_ENABLE_WRITE=true."""
    _require_write()
    return _run_kubectl(
        ["rollout", "restart", f"deployment/{_validate_name(name, 'name')}", *_namespace_args(namespace)],
        context=context,
    )


@mcp.tool(annotations=_WRITE)
def k8s_scale_deployment(name: str, replicas: int, namespace: str = "default", context: str = "") -> str:
    """Scale a deployment. Requires KUBE_MCP_ENABLE_WRITE=true."""
    _require_write()
    return _run_kubectl(
        ["scale", f"deployment/{_validate_name(name, 'name')}", *_namespace_args(namespace),
         f"--replicas={_bounded_int(replicas, 'replicas', 0, 1000)}"], context=context,
    )


@mcp.tool(annotations=_WRITE)
def k8s_scale_resource(
    resource_type: str, name: str, replicas: int, namespace: str = "default", context: str = ""
) -> str:
    """Scale a resource supporting the scale subresource. Requires write opt-in."""
    _require_write()
    return _run_kubectl(
        ["scale", f"{_validate_kind(resource_type)}/{_validate_name(name, 'name')}",
         *_namespace_args(namespace), f"--replicas={_bounded_int(replicas, 'replicas', 0, 1000)}"],
        context=context,
    )


@mcp.tool(annotations=_WRITE)
def k8s_restart_workload(resource_type: str, name: str, namespace: str = "default", context: str = "") -> str:
    """Restart a deployment, daemonset, or statefulset. Requires write opt-in."""
    _require_write()
    if resource_type not in ("deployment", "daemonset", "statefulset"):
        raise ValueError("resource_type must be deployment, daemonset, or statefulset.")
    return _run_kubectl(
        ["rollout", "restart", f"{resource_type}/{_validate_name(name, 'name')}", *_namespace_args(namespace)],
        context=context,
    )


@mcp.tool(annotations=_WRITE)
def k8s_rollout_undo(resource_type: str, name: str, namespace: str = "default", revision: int = 0, context: str = "") -> str:
    """Roll back a workload to the previous or specified revision. Requires write opt-in."""
    _require_write()
    if resource_type not in ("deployment", "daemonset", "statefulset"):
        raise ValueError("resource_type must be deployment, daemonset, or statefulset.")
    args = ["rollout", "undo", f"{resource_type}/{_validate_name(name, 'name')}", *_namespace_args(namespace)]
    if revision:
        args.append(f"--to-revision={_bounded_int(revision, 'revision', 1, 2_147_483_647)}")
    return _run_kubectl(args, context=context)


@mcp.tool(annotations=_WRITE)
def k8s_exec_pod(
    pod_name: str, command: list[str], namespace: str = "default", container: str = "",
    timeout_seconds: int = 30, context: str = "",
) -> str:
    """Run a non-interactive command in a pod. Arbitrary commands can change or delete data; requires write opt-in."""
    _require_write()
    if not command or not command[0] or any("\x00" in arg for arg in command):
        raise ValueError("command must have a non-empty executable and contain no NUL characters.")
    if sum(len(arg) for arg in command) > 16384:
        raise ValueError("command is too long.")
    args = ["exec", _validate_name(pod_name, "pod_name"), *_namespace_args(namespace)]
    if container:
        args.extend(["--container", _validate_name(container, "container")])
    args.extend(["--", *command])
    return _run_kubectl(args, timeout=_bounded_int(timeout_seconds, "timeout_seconds", 1, 120), context=context)


if __name__ == "__main__":
    mcp.run()
