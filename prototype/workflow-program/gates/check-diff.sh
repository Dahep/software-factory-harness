#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-main}"
DIFF_STAT="$(git diff --stat "$BASE_REF..HEAD")"
if [ -z "$DIFF_STAT" ]; then
  echo "no committed diff relative to $BASE_REF" >&2
  exit 1
fi
echo "$DIFF_STAT"
