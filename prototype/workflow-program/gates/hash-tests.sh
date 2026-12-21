#!/usr/bin/env bash
set -euo pipefail

# Deterministic SHA-256 across all tracked and untracked (non-ignored) test files in the worktree (Phase 3 test lock).
python3 - <<'PY'
import hashlib, subprocess
from pathlib import Path

files = subprocess.check_output(
    ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
    text=True,
).splitlines()
test_files = sorted(
    f for f in set(files)
    if (
        "/tests/" in f.lower()
        or f.lower().startswith("tests/")
        or "_test." in f.lower()
        or ".test." in f.lower()
        or f.lower().endswith("_test.py")
        or Path(f).name.lower().startswith("test_")
    )
    and Path(f).is_file()
)
h = hashlib.sha256()
for f in test_files:
    h.update(f.encode("utf-8") + b"\0" + Path(f).read_bytes() + b"\0")
print(f"tests:{len(test_files)}:{h.hexdigest()[:24]}")
PY
