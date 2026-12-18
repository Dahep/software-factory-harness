#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-main}"
UI_CHANGED="$(git diff --name-only "$BASE_REF..HEAD" | grep -E '\.(html|css|scss|tsx|jsx|vue|svelte|qml)$' || true)"
if [ -z "$UI_CHANGED" ]; then
  exit 0
fi
# If UI files changed in a repo without a custom capture-visual-proof.sh, fail loudly so visual proof is never skipped silently.
echo "UI files changed ($UI_CHANGED) but no repo-local ./capture-visual-proof.sh is configured" >&2
exit 1
