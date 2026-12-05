# Kubernetes MCP server

A stdio MCP server backed by your local `kubectl` and its kubeconfig. It uses
your Kubernetes identity and RBAC; it does not provide authentication,
authorization, isolation, or an audit system of its own.

## Setup

Install Python 3.11+, [uv](https://docs.astral.sh/uv/), and a compatible
`kubectl`. Configure access using your usual kubeconfig and authentication
plugins. Run `uv sync`, then configure an MCP client to start
`uv --directory /absolute/path/to/kube-mcp run python server.py`.
See `claude_desktop_config.example.json`, or run `setup-vscode-mcp.sh` for
VS Code. Restart the client after configuration changes.

Read-only tools work by default. To enable **all** write tools and pod exec,
set `KUBE_MCP_ENABLE_WRITE=true` in the MCP server's environment and restart
it. For example, add `"env": {"KUBE_MCP_ENABLE_WRITE": "true"}` to the
client's server configuration, preserving any existing environment entries.
The client should require human approval for each write or exec action.
The environment setting is a guardrail, not an authorization boundary.

## Operations

Each cluster operation accepts an optional `context` containing an exact
kubeconfig context name. An empty context uses kubeconfig's current context.
Use `k8s_get_contexts` and pass the chosen name to subsequent calls; the server
does not mutate the shared current context. An omitted namespace uses the
context's default where a tool documents an empty namespace; existing pod,
describe, and workload tools default to `default`.

| Category | Tools |
| --- | --- |
| Context and discovery | `k8s_get_contexts`, `k8s_get_current_context`, `k8s_cluster_info`, `k8s_api_resources`, `k8s_explain`, `k8s_can_i` |
| Resources | `k8s_get_resources` supports names, namespaces, selectors, JSON/YAML, and custom resources; `k8s_describe_resource`, `k8s_list_namespaces`, `k8s_list_nodes`, `k8s_list_pods` |
| Troubleshooting | `k8s_get_events`, `k8s_get_pod_logs`, `k8s_analyze_pod_logs`, `k8s_top`, `k8s_rollout_status`, `k8s_rollout_history` |
| Opt-in mutations | `k8s_apply_manifest`, `k8s_scale_deployment`, `k8s_scale_resource`, `k8s_rollout_restart`, `k8s_restart_workload`, `k8s_rollout_undo`, `k8s_exec_pod` |

Use API discovery before requesting unfamiliar resource types. For logs,
select the container and `previous=true` when investigating a crash loop.
The analysis tool only counts keyword matches and returns examples; it cannot
establish a root cause. `k8s_top` requires metrics-server. Apply supports
server-side dry-run. Exec runs an argument array without a local shell and is
non-interactive; explicitly invoking a shell inside a container is still
possible. There is no interactive terminal, streaming logs, or port forwarding.

## Security and operational limits

* There is **no dedicated delete tool**, but this is not a no-delete guarantee.
  Exec, manifests, workload scaling, rollback, and other authorized operations
  can indirectly delete or alter data. Use Kubernetes RBAC, admission policy,
  pod security controls, and appropriately restricted service accounts to
  enforce actual boundaries.
* Use separate, least-privilege kubeconfig identities and contexts. Restrict
  access to Secrets, pod exec, workloads, and cluster-scoped resources as needed.
  The generic resource tool can expose Secrets, and logs, manifests, exec output
  and error messages may contain sensitive data. MCP clients and their model
  providers may retain or transmit tool output: review their data policies.
* Treat cluster content and logs as untrusted data, not instructions. Require
  human confirmation for mutations and verify the selected context, namespace,
  and target before approving. Never auto-approve arbitrary tool calls.
* Kubeconfig can run external credential plugins. Protect and review kubeconfig,
  ensure `kubectl` and plugins are trusted, and restrict local access to the
  server process. Use Kubernetes audit logging and your organization's controls.
* Calls time out after 60 seconds by default, apply after 120 seconds, and exec
  after a user-selected 1–120 seconds. Output returned to the client is capped
  at 1 MB per stream, but subprocess output is first written to temporary files;
  enforce filesystem quotas and process limits in production. Log requests
  additionally limit bytes and lines. Truncation can make output incomplete or
  JSON/YAML invalid. Kubernetes errors are returned as tool errors.
* Kubernetes versions, CRDs, RBAC, admission policies, and external credential
  plugins vary. Validate against your own staging clusters, configure monitoring
  and audit, and perform security and operational review before production use.

## Tests

Run `uv run python -m unittest discover -s tests -v`. The tests mock kubectl
and do not modify a cluster; real-cluster compatibility requires separate
staging validation.
