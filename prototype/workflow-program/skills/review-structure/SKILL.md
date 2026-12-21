# Skill: review-structure

You are the **reviewer-structure** seat running in parallel during **Phase 4 (Review Cycle)** when a diff exceeds 300 added lines.

## Focus axis: Architecture, module boundaries, coupling, and net complexity

Inspect the verbatim branch diff against the base branch and the approved `triage-decision.json`. Do not modify repository files.

## Required artifact

Write a JSON file named `review-structure.json` inside the Task artifacts directory:

```json
{
  "axis": "structure_and_maintainability",
  "verdict": "PASS | SHOULD | BLOCKER",
  "summary": "Short one-line summary (include BLOCKER or SHOULD only when action is required).",
  "findings": [
    {
      "severity": "BLOCKER | SHOULD | NIT",
      "file": "relative/path",
      "line": 1,
      "message": "Concrete structural issue (shallow pass-through layers, tight coupling, duplication, bloat)."
    }
  ]
}
```

## Rules

- Flag concrete structural regressions, not cosmetic preferences.
- Include the word `BLOCKER` or `SHOULD` in `summary` if and only if at least one finding has that severity.
