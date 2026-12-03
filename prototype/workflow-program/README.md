# Workflow program — throwaway prototype (issue #17)

**Question:** What does Factory's default issue-driven Loop feel like to author, compile offline, and execute in **Roc `0.1.0-RC2`** on a **minimal custom Zig Factory platform**, under the settled state model (#12), 8-op mediated boundary (#13), and language choice (#24)?

This directory is a throwaway prototype on branch `prototype/default-loop-roc`. Nothing here ships.

## Files

| File | Role |
| --- | --- |
| `platform/host.zig` | Minimal Zig `x86_64-linux-musl` Roc `0.1.0-RC2` host (`libhost.a`): runtime allocator/crash hooks, `FD_CLOEXEC` on inherited fd 3, 4-byte big-endian length-prefixed JSON-RPC 2.0 with auto-generated `(activation_id, op, call_seq)` idempotency keys, subprocess execution, and file IO |
| `platform/main.roc` | Custom Factory Roc platform entrypoint; constructs opaque `Workdir` and passes it into `main!` |
| `platform/Workdir.roc` | Opaque `Workdir` capability separating git worktree (`repo_path`) from Task artifacts (`artifacts_path`) |
| `platform/Mediated.roc` | Typed wrappers for all 8 mediated ops (#13): `dispatchAgent`, `push`, `openOrUpdatePR`, `getPRStatus`, `requestMerge`, `trackerTransition`, `trackerComment`, `trackerCreateIssue` |
| `workflow/workflow.toml` | Illustrative declared state graph (`work` / `wait` / `terminal` + `allowed` targets + mediated caps + platform pin) |
| `workflow/Generated.roc` | Illustrative codegen output: per-state payloads, `WorkState`, per-state structural `Next*` return unions, activation codec |
| `workflow/Loop.roc` | **Author-written default Loop**: 8 handlers (`on_triage!`, `on_implement!`, `on_gate!`, `on_review!`, `on_open_pr!`, `on_check_pr!`, `on_rework!`, `on_merge!`) |
| `workflow/main.roc` | Generated exhaustive `dispatch!` across `Generated.WorkState` |
| `run_demo.py` | One-command offline build, mock daemon over real fd 3 Unix `socketpair`, `FD_CLOEXEC` proof, 15-activation Loop walkthrough, and negative `roc check` tests |

## Run it

Requires `zig` (`0.17.0`), `roc` (`0.1.0-RC2`, via `PATH` or `ROC_BIN`), and `rcrt1.o` + `libc.a` under `platform/targets/x64musl/`.

```sh
python3 prototype/workflow-program/run_demo.py
```

## Measured results (Linux x86_64, strictly offline)

- **Zig platform host build (`host.zig` -> `libhost.a`):** 230 ms, **15 KiB** archive.
- **Roc workflow build (`roc build --no-cache --opt=speed`):** 3.0 s cold, **341 KiB** static-PIE ELF (**193 KiB** stripped, zero libc dependency).
- **End-to-end activation latency (15 real activations over fd 3):** 2.0 to 4.3 ms per activation (8 to 10 ms when spawning `./run-tests.sh`).
- **`FD_CLOEXEC` check:** `./run-tests.sh` verified `/proc/self/fd/3` does not exist in child processes across all gate runs.
- **Compile-time enforcement:** Deleting the `Merge` handler branch failed `roc check` with `non exhaustive match` (`Missing patterns: Merge(_)`); returning `Merged` from `on_implement!` failed `roc check` on the exact line (`Loop.roc:45:17`).

## Honest author-chair and ABI findings

1. **Opaque `Workdir` (`::`) enforces capability safety in the type system.** Roc rejected `Workdir.{ ... }` outside `platform/Workdir.roc`, so only the platform constructs `Workdir` from daemon environment and passes it into `main!`.
2. **Author code stays concise.** `workflow/Loop.roc` expresses all 8 `work` handlers of the default Loop (triage + artifact gate, implement, subprocess test gate, 2-seat review, push/PR/comment, `getPRStatus` PR feedback check, rework + follow-up issue creation, merge + `stale_approval` handling) in ~185 lines with `?` error propagation and explicit `!` effect arrows.
3. **Closed-union widening belongs in generated code.** Widening each `Next*` union into `AnyState` in `main.roc` required explicit inner `match` arms. Keeping `dispatch!` in generated code hides that boilerplate completely from workflow authors (#19).
4. **Wait-state wakeup friction is real (#16).** `WaitPr -> CheckPr` felt clean because `CheckPr` is a paired `work` handler calling `getPRStatus!`, whereas `WaitTriage -> Implement` forced the mock daemon to invent `ImplementPayload` fields (`branch`). Pairing `wait` wakeups with a `work` handler carrying a typed `WakeupCause` avoids daemon-side payload synthesis.
5. **Roc `0.1.0-RC2` constraints to design around in #18/#19:**
   - Roc forbids absolute paths in `app { pf: platform "..." }`; offline VM builds should declare a canonical platform URL/identifier and bind it with `--replace-dep` to the VM-installed platform path.
   - `host.zig` must check `REFCOUNT_STATIC_DATA == 0` and `capacity_or_alloc_ptr == 0` in `RocStr.decref` to avoid segfaulting on `.rodata` string literals.
   - Codegen (#19) must generate real JSON codecs with golden round-trip fixtures (especially for nested lists such as `List(PRFeedback)` and arbitrary escaped strings).
   - Sequential `dispatch_agent!` calls in `on_review!` highlight the #14 question: if two review seats should run concurrently as a Wave, #14 needs a `dispatchWave` op (or non-blocking handles).
