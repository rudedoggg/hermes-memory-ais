#!/usr/bin/env bash
# Dogfood test for hermes-memory-ais.
#
# Validates the plugin against a Hermes-like environment WITHOUT
# requiring a full hermes-agent install (we use our local _mp_shim
# under the same ABC contract). Once hermes-agent is publicly
# pip-installable we'll swap in a real-Hermes path.
#
# What this script does:
#   1. Confirms `npx aismemory whoami` printed a userDid + that a
#      key file exists at ~/.aismemory/keys/<userDid>.json.
#   2. Builds a tmp $HERMES_HOME with an ais.json the plugin's setup
#      wizard would have written.
#   3. Constructs an AISMemoryProvider, calls initialize() with the
#      kwargs Hermes would pass, walks: queue_prefetch / on_turn_start
#      / sync_turn / ais_recall / ais_remember / on_session_end /
#      shutdown.
#   4. Prints OK/FAIL summary with which AIS endpoints were hit.
#
# Run from the repo root with the local venv active:
#   ./scripts/dogfood.sh
#
# Override the AIS domain for staging:
#   AIS_DOMAIN=staging.ais.agentsandswarms.ai ./scripts/dogfood.sh

set -euo pipefail

cd "$(dirname "$0")/.."

# Locate a python with the package importable.
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="$(command -v python3.12 || command -v python3)"
fi

echo "==> dogfood: using $PY"

# Locate or prompt for the user's AIS keypair. We don't want to do
# anything destructive here — just discover what's installed.
KEYS_DIR="${HOME}/.aismemory/keys"
if [ ! -d "$KEYS_DIR" ]; then
  echo "FAIL: no $KEYS_DIR — run \`npx aismemory enable-key-auth\` first." >&2
  exit 2
fi

KEY_FILES=("$KEYS_DIR"/*.json)
if [ ${#KEY_FILES[@]} -eq 0 ] || [ ! -f "${KEY_FILES[0]}" ]; then
  echo "FAIL: no .json keys in $KEYS_DIR." >&2
  exit 2
fi

if [ -n "${AIS_USER_DID:-}" ]; then
  USER_DID="$AIS_USER_DID"
else
  # Pick the single key on disk. If there are multiple, the user
  # has to specify which one via AIS_USER_DID env.
  if [ ${#KEY_FILES[@]} -gt 1 ]; then
    echo "FAIL: multiple keys in $KEYS_DIR. Set AIS_USER_DID env to the one to use." >&2
    exit 2
  fi
  USER_DID=$(basename "${KEY_FILES[0]}" .json)
fi

echo "==> dogfood: AIS_USER_DID=$USER_DID"
echo "==> dogfood: AIS_DOMAIN=${AIS_DOMAIN:-ais.agentsandswarms.ai}"

HERMES_HOME=$(mktemp -d)
trap 'rm -rf "$HERMES_HOME"' EXIT

cat > "$HERMES_HOME/ais.json" <<JSON
{
  "user_did": "$USER_DID",
  "domain": "${AIS_DOMAIN:-ais.agentsandswarms.ai}",
  "telemetry": false
}
JSON

# Hand off to the Python dogfooder so we get real test reporting.
exec "$PY" scripts/dogfood.py --hermes-home "$HERMES_HOME"
