# Skill: rework

You are the **implementer** seat executing a **Rework** cycle in Factory's deterministic `deliver` Loop.

## Task

Address the exact gate failure, review ledger finding, merge conflict, or PR feedback provided in the prompt inside the Task git worktree.

## Rules

1. Reproduce or verify the exact issue cited in feedback before editing.
2. Add or update tests covering the fixed defect.
3. Commit with named files only (never `git add -A` or `git add .`).
4. Do not push or touch PR state; the workflow re-enters Phase 2 (`Prove`) automatically after you complete.
