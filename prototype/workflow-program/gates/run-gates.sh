#!/usr/bin/env bash
set -euo pipefail

# Verify FD_CLOEXEC: daemon RPC channel on fd 3 must never leak into gate scripts.
if [ -e /proc/self/fd/3 ]; then
  echo "SECURITY_VIOLATION: fd 3 leaked into gate child process!" >&2
  exit 99
fi

BASE_REF="${FACTORY_BASE_REF:-main}"

# 1. Fail on merge conflict markers or broken whitespace in changed lines.
if git rev-parse --verify "$BASE_REF" >/dev/null 2>&1; then
  git diff --check "$BASE_REF..HEAD"
fi

# 2. Validate any changed Python/JSON/TOML files cleanly.
python3 - "$BASE_REF" <<'PY'
import json, py_compile, subprocess, sys, tomllib
from pathlib import Path

base = sys.argv[1]
try:
    out = subprocess.check_output(["git", "diff", "--name-only", f"{base}..HEAD"], text=True)
except subprocess.CalledProcessError:
    out = ""

changed = [Path(p.strip()) for p in out.splitlines() if p.strip() and Path(p.strip()).is_file()]
checked = 0
for p in changed:
    if p.suffix == ".py":
        py_compile.compile(str(p), doraise=True)
        checked += 1
    elif p.suffix == ".json":
        json.loads(p.read_text(encoding="utf-8"))
        checked += 1
    elif p.suffix == ".toml":
        tomllib.loads(p.read_text(encoding="utf-8"))
        checked += 1

print(f"gates_ok fd3_closed=true checked_files={checked}")
PY
