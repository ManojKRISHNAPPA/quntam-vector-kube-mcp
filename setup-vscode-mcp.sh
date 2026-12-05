#!/bin/bash
# Kubernetes MCP Server - VS Code setup script
# Run this once from anywhere to register this repo as a VS Code MCP server.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$SCRIPT_DIR/.vscode"
CONFIG_PATH="$CONFIG_DIR/mcp.json"
SERVER_NAME="${MCP_SERVER_NAME:-kubernetes}"
KUBE_CONFIG_VALUE="${KUBECONFIG:-$HOME/.kube/config}"
AWS_PROFILE_VALUE="${AWS_PROFILE:-}"
AWS_REGION_VALUE="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"

echo "==> Setting up Kubernetes MCP Server for VS Code..."
echo "    Directory: $SCRIPT_DIR"
echo "    VS Code MCP config: $CONFIG_PATH"

echo ""
echo "==> Checking prerequisites..."
for cmd in uv kubectl aws python3; do
  if ! command -v "$cmd" &>/dev/null; then
    echo "    WARNING: '$cmd' not found in PATH - some features may not work"
  else
    echo "    [OK] $cmd found: $(command -v "$cmd")"
  fi
done

IFS=: read -r -a KUBE_CONFIG_PATHS <<< "$KUBE_CONFIG_VALUE"
for kube_config_path in "${KUBE_CONFIG_PATHS[@]}"; do
  if [ -f "$kube_config_path" ]; then
    echo "    [OK] kubeconfig found: $kube_config_path"
  else
    echo "    WARNING: kubeconfig not found at $kube_config_path"
  fi
done

echo ""
echo "==> Installing Python dependencies..."
cd "$SCRIPT_DIR"
uv sync

echo ""
echo "==> Testing server imports..."
uv run python -c "import mcp; import kubernetes; import boto3; import psycopg2; print('[OK] All dependencies importable')"

echo ""
echo "==> Updating VS Code MCP config..."
mkdir -p "$CONFIG_DIR"

if [ ! -f "$CONFIG_PATH" ]; then
  echo '{"servers":{}}' > "$CONFIG_PATH"
fi

python3 - <<PYEOF
import json
from pathlib import Path

config_path = Path(r"$CONFIG_PATH")
script_dir = r"$SCRIPT_DIR"
server_name = r"$SERVER_NAME"
kube_config = r"$KUBE_CONFIG_VALUE"
aws_profile = r"$AWS_PROFILE_VALUE"
aws_region = r"$AWS_REGION_VALUE"

try:
    with config_path.open() as handle:
        config = json.load(handle)
except json.JSONDecodeError as exc:
    raise SystemExit(f"ERROR: {config_path} is not valid JSON: {exc}")

config.setdefault("servers", {})
env = {"KUBECONFIG": kube_config}
if aws_profile:
  env["AWS_PROFILE"] = aws_profile
if aws_region:
  env["AWS_REGION"] = aws_region
  env["AWS_DEFAULT_REGION"] = aws_region

config["servers"][server_name] = {
    "type": "stdio",
    "command": "uv",
    "args": ["--directory", script_dir, "run", "python", "server.py"],
  "env": env,
}

with config_path.open("w") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")

print(f"    [OK] {server_name} MCP server registered in {config_path}")
PYEOF

echo ""
echo "==> Done. Restart VS Code or reload the window to activate the MCP server."
echo ""
echo "    Registered server: $SERVER_NAME"
echo "    Tool categories:"
echo "      k8s_* - Kubernetes discovery, inspection, logs, and opt-in writes/exec"
echo "    Set KUBE_MCP_ENABLE_WRITE=true in the server environment to enable write tools."