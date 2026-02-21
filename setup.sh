#!/usr/bin/env bash
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
die()     { echo; echo "  ✗ ERROR: $*" >&2; echo; exit 1; }
warn()    { echo "  ⚠  WARNING: $*"; }
ok()      { echo "  ✓ $*"; }
section() { echo; echo "=== $* ==="; echo; }
ask() {
    # usage: ask "Prompt" "default"  → prints chosen value
    local val
    read -rp "  $1 [${2}]: " val || true
    printf '%s' "${val:-$2}"
}

# ---------------------------------------------------------------------------
# 1. Prerequisite checks
# ---------------------------------------------------------------------------
section "Prerequisite checks"

case "$(uname)" in
  Darwin) PLATFORM="macos" ;;
  Linux)  PLATFORM="linux" ;;
  *)      die "Unsupported platform: $(uname). This script supports macOS and Linux." ;;
esac
ok "Platform: $PLATFORM"

if [[ "$PLATFORM" == "linux" ]]; then
    command -v systemctl >/dev/null 2>&1 \
        || die "systemctl not found. This script requires systemd on Linux."
fi

python3 --version >/dev/null 2>&1 \
    || die "python3 not found. Install Python 3.11+."
PY_VER=$(python3 -c 'import sys; print(sys.version_info[:2])')
# Require >= (3, 11)
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' \
    || die "python3 3.11+ required (found $PY_VER). Please upgrade."
ok "python3 $(python3 --version 2>&1 | awk '{print $2}')"

command -v openclaw >/dev/null 2>&1 \
    || die "openclaw not found. Install OpenClaw first."
ok "openclaw $(openclaw --version 2>/dev/null | head -1 || echo '(version unknown)')"

# claude is soft-checked here; hard validation happens after the question
CLAUDE_DEFAULT=$(command -v claude 2>/dev/null || true)

# ---------------------------------------------------------------------------
# 2. Interactive onboarding
# ---------------------------------------------------------------------------
section "Configuration"
echo "  Auto-detected defaults are shown in brackets. Press Enter to accept."
echo

CLAUDE_CLI=$(ask "Claude CLI path" "$CLAUDE_DEFAULT")
[[ -n "$CLAUDE_CLI" ]] \
    || die "Claude CLI path is required. Install with: npm install -g @anthropic-ai/claude-code"
[[ -x "$CLAUDE_CLI" ]] \
    || die "Not executable: $CLAUDE_CLI"
ok "Claude CLI: $CLAUDE_CLI"
echo

WORKSPACE_DIR=$(ask "OpenClaw workspace directory" "$HOME/.openclaw/workspace")
echo

LOG_DIR=$(ask "Log directory" "$HOME/.openclaw/logs")
echo

DB_PATH=$(ask "Sessions database path" "$HOME/.openclaw/adapter-sessions.db")
echo

ADAPTER_PORT=$(ask "Adapter port" "8080")
echo

# Read current model config and surface it before asking for fallback
CURRENT_MODEL_JSON=$(openclaw config get --json agents.defaults.model 2>/dev/null || echo 'null')
CURRENT_PRIMARY=$(python3 -c "
import json, sys
raw = sys.stdin.read().strip()
try:
    d = json.loads(raw)
    if isinstance(d, str):
        print(d)
    elif isinstance(d, dict):
        print(d.get('primary', ''))
    else:
        print('')
except Exception:
    print('')
" <<< "$CURRENT_MODEL_JSON" 2>/dev/null || true)

echo "  The adapter will become your default model (claude-code/claude-sonnet-4-6)."
if [[ -n "$CURRENT_PRIMARY" && "$CURRENT_PRIMARY" != "null" ]]; then
    echo "  Current value: $CURRENT_PRIMARY → will be replaced."
    echo "  You can keep it as a fallback by entering it below."
    FALLBACK_DEFAULT="$CURRENT_PRIMARY"
else
    FALLBACK_DEFAULT=""
fi
FALLBACK_MODEL=$(ask "Fallback model ID (leave blank for none)" "$FALLBACK_DEFAULT")
echo

# ---------------------------------------------------------------------------
# 3. Pre-flight port check
# ---------------------------------------------------------------------------
if command -v lsof >/dev/null 2>&1; then
    BLOCKER=$(lsof -ti:"$ADAPTER_PORT" 2>/dev/null | head -1 || true)
    if [[ -n "$BLOCKER" ]]; then
        warn "Port $ADAPTER_PORT is in use by PID $BLOCKER ($(ps -p "$BLOCKER" -o comm= 2>/dev/null || echo unknown)). Adapter may fail to start."
    fi
fi

# ---------------------------------------------------------------------------
# 4. Summary + confirm
# ---------------------------------------------------------------------------
section "Summary"
if [[ "$PLATFORM" == "macos" ]]; then
    echo "  Platform:       macOS (LaunchAgent)"
else
    echo "  Platform:       Linux (systemd user unit)"
fi
echo "  Repo:           $REPO"
echo "  Claude CLI:     $CLAUDE_CLI"
echo "  Workspace:      $WORKSPACE_DIR"
echo "  Logs:           $LOG_DIR"
echo "  Sessions DB:    $DB_PATH"
echo "  Adapter port:   $ADAPTER_PORT"
echo "  Default model:  claude-code/claude-sonnet-4-6"
if [[ -n "$FALLBACK_MODEL" ]]; then
    echo "  Fallback model: $FALLBACK_MODEL"
else
    echo "  Fallback model: (none)"
fi
echo

read -rp "  Proceed with installation? [y/N]: " CONFIRM || true
if [[ ! "${CONFIRM,,}" == "y" ]]; then
    echo "  Aborted."
    exit 0
fi

# ---------------------------------------------------------------------------
# 5. Installation
# ---------------------------------------------------------------------------
section "Installing"

# Step 1 — Python venv + install
echo "[1/7] Creating virtualenv and installing dependencies..."
python3 -m venv "$REPO/.venv" \
    || die "Failed to create virtualenv at $REPO/.venv. Check that python3-venv is installed."
"$REPO/.venv/bin/pip" install -q -e "$REPO" \
    || die "pip install failed. Check $REPO for valid pyproject.toml."
ok "virtualenv ready"

# Step 2 — Create directories
echo "[2/7] Creating directories..."
mkdir -p "$LOG_DIR"               || die "Cannot create log directory: $LOG_DIR"
mkdir -p "$(dirname "$DB_PATH")"  || die "Cannot create directory for sessions DB: $(dirname "$DB_PATH")"
ok "Directories ready"

CLAUDE_CLI_DIR="$(dirname "$CLAUDE_CLI")"

if [[ "$PLATFORM" == "macos" ]]; then
    # Step 3 — Write plist (unquoted heredoc so variables expand)
    PLIST="$HOME/Library/LaunchAgents/com.clawdbot.claude-code-adapter.plist"
    LABEL="com.clawdbot.claude-code-adapter"
    echo "[3/7] Writing LaunchAgent plist..."
    mkdir -p "$(dirname "$PLIST")"
    cat > "$PLIST" << PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
  <dict>
    <key>Label</key>
    <string>${LABEL}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ProgramArguments</key>
    <array>
      <string>${REPO}/.venv/bin/python</string>
      <string>-m</string>
      <string>adapter.main</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${REPO}</string>
    <key>StandardOutPath</key>
    <string>${LOG_DIR}/claude-code-adapter.log</string>
    <key>StandardErrorPath</key>
    <string>${LOG_DIR}/claude-code-adapter.err.log</string>
    <key>EnvironmentVariables</key>
    <dict>
      <key>HOME</key>
      <string>${HOME}</string>
      <key>PATH</key>
      <string>${CLAUDE_CLI_DIR}:/usr/local/bin:/usr/bin:/bin</string>
      <key>ADAPTER_HOST</key>
      <string>127.0.0.1</string>
      <key>ADAPTER_PORT</key>
      <string>${ADAPTER_PORT}</string>
      <key>ADAPTER_CLAUDE_CLI_PATH</key>
      <string>${CLAUDE_CLI}</string>
      <key>ADAPTER_WORKSPACE_DIR</key>
      <string>${WORKSPACE_DIR}</string>
      <key>ADAPTER_DB_PATH</key>
      <string>${DB_PATH}</string>
      <key>ADAPTER_CLAUDE_MODEL</key>
      <string>claude-sonnet-4-6</string>
      <key>ADAPTER_LOG_LEVEL</key>
      <string>INFO</string>
      <key>ADAPTER_REQUEST_TIMEOUT_SECONDS</key>
      <string>180</string>
    </dict>
  </dict>
</plist>
PLIST_EOF
    ok "Plist written: $PLIST"

    # Step 4 — Load LaunchAgent
    echo "[4/7] Loading LaunchAgent..."
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST" \
        || die "launchctl bootstrap failed. Check $PLIST for errors, or run: launchctl error \$?"
    ok "LaunchAgent loaded"

else
    # Step 3 — Write systemd user unit (unquoted heredoc so variables expand)
    UNIT_DIR="$HOME/.config/systemd/user"
    UNIT_FILE="$UNIT_DIR/claude-code-adapter.service"
    echo "[3/7] Writing systemd user unit..."
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_FILE" << UNIT_EOF
[Unit]
Description=Claude Code Adapter
After=network.target

[Service]
Type=simple
ExecStart=${REPO}/.venv/bin/python -m adapter.main
WorkingDirectory=${REPO}
Restart=always
RestartSec=5
StandardOutput=append:${LOG_DIR}/claude-code-adapter.log
StandardError=append:${LOG_DIR}/claude-code-adapter.err.log
Environment="HOME=${HOME}"
Environment="PATH=${CLAUDE_CLI_DIR}:/usr/local/bin:/usr/bin:/bin"
Environment="ADAPTER_HOST=127.0.0.1"
Environment="ADAPTER_PORT=${ADAPTER_PORT}"
Environment="ADAPTER_CLAUDE_CLI_PATH=${CLAUDE_CLI}"
Environment="ADAPTER_WORKSPACE_DIR=${WORKSPACE_DIR}"
Environment="ADAPTER_DB_PATH=${DB_PATH}"
Environment="ADAPTER_CLAUDE_MODEL=claude-sonnet-4-6"
Environment="ADAPTER_LOG_LEVEL=INFO"
Environment="ADAPTER_REQUEST_TIMEOUT_SECONDS=180"

[Install]
WantedBy=default.target
UNIT_EOF
    ok "Unit file written: $UNIT_FILE"

    # Step 4 — Enable systemd user unit
    echo "[4/7] Enabling systemd user unit..."
    systemctl --user daemon-reload \
        || die "systemctl daemon-reload failed."
    systemctl --user enable --now claude-code-adapter \
        || die "systemctl enable failed. Check: journalctl --user -u claude-code-adapter"
    ok "systemd unit enabled"
fi

# Step 5 — Register provider
echo "[5/7] Registering adapter as OpenClaw model provider..."
RESULT=$(openclaw config set --json models.providers.claude-code '{
  "baseUrl":"http://127.0.0.1:'"$ADAPTER_PORT"'/v1",
  "apiKey":"local-adapter",
  "api":"openai-completions",
  "models":[
    {"id":"claude-opus-4-6","name":"Claude Opus 4.6 (via Code Adapter)","reasoning":true,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":200000,"maxTokens":16384},
    {"id":"claude-sonnet-4-6","name":"Claude Sonnet 4.6 (via Code Adapter)","reasoning":false,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":200000,"maxTokens":8192},
    {"id":"claude-haiku-4-5-20251001","name":"Claude Haiku 4.5 (via Code Adapter)","reasoning":false,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":200000,"maxTokens":8192}
  ]
}' 2>&1) || die "OpenClaw config update failed:\n$RESULT"
ok "Provider registered"

# Step 6 — Allowlist merge (handles null/missing agents.defaults.models gracefully)
echo "[6/7] Adding models to agent allowlist..."
CURRENT_MODELS=$(openclaw config get --json agents.defaults.models 2>/dev/null || echo 'null')
NEW_MODELS=$(printf '%s' "$CURRENT_MODELS" | python3 -c "
import json, sys
d = json.load(sys.stdin)
d = d if isinstance(d, dict) else {}
d['claude-code/claude-opus-4-6'] = {}
d['claude-code/claude-sonnet-4-6'] = {}
d['claude-code/claude-haiku-4-5-20251001'] = {}
print(json.dumps(d))
" 2>&1) || die "Failed to compute models allowlist: $NEW_MODELS"
RESULT=$(openclaw config set --json agents.defaults.models "$NEW_MODELS" 2>&1) \
    || die "OpenClaw config update failed:\n$RESULT"
ok "Allowlist updated"

# Step 7 — Set default model
echo "[7/7] Setting adapter as default model for all agents..."
if [[ -n "$FALLBACK_MODEL" ]]; then
    MODEL_JSON=$(printf '{"primary":"claude-code/claude-sonnet-4-6","fallbacks":["%s"]}' "$FALLBACK_MODEL")
else
    MODEL_JSON='"claude-code/claude-sonnet-4-6"'
fi
RESULT=$(openclaw config set --json agents.defaults.model "$MODEL_JSON" 2>&1) \
    || die "OpenClaw config update failed:\n$RESULT"
ok "Default model set"

# ---------------------------------------------------------------------------
# 6. Health check
# ---------------------------------------------------------------------------
section "Health check"
echo "  Waiting for adapter to start..."
for i in $(seq 1 10); do
    sleep 2
    HEALTH=$(curl -s "http://127.0.0.1:${ADAPTER_PORT}/health" 2>&1) && { ok "Adapter healthy: $HEALTH"; break; }
    [[ $i -eq 10 ]] && warn "Adapter did not respond after 20s. Check logs: $LOG_DIR/claude-code-adapter.err.log"
    echo "  Waiting ($i/10)…"
done

section "Done"
echo "  Adapter:  http://127.0.0.1:${ADAPTER_PORT}/health"
echo "  Logs:     $LOG_DIR/claude-code-adapter.log"
echo "  Sessions: $DB_PATH"
echo
if [[ -n "$FALLBACK_MODEL" ]]; then
    echo "  To restore your previous model as primary, run:"
    printf '  openclaw config set --json agents.defaults.model '"'"'{"primary":"%s","fallbacks":["claude-code/claude-sonnet-4-6"]}'"'"'\n' "$FALLBACK_MODEL"
fi
echo
