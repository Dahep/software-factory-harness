#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-main}"
DIFF="$(git diff "$BASE_REF..HEAD" -- ':!prototype/workflow-program/gates/check-secrets.sh')"
if printf '%s' "$DIFF" | grep -E '^\+.*(ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN (RSA|EC|OPENSSH|PRIVATE) PRIVATE KEY-----|sk-[A-Za-z0-9]{24,})' >/dev/null 2>&1; then
  echo "potential secret pattern detected in added diff lines" >&2
  exit 1
fi
echo "secrets_clean"
