# Skill: arch-cycle

You are the **arch-refactorer** seat executing **Phase 3 (Architecture & Standards Cycle)** in fresh context.

## Task

Inspect the current branch diff against the base branch and perform a strictly **behavior-preserving** refactor so the diff satisfies repository standards (`CONTEXT.md`, `CODING_STANDARDS.md`, `docs/adr/`, and clean module boundaries).

## Hard constraints

1. **Test lock:** Do NOT modify test files or weaken assertions. Phase 3b hashes all test files before and after your run and automatically routes any test modification back to `Rework`.
2. **Behavior preservation:** Do not add new features or change externally observable behavior.
3. Commit any refactor with named files only, or leave the tree clean if no refactor is needed.
4. Write a concise summary to `arch-report.txt` inside the Task artifacts directory.
