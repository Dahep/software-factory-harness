# Workflow program — full working prototype

A working, dogfoodable prototype of Factory's deterministic `deliver` Loop in **Roc `0.1.0-RC2`** on a custom **Zig `x86_64-linux-musl`** platform, with:

- **Real codegen from `workflow/workflow.toml` + `workflow/roster.toml` + `skills/*/SKILL.md`** ([codegen.py](codegen.py)) generating typed `Generated.roc` and `main.roc` (`SeatId`, `SkillId`, pinned skill SHA-256 digests, `workflow_digest`, per-state `Next*` return unions, exhaustive `dispatch!`).
- **Project-owned skills** ([skills/](skills/)) versioned inside this repo and hashed into `workflow_digest`. Dispatching an undeclared skill or seat is a Roc compile error.
- **Parallel review waves (`dispatchWave`)** executing `reviewer-security`, `reviewer-spec`, and (above 300 added lines) `reviewer-structure` concurrently as separate fresh-context T3 Code threads.
- **Live T3 Code `RuntimeAdapter`** ([adapters/t3code.py](adapters/t3code.py)) driving the local running T3 Code server via `t3 thread start --wait --json` against an isolated Task git worktree, while keeping `Loop.roc` harness-independent.
- **Deterministic skill invocation and friction tracking** ([skill_tracker.py](skill_tracker.py)) combining dispatch-time declared skills, read-only extraction from `~/.t3/userdata/statev2.sqlite` (tokens, actual `SKILL.md` reads, ambient skill drift, non-zero command exits, failed tools), and workflow-level friction (gate failures, test-lock violations, review blockers, PR pushback) in a local SQLite ledger.
- **Real GitHub integration with interactive Owner checkpoints** ([factory.py](factory.py)) for `gh issue view`, `git push`, `gh pr create/edit`, `gh pr view`, `gh pr merge` (host-side re-verified against live `head_sha` + `feedback_digest`), plus `--dry-run-github` for safe test runs.

This lives on branch `prototype/default-loop-roc`.

## Quick start: dogfood on this repo

Inspect the compiled state graph, roster seats, and pinned project skills:

```sh
python3 prototype/workflow-program/factory.py describe
```

Run the full automated offline verification suite (codegen, Zig+Roc build, 24-activation walkthrough on `fake` and `t3code-dry-run`, parallel `dispatchWave` wall-clock check, SQLite skill telemetry, live read-only `statev2.sqlite` probe, and 5 negative `roc check` proofs):

```sh
python3 prototype/workflow-program/run_demo.py --adapter all
```

Run a real issue with **live T3 Code** and **simulated GitHub writes** first (safe way to feel the loop, parallel reviews, and Owner checkpoints before pushing a real PR):

```sh
python3 prototype/workflow-program/factory.py run --issue <N> --adapter t3code --dry-run-github
```

Run a real issue with **live T3 Code** and **real GitHub branch/PR writes** (still pauses for interactive Owner approval at `WaitTriage` and `WaitMerge`):

```sh
python3 prototype/workflow-program/factory.py run --issue <N> --adapter t3code
```

Resume a parked Task, inspect activation history, or check deterministic skill telemetry:

```sh
python3 prototype/workflow-program/factory.py resume --issue <N> --adapter t3code
python3 prototype/workflow-program/factory.py status --issue <N>
python3 prototype/workflow-program/factory.py skills stats
python3 prototype/workflow-program/factory.py skills show --unresolved
python3 prototype/workflow-program/factory.py skills audit-t3 --since 2026-12-01
```

## How `deliver` maps onto deterministic states

| `deliver` phase / rule | State(s) in `workflow.toml` | What becomes deterministic code or a compile check |
| --- | --- | --- |
| Pre-delivery intake | `triage` (`work`) -> `wait_triage` (`wait`) | Dispatches `Triager` with pinned `[Triage]` skill; validates `triage-decision.json` has `acceptance_criteria` before asking Owner |
| Phase 1: Implement (TDD Pass 1) | `implement` (`work`) | Dispatches `Implementer` with `[ImplementTdd]`; `NextImplement` allows only `Prove` or `Failed` |
| Phase 2: Prove it | `prove` (`work`) | Runs deterministic gate suite, diff check, and visual proof check in `Workdir` (`FD_CLOEXEC` on fd 3); `NextProve` cannot skip Phase 3 |
| Phase 3: Architecture & Standards Cycle | `arch_cycle` (`work`) -> `arch_verify` (`work`) | Fresh-context `ArchRefactorer` with `[ArchCycle]`; deterministic `hash-tests.sh` test-lock check before vs after + full gate re-run |
| Phase 4: Review Cycle | `review_cycle` (`work`) | Verbatim diff+spec assert; **parallel `dispatchWave`** across `ReviewerSecurity` (`[ReviewSecurity]`), `ReviewerSpec` (`[ReviewSpec]`), and `ReviewerStructure` (`[ReviewStructure]`) when added lines > 300 |
| Phase 5: Sync & Open/Update PR | `sync_and_open_pr` (`work`) | Base sync (re-proves if base merged), secret scan, host-side `push!`, real PR (`draft=False`, workflow digest + Evidence + Merge Danger) |
| Phase 6: Babysit PR + WIP-on-pushback | `wait_pr` (`wait`) -> `babysit_pr` (`work`) | On human pushback, immediately flips PR to `draft=True` with `WIP:` prefix before entering `Rework` |
| Hard safety override: No auto-merge | `wait_merge` (`wait`) -> `merge` (`work`) -> `merged` (`terminal`) | `NextBabysitPr` cannot return `Merge` or `Merged` (compile error); `requestMerge` re-verifies live host-side Owner approval bound to `head_sha` + `feedback_digest` |

## Files

| File | Role |
| --- | --- |
| `codegen.py` | Validates `workflow.toml`, `roster.toml`, and `skills/*/SKILL.md`; emits `workflow/Generated.roc` and `workflow/main.roc` |
| `factory.py` | Host daemon & CLI (`codegen`, `describe`, `build`, `run`, `resume`, `status`, `skills`) with real `gh` integration and interactive Owner checkpoints |
| `skill_tracker.py` | Local SQLite telemetry store (`skill_invocations`, `skill_friction`) + read-only T3 `statev2.sqlite` extractor |
| `skills/*/SKILL.md` | 7 project-owned skills (`triage`, `implement-tdd`, `arch-cycle`, `review-security`, `review-spec`, `review-structure`, `rework`) pinned into `workflow_digest` |
| `gates/*.sh` | Default git-aware gate scripts (`run-gates.sh`, `check-diff.sh`, `hash-tests.sh`, `diff-added-lines.sh`, `sync-base.sh`, `check-secrets.sh`, `capture-visual-proof.sh`) |
| `platform/` | Custom Zig `x86_64-linux-musl` Roc host (`host.zig`) + `Workdir.roc` + `Mediated.roc` (including `dispatchWave` and typed `skills`) |
| `workflow/` | `workflow.toml`, `roster.toml`, authored `Loop.roc`, and generated `Generated.roc` + `main.roc` |
| `adapters/` | `RuntimeAdapter` seam (`base.py`), `FakeRuntimeAdapter` (`fake.py`), and live `T3CodeRuntimeAdapter` (`t3code.py`) |
| `run_demo.py` | Automated offline verification suite (24 activations on both adapters, parallel wave timing, `SkillTracker`, read-only T3 DB probe, 5 negative `roc check` proofs) |
