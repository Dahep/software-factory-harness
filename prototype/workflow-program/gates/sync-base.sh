#!/usr/bin/env bash
set -euo pipefail

# Exit 0 if already synced with base, 10 if base was merged cleanly (caller must re-prove), 1 on conflict.
BASE_REF="${FACTORY_BASE_REF:-main}"
BRANCH_ONLY="${BASE_REF#origin/}"
if [ "${FACTORY_SKIP_FETCH:-0}" != "1" ]; then
  git fetch origin "$BRANCH_ONLY" >/dev/null 2>&1 || true
fi
TARGET="origin/$BRANCH_ONLY"
if ! git rev-parse --verify "$TARGET" >/dev/null 2>&1; then
  TARGET="$BASE_REF"
fi
if git merge-base --is-ancestor "$TARGET" HEAD 2>/dev/null; then
  echo "already_up_to_date"
  exit 0
fi
if git merge --no-edit "$TARGET" >/dev/null 2>&1; then
  echo "merged_base_reprove"
  exit 10
else
  git merge --abort >/dev/null 2>&1 || true
  echo "merge_conflict_with_$TARGET" >&2
  exit 1
fi
