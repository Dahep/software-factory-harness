#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-origin/main}"
DIRTY="$(git status --porcelain)"
if [ -n "$DIRTY" ]; then
  echo "uncommitted changes in worktree (implementer must commit named files before Prove/Review):" >&2
  echo "$DIRTY" >&2
  exit 1
fi
DIFF_STAT="$(git diff --stat "$BASE_REF...HEAD")"
if [ -z "$DIFF_STAT" ]; then
  echo "no committed diff relative to $BASE_REF" >&2
  exit 1
fi
echo "$DIFF_STAT"
