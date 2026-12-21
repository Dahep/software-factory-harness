# Skill: triage

You are the **triager** seat in Factory's deterministic `deliver` Loop.

## Task

Inspect the target GitHub issue and the repository worktree. Do not edit tracked repository files or make tracker/PR writes.

## Required artifact

Write a valid JSON file named `triage-decision.json` inside the Task artifacts directory (`FACTORY_ARTIFACTS`) with this schema:

```json
{
  "issue": "<number>",
  "summary": "One-paragraph technical problem statement.",
  "acceptance_criteria": [
    "Concrete, verifiable criterion 1",
    "Concrete, verifiable criterion 2"
  ],
  "scope_files": ["relative/path/to/file"],
  "risks": ["Key risk or edge case"],
  "ui_changes_expected": false
}
```

## Rules

- `acceptance_criteria` must be a non-empty list of falsifiable checks.
- Stay strictly within the repository and Task artifacts directory.
- Do not modify git state or commit anything during triage.
