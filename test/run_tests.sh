#!/usr/bin/env bash
# Requires bash 4+ (for ${var,,} lowercase syntax used in setup.sh).
# Run via: bash test/run_tests.sh  (or via Docker: bash test/docker-test.sh)
set -euo pipefail

BASH_MAJOR="${BASH_VERSINFO[0]}"
if [[ "$BASH_MAJOR" -lt 4 ]]; then
    echo "ERROR: bash 4+ required (this is bash ${BASH_VERSION}). Use Docker or install bash 4+." >&2
    exit 1
fi

REPO="$(cd "$(dirname "$0")/.." && pwd)"
STUBS="$REPO/test/stubs"
PASS=0
FAIL=0

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
green() { printf '\033[0;32m%s\033[0m\n' "$*"; }
red()   { printf '\033[0;31m%s\033[0m\n' "$*"; }

assert_exit() {
    local label="$1" expected="$2" actual="$3"
    if [[ "$actual" -eq "$expected" ]]; then
        green "  [PASS] $label: exit $actual"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: expected exit $expected, got $actual"
        FAIL=$((FAIL+1))
    fi
}

assert_contains() {
    local label="$1" needle="$2" haystack="$3"
    if echo "$haystack" | grep -qF "$needle"; then
        green "  [PASS] $label: found '$needle'"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: '$needle' not found in output"
        echo  "         Output was:"
        echo  "$haystack" | sed 's/^/           /'
        FAIL=$((FAIL+1))
    fi
}

assert_file_exists() {
    local label="$1" path="$2"
    if [[ -f "$path" ]]; then
        green "  [PASS] $label: file exists: $path"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: file missing: $path"
        FAIL=$((FAIL+1))
    fi
}

assert_file_missing() {
    local label="$1" path="$2"
    if [[ ! -f "$path" ]]; then
        green "  [PASS] $label: file absent"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: file unexpectedly exists: $path"
        FAIL=$((FAIL+1))
    fi
}

assert_file_contains() {
    local label="$1" needle="$2" path="$3"
    if grep -qF "$needle" "$path" 2>/dev/null; then
        green "  [PASS] $label: '$needle' in file"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: '$needle' not found in $path"
        FAIL=$((FAIL+1))
    fi
}

assert_file_not_contains() {
    local label="$1" needle="$2" path="$3"
    if ! grep -qF "$needle" "$path" 2>/dev/null; then
        green "  [PASS] $label: '$needle' absent from file"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] $label: '$needle' unexpectedly found in $path"
        FAIL=$((FAIL+1))
    fi
}

# Run setup.sh with optional uname override and capture output + exit code.
# Usage: run_setup <home_dir> <path_prefix> <input_string> [Linux|Darwin]
run_setup() {
    local test_home="$1"
    local test_path="$2"
    local input="$3"
    local fake_uname="${4:-}"
    local out exit_code

    if [[ -n "$fake_uname" ]]; then
        set +e
        out=$(HOME="$test_home" PATH="$test_path" \
            bash -c "
                uname() { echo '$fake_uname'; }
                export -f uname
                bash '$REPO/setup.sh'
            " 2>&1 <<< "$input")
        exit_code=$?
        set -e
    else
        set +e
        out=$(HOME="$test_home" PATH="$test_path" \
            bash "$REPO/setup.sh" 2>&1 <<< "$input")
        exit_code=$?
        set -e
    fi

    # Return via globals
    RUN_OUTPUT="$out"
    RUN_EXIT="$exit_code"
}

# Build a default happy-path input string (all defaults + confirmation)
# Lines map to each read/ask in setup.sh: claude path, workspace, log dir, db path, port, fallback model, confirm
happy_input() {
    local confirm="${1:-y}"
    printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n' \
        "$STUBS/claude" \
        "" \
        "" \
        "" \
        "" \
        "" \
        "$confirm"
}

# ---------------------------------------------------------------------------
# Test 1: prereq-no-openclaw — missing openclaw exits non-zero with message.
# PATH includes stubs MINUS openclaw so we get past systemctl/python3 checks.
# ---------------------------------------------------------------------------
echo
echo "=== Test 1: prereq-no-openclaw ==="
T1_HOME=$(mktemp -d)
T1_STUB_DIR=$(mktemp -d)
# Copy every stub except openclaw
for f in "$STUBS"/*; do
    fname="$(basename "$f")"
    [[ "$fname" != "openclaw" ]] && cp "$f" "$T1_STUB_DIR/$fname"
done
chmod +x "$T1_STUB_DIR"/*
run_setup "$T1_HOME" "$T1_STUB_DIR:/usr/local/bin:/usr/bin:/bin" "" "Linux"
assert_exit     "T1 exits non-zero" 1 "$RUN_EXIT"
assert_contains "T1 openclaw not found message" "openclaw not found" "$RUN_OUTPUT"
rm -rf "$T1_HOME" "$T1_STUB_DIR"

# ---------------------------------------------------------------------------
# Test 2: prereq-bad-claude — non-executable claude path exits non-zero
# ---------------------------------------------------------------------------
echo
echo "=== Test 2: prereq-bad-claude ==="
T2_HOME=$(mktemp -d)
T2_FAKE_CLAUDE=$(mktemp)          # regular file, not executable
T2_INPUT=$(printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n' "$T2_FAKE_CLAUDE" "" "" "" "" "" "y")
run_setup "$T2_HOME" "$STUBS:/usr/local/bin:/usr/bin:/bin" "$T2_INPUT" "Linux"
assert_exit     "T2 exits non-zero" 1 "$RUN_EXIT"
assert_contains "T2 not-executable message" "Not executable" "$RUN_OUTPUT"
rm -rf "$T2_HOME"
rm -f "$T2_FAKE_CLAUDE"

# ---------------------------------------------------------------------------
# Test 3: abort-at-confirm — answering 'n' exits 0 and writes no service file
# ---------------------------------------------------------------------------
echo
echo "=== Test 3: abort-at-confirm ==="
T3_HOME=$(mktemp -d)
run_setup "$T3_HOME" "$STUBS:/usr/local/bin:/usr/bin:/bin" "$(happy_input n)" "Linux"
assert_exit       "T3 exits 0" 0 "$RUN_EXIT"
assert_file_missing "T3 no unit file" \
    "$T3_HOME/.config/systemd/user/claude-code-adapter.service"
assert_file_missing "T3 no plist" \
    "$T3_HOME/Library/LaunchAgents/com.clawdbot.claude-code-adapter.plist"
rm -rf "$T3_HOME"

# ---------------------------------------------------------------------------
# Test 4: happy-path-linux — Linux platform writes unit file and calls systemctl
# ---------------------------------------------------------------------------
echo
echo "=== Test 4: happy-path-linux ==="
T4_HOME=$(mktemp -d)
rm -f /tmp/systemctl-calls.log
run_setup "$T4_HOME" "$STUBS:/usr/local/bin:/usr/bin:/bin" "$(happy_input y)" "Linux"
assert_exit       "T4 exits 0" 0 "$RUN_EXIT"
UNIT_FILE="$T4_HOME/.config/systemd/user/claude-code-adapter.service"
assert_file_exists "T4 unit file written" "$UNIT_FILE"
if [[ -f "$UNIT_FILE" ]]; then
    assert_file_contains     "T4 unit HOME correct"    "HOME=$T4_HOME"      "$UNIT_FILE"
    assert_file_not_contains "T4 no hardcoded /Users path" "/Users/"           "$UNIT_FILE"
fi
if [[ -f /tmp/systemctl-calls.log ]]; then
    T4_SYSCALLS=$(cat /tmp/systemctl-calls.log)
    if echo "$T4_SYSCALLS" | grep -qF "enable --now claude-code-adapter"; then
        green "  [PASS] T4 systemctl enable --now called"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] T4 systemctl log missing 'enable --now claude-code-adapter'"
        echo  "         Log contents: $T4_SYSCALLS"
        FAIL=$((FAIL+1))
    fi
else
    red "  [FAIL] T4: /tmp/systemctl-calls.log not written"
    FAIL=$((FAIL+1))
fi
rm -rf "$T4_HOME"

# ---------------------------------------------------------------------------
# Test 5: null-models-allowlist — openclaw config set called for models
# ---------------------------------------------------------------------------
echo
echo "=== Test 5: null-models-allowlist ==="
T5_HOME=$(mktemp -d)
T5_STUB_DIR=$(mktemp -d)
cat > "$T5_STUB_DIR/openclaw" << 'STUB'
#!/usr/bin/env bash
echo "$*" >> /tmp/openclaw-calls-t5.log
case "$*" in
  "--version")                                      echo "openclaw 2.0.0-stub" ;;
  "config get --json agents.defaults.model")        echo '"anthropic/claude-opus-4-5"' ;;
  "config get --json agents.defaults.models")       echo 'null' ;;
  "config set"*)                                    echo "ok" ;;
  *)  echo "openclaw-stub: unhandled: $*" >&2 ;;
esac
STUB
chmod +x "$T5_STUB_DIR/openclaw"
cp "$STUBS/claude"     "$T5_STUB_DIR/claude"
cp "$STUBS/systemctl"  "$T5_STUB_DIR/systemctl"
cp "$STUBS/python3"    "$T5_STUB_DIR/python3"
cp "$STUBS/sleep"      "$T5_STUB_DIR/sleep"
cp "$STUBS/curl"       "$T5_STUB_DIR/curl"
chmod +x "$T5_STUB_DIR"/*
rm -f /tmp/openclaw-calls-t5.log

run_setup "$T5_HOME" "$T5_STUB_DIR:/usr/local/bin:/usr/bin:/bin" "$(happy_input y)" "Linux"
assert_exit "T5 exits 0" 0 "$RUN_EXIT"
if [[ -f /tmp/openclaw-calls-t5.log ]]; then
    T5_CALLS=$(cat /tmp/openclaw-calls-t5.log)
    if echo "$T5_CALLS" | grep -qF "config set --json agents.defaults.models"; then
        green "  [PASS] T5 models allowlist config set called"
        PASS=$((PASS+1))
    else
        red   "  [FAIL] T5: 'config set --json agents.defaults.models' not in openclaw calls"
        echo  "         Calls: $T5_CALLS"
        FAIL=$((FAIL+1))
    fi
else
    red "  [FAIL] T5: /tmp/openclaw-calls-t5.log not written"
    FAIL=$((FAIL+1))
fi
rm -rf "$T5_HOME" "$T5_STUB_DIR"

# ---------------------------------------------------------------------------
# Test 6: idempotent-rerun — running setup twice exits 0 both times
# ---------------------------------------------------------------------------
echo
echo "=== Test 6: idempotent-rerun ==="
T6_HOME=$(mktemp -d)
rm -f /tmp/systemctl-calls.log

run_setup "$T6_HOME" "$STUBS:/usr/local/bin:/usr/bin:/bin" "$(happy_input y)" "Linux"
T6_EXIT1="$RUN_EXIT"

run_setup "$T6_HOME" "$STUBS:/usr/local/bin:/usr/bin:/bin" "$(happy_input y)" "Linux"
T6_EXIT2="$RUN_EXIT"

assert_exit "T6 first run exits 0"  0 "$T6_EXIT1"
assert_exit "T6 second run exits 0" 0 "$T6_EXIT2"
rm -rf "$T6_HOME"

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------
echo
echo "=============================="
TOTAL=$((PASS + FAIL))
echo "Results: $PASS/$TOTAL passed"
if [[ $FAIL -gt 0 ]]; then
    red "$FAIL test(s) failed."
    exit 1
else
    green "All tests passed."
    exit 0
fi
