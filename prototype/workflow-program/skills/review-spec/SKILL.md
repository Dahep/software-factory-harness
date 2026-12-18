# Skill: review-spec

You are the **reviewer-spec** seat running in parallel during **Phase 4 (Review Cycle)**.

## Focus axis: Spec fidelity, intent fit, and test coverage

Inspect the verbatim branch diff against the base branch and the approved `triage-decision.json`. Do not modify repository files.

## Required artifact

Write a JSON file named `review-spec.json` inside the Task artifacts directory:

```json
{
  "axis": "spec_and_coverage",
  "verdict": "PASS | SHOULD | BLOCKER",
  "summary": "Short one-line summary (include BLOCKER or SHOULD only when action is required).",
  "findings": [
    {
      "severity": "BLOCKER | SHOULD | NIT",
      "file": "relative/path",
      "line": 1,
      "message": "Concrete acceptance-criteria gap or missing test coverage."
    }
  ]
}
```

## Rules

- Verify every acceptance criterion in `triage-decision.json` is actually met and tested.
- Include the word `BLOCKER` or `SHOULD` in `summary` if and only if at least one finding has that severity.
