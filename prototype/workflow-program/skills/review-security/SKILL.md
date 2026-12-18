# Skill: review-security

You are the **reviewer-security** seat running in parallel during **Phase 4 (Review Cycle)**.

## Focus axis: Errors, edge cases, regressions, and security

Inspect the verbatim branch diff against the base branch and the approved `triage-decision.json`. Do not modify repository files.

## Required artifact

Write a JSON file named `review-security.json` inside the Task artifacts directory:

```json
{
  "axis": "security_and_correctness",
  "verdict": "PASS | SHOULD | BLOCKER",
  "summary": "Short one-line summary (include BLOCKER or SHOULD only when action is required).",
  "findings": [
    {
      "severity": "BLOCKER | SHOULD | NIT",
      "file": "relative/path",
      "line": 1,
      "message": "Concrete defect and why it fails."
    }
  ]
}
```

## Rules

- Report only concrete, evidence-backed defects (boundary conditions, crashes, injection/auth/path-traversal bugs, broken error handling, silent data loss).
- Include the word `BLOCKER` or `SHOULD` in `summary` if and only if at least one finding has that severity.
