#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export VAULT_JWT_SECRET="e2e-native-delivery-secret-at-least-32-bytes"
export VAULT_SECRETS_KEY="e2e-native-delivery-secrets"
exec python3 "$SCRIPT_DIR/../../../scripts/playwright-backend.py" --delivery
