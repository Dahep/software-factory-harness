#!/usr/bin/env bash
set -euo pipefail

BASE_REF="${FACTORY_BASE_REF:-origin/main}"
git diff --numstat "$BASE_REF...HEAD" | awk '{ if ($1 ~ /^[0-9]+$/) sum += $1 } END { print sum + 0 }'
