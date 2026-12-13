# Workflow program — throwaway prototype (issue #17)

**Question:** What does Factory's default issue-driven Loop look like when it encodes the `deliver` skill as a deterministic, compiler-checked **Roc `0.1.0-RC2`** program on a **minimal custom Zig Factory platform**, under the settled state model (#12), 8-op mediated boundary (#13), and language choice (#24)?

This directory is a throwaway prototype on branch `prototype/default-loop-roc`. Nothing here ships.

## How `deliver` maps onto deterministic states

| `deliver` phase / rule | State(s) in `workflow.toml` | What becomes deterministic code or a compile check |
| --- | --- | --- |
| Pre-delivery intake | `triage` (`work`) -> `wait_triage` (`wait`) | Validates `triage-decision.json` has `acceptance_criteria` before asking Owner; no tracker writes before approval |
| Phase 1: Implement (TDD Pass 1) | `implement` (`work`) | `NextImplement` allows only `Prove` or `Failed`; cannot skip Phase 2 |
| Phase 2: Prove it | `prove` (`work`) | Runs deterministic gate suite, diff check, and visual screenshot capture when UI changed in `Workdir` (`FD_CLOEXEC` on fd 3), writes proof + `.png` artifacts; `NextProve` allows only `ArchCycle` or `Rework` (cannot skip Phase 3) |
| Phase 3: Architecture & Standards Cycle | `arch_cycle` (`work`) -> `arch_verify` (`work`) | Separate fresh-context `arch-refactorer` seat; deterministic `hash-tests.sh` test-lock check before vs after + full gate re-run before entering Phase 4 |
| Phase 4: Review Cycle | `review_cycle` (`work`) | Asserts non-empty verbatim diff + spec before dispatching; deterministic `> 300` added-lines threshold fires `runner-contrast` alongside `diff-reviewer` and `runner-review`; ledger routing (`BLOCKER`/`SHOULD` -> `Rework`, nits-only -> Phase 5) |
| Phase 5: Sync & Open/Update PR | `sync_and_open_pr` (`work`) | Base sync (re-proves if HEAD moved, conflicts -> `Rework`), secret scan, host-side `push!`, real PR (`draft=False`, Summary / Evidence + visual screenshot `attachments` / Merge Danger template) |
| Phase 6: Babysit PR + WIP-on-pushback | `wait_pr` (`wait`) -> `babysit_pr` (`work`) | On human pushback, **immediately** flips PR to `draft=True` with `WIP:` prefix before entering `Rework`; `SyncAndOpenPr` removes `WIP:` and marks ready once clean |
| Hard safety override: No auto-merge | `wait_merge` (`wait`) -> `merge` (`work`) -> `merged` (`terminal`) | `NextBabysitPr` cannot return `Merge` or `Merged` (compile error); `requestMerge` re-verifies live host-side Owner approval bound to `head_sha` + `feedback_digest` |

## Files

| File | Role |
| --- | --- |
| `platform/host.zig` | Minimal Zig `x86_64-linux-musl` Roc `0.1.0-RC2` host (`libhost.a`): runtime allocator/crash hooks, `FD_CLOEXEC` on inherited fd 3, 4-byte big-endian length-prefixed JSON-RPC 2.0 with auto-generated `(activation_id, op, call_seq)` idempotency keys, subprocess execution, and file IO |
| `platform/main.roc` | Custom Factory Roc platform entrypoint; constructs opaque `Workdir` and passes it into `main!` |
| `platform/Workdir.roc` | Opaque `Workdir` capability separating git worktree (`repo_path`) from Task artifacts (`artifacts_path`) |
| `platform/Mediated.roc` | Typed wrappers for all 8 mediated ops (#13), including `draft : Bool` (WIP-on-pushback) and `attachments : List(Str)` (host-side Task-scoped visual proof uploads) on `openOrUpdatePR` |
| `workflow/workflow.toml` | Declared 16-state `deliver` graph (`work` / `wait` / `terminal` + `allowed` targets + mediated caps + platform pin) |
| `workflow/roster.toml` | Harness-independent Agent Roster binding neutral role seats (`triager`, `implementer`, `arch-refactorer`, `reviewer-security`, `reviewer-spec`, `reviewer-structure`) to a `RuntimeAdapter` (shown with `t3code` running inside the Project VM) |
| `workflow/Generated.roc` | Illustrative codegen output: per-state payloads, `WorkState`, per-state structural `Next*` return unions, activation codec |
| `workflow/Loop.roc` | **Author-written default Loop**: all 10 `work` handlers encoding `deliver` Phases 1 to 6 + Triage + Merge using harness-neutral role seat names |
| `workflow/main.roc` | Generated exhaustive `dispatch!` across `Generated.WorkState` |
| `adapters/` | Pluggable `RuntimeAdapter` seam (`base.py`), offline `FakeRuntimeAdapter` (`fake.py`), and `T3CodeRuntimeAdapter` (`t3code.py`) targeting a headless/linked T3 Code environment inside the Project VM |
| `run_demo.py` | One-command offline build, mock daemon over real fd 3 Unix `socketpair`, `--adapter fake|t3code`, `FD_CLOEXEC` proof, 24-activation full `deliver` walkthrough, and 3 negative `roc check` tests |

## Run it

Requires `zig` (`0.17.0`), `roc` (`0.1.0-RC2`, via `PATH` or `ROC_BIN`), and `rcrt1.o` + `libc.a` under `platform/targets/x64musl/`.

```sh
python3 prototype/workflow-program/run_demo.py --adapter fake    # offline fake RuntimeAdapter
python3 prototype/workflow-program/run_demo.py --adapter t3code  # offline dry-run via T3CodeRuntimeAdapter + roster.toml
```

## Measured results (Linux x86_64, strictly offline)

- **Zig platform host build (`host.zig` -> `libhost.a`):** 302 ms, **15 KiB** archive.
- **Roc workflow build (`roc build --no-cache --opt=speed`):** 2.96 s cold, **443 KiB** static-PIE ELF (**293 KiB** stripped, zero libc dependency).
- **End-to-end activation latency (24 real activations over fd 3):** 2.0 to 3.6 ms for pure RPC activations, 8 to 15 ms when running repo gate scripts.
- **`FD_CLOEXEC` check:** `./run-gates.sh` verified `/proc/self/fd/3` does not exist in child processes across every Phase 2 and Phase 3b gate run.
- **Negative compile checks (`roc check --no-cache`):**
  - Deleting `ArchVerify` from `dispatch!` failed with `non exhaustive match` (`Missing patterns: ArchVerify(_)`).
  - Skipping Phase 3 (`Prove` -> `ReviewCycle`) failed at `Loop.roc:78:4` (`NextProve` does not list `ReviewCycle`).
  - Auto-merge bypass (`BabysitPr` -> `Merge`) failed at `Loop.roc:366:4` (`NextBabysitPr` does not list `Merge`).

## Honest author-chair and design findings

1. **Encoding `deliver` as a typed state machine turns prompt discipline into compiler and code guarantees.** Phase ordering (`Implement -> Prove -> ArchCycle -> ArchVerify -> ReviewCycle -> SyncAndOpenPr -> WaitPr -> BabysitPr -> WaitMerge -> Merge`), the test-hash lock during refactoring, the verbatim diff+spec assertion, the `> 300` line `runner-contrast` threshold, immediate `WIP:` + draft on human pushback, and no auto-merge are all enforced without trusting an LLM to remember a checklist.
2. **Rework spine kept uniform for now:** `Rework` routes back through `Prove -> ArchCycle -> ArchVerify -> ReviewCycle` so every rework round is re-proved, re-checked against standards, and re-reviewed. Splitting small post-review fixes to skip `ArchCycle` stays an easy future optimization.
3. **Opaque `Workdir` (`::`) enforces capability safety in Roc.** Only the platform constructs `Workdir` from daemon environment and hands it to `main!`, separating `repo_path` from `artifacts_path` so all generated proof logs and visual screenshots stay outside the git worktree.
4. **Closed-union widening belongs in generated code (`main.roc`).** Keeping `dispatch!` generated hides the inner `match` arms from workflow authors (#19).
5. **Visual proof attachments included in `openOrUpdatePR`:** Phase 2 captures screenshots into the Task's artifact directory (`phase2-visual-round-N.png`), and Phase 5 passes their artifact paths via `openOrUpdatePR.attachments`. Host-side re-verification rejects any attachment path outside the Task's own artifact directory (`task_mismatch`) and uploads/attaches host-side.
6. **Parallel review waves (#14):** `on_review_cycle!` currently dispatches `diff-reviewer`, `runner-review`, and `runner-contrast` sequentially. True parallel waves need a `dispatchWave` op or concurrent handles in #14.
