#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-origin/main}"
UI_CHANGED="$(git diff --name-only "$BASE_REF...HEAD" | grep -E '\.(html|css|scss|tsx|jsx|vue|svelte|qml)$' || true)"
if [ -z "$UI_CHANGED" ]; then
  exit 0
fi
echo "UI files changed ($UI_CHANGED) and no visual proof capture hook is configured" >&2
exit 1
