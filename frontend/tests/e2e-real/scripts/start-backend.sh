#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export VAULT_JWT_SECRET="e2e-real-secret-at-least-32-bytes"
export VAULT_SECRETS_KEY="e2e-real-secrets-key"
export VAULT_RESTART_ENABLED="true"
exec python3 "$SCRIPT_DIR/../../../scripts/playwright-backend.py"
