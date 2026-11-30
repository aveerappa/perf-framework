#!/bin/bash

# Pre-flight environment checks for performance tests
# Usage: ./preflight.sh <config.json>
# Exit codes: 0 all pass, 2 usage, 10 VPN, 13 JWT fetch, 11 AWS SSO, 12 kubectl,
# 14 New Relic key/dashboard, else validate_config.py's code

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$1"

# Find AWS env file in standard locations if not explicitly set
if [ -z "$AWS_ENV_FILE" ]; then
    for candidate in \
        "$HOME/.aws/aws-env.sh" \
        "$HOME/.config/aws/aws-env.sh" \
        "$HOME/Documents/Work/workspace/aws-sso-setup/aws-env.sh"; do
        if [ -f "$candidate" ]; then
            AWS_ENV_FILE="$candidate"
            break
        fi
    done
fi

if [ -z "$CONFIG_FILE" ] || [ ! -f "$CONFIG_FILE" ]; then
    echo "Usage: ./preflight.sh <config.json>" >&2
    exit 2
fi

NAMESPACE=$(jq -r '.service_name // empty' "$CONFIG_FILE" 2>/dev/null | tr '_' '-')
if [ -z "$NAMESPACE" ]; then
    echo "Cannot read service_name from $CONFIG_FILE (is jq installed and the config valid?)" >&2
    exit 2
fi

echo "🛫 Pre-flight Checks"
echo "======================================================================"
echo "Config: $CONFIG_FILE"
echo "======================================================================"

check_vpn() {
    echo ""
    echo "1️⃣  Checking Barracuda VPN..."
    local tunnel
    tunnel=$(ifconfig | awk '/^[a-z]/{i=($1 ~ /^utun/)?$1:""} /inet 10\./{if(i){print i, $2; exit}}')
    if pgrep -f "Barracuda VPN Client.app/Contents/MacOS/Barracuda VPN Client" >/dev/null && [ -n "$tunnel" ]; then
        echo "   ✅ VPN connected ($tunnel)"
        return 0
    fi
    echo "   ❌ Barracuda VPN not connected"
    echo "   → Connect Barracuda VPN Client and re-run"
    return 1
}

check_jwt_fetch() {
    local config_file="$1" token_type
    token_type=$(jq -r '.token_source.type // "outlook"' "$config_file" 2>/dev/null)
    echo ""
    echo "2️⃣  Fetching/validating auth token..."
    if [ "$token_type" = "oauth2_client_credentials" ]; then
        if ! python "$SCRIPT_DIR/fetch_wca_token.py" "$config_file"; then
            echo "   ❌ Failed to fetch OAuth2 access token"
            return 1
        fi
        return 0
    fi
    if [ "$token_type" = "wca_browser_login" ]; then
        if ! python "$SCRIPT_DIR/fetch_wca_session.py" "$config_file"; then
            echo "   ❌ Failed to fetch WCA session cookie"
            return 1
        fi
        return 0
    fi
    if ! python "$SCRIPT_DIR/fetch_outlook_token.py" "$config_file"; then
        echo "   ❌ Failed to fetch/validate JWT token"
        return 1
    fi
    return 0
}

check_aws_sso() {
    echo ""
    echo "3️⃣  Checking AWS QA SSO session..."
    if [ ! -f "$AWS_ENV_FILE" ]; then
        echo "   ❌ aws-env.sh not found: $AWS_ENV_FILE"
        return 1
    fi
    # aws-qa-login is a zsh function; it may open a browser and block until login completes
    if zsh -c 'source "$1" && aws-qa-login' _ "$AWS_ENV_FILE" 2>&1 | sed 's/^/   /'; [ "${PIPESTATUS[0]}" -ne 0 ]; then
        echo "   ❌ AWS qa SSO login failed"
        return 1
    fi
    echo "   ✅ AWS qa profile active"
    return 0
}

check_kubectl() {
    local ns="$1" output rc count
    echo ""
    echo "4️⃣  Checking kubectl access to namespace $ns..."
    output=$(kubectl get pods -n "$ns" --no-headers --request-timeout=15s 2>&1)
    rc=$?
    count=$(printf '%s\n' "$output" | grep -c .)
    if [ "$rc" -ne 0 ] || [ "$count" -eq 0 ]; then
        echo "   ❌ Cannot list pods in $ns"
        printf '%s\n' "$output" | sed 's/^/   /'
        return 1
    fi
    echo "   ✅ $count pod(s) found in $ns"
    return 0
}

check_newrelic_key() {
    local config_file="$1" enabled dashboard_guid
    enabled=$(jq -r '.monitoring.newrelic_enabled // false' "$config_file" 2>/dev/null)
    if [ "$enabled" != "true" ]; then
        return 0
    fi

    echo ""
    echo "5️⃣  Checking New Relic dashboard access..."

    dashboard_guid=$(jq -r '.monitoring.newrelic_dashboard_guid // empty' "$config_file" 2>/dev/null)
    if [ -z "$dashboard_guid" ]; then
        echo "   ❌ monitoring.newrelic_dashboard_guid missing from $config_file"
        return 1
    fi
    if [ -z "$NEW_RELIC_API_KEY" ]; then
        echo "   ❌ NEW_RELIC_API_KEY is not set in the environment"
        echo "   → export NEW_RELIC_API_KEY=... before running (never commit it)"
        return 1
    fi

    python3 -c "
import sys, os
sys.path.insert(0, sys.argv[1])
from newrelic_snapshot import get_dashboard_pages, NewRelicSnapshotError
try:
    pages = get_dashboard_pages(os.environ['NEW_RELIC_API_KEY'], sys.argv[2])
    print(f'   ✅ Dashboard reachable ({len(pages)} page(s))')
except NewRelicSnapshotError as e:
    print(f'   ❌ {e}')
    sys.exit(1)
" "$SCRIPT_DIR" "$dashboard_guid"
}

check_vpn || exit 10
check_jwt_fetch "$CONFIG_FILE" || exit 13
check_aws_sso || exit 11
check_kubectl "$NAMESPACE" || exit 12
check_newrelic_key "$CONFIG_FILE" || exit 14

echo ""
echo "6️⃣  Validating configuration..."
python "$SCRIPT_DIR/validate_config.py" "$CONFIG_FILE"
rc=$?
if [ "$rc" -ne 0 ]; then
    exit "$rc"
fi

echo ""
echo "======================================================================"
echo "✅ PRE-FLIGHT PASSED"
echo "======================================================================"
exit 0
