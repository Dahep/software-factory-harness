#!/usr/bin/env python3
"""
Automated end-to-end verification suite for Factory's full workflow-program prototype.

Proves, strictly offline:
  1. Real `codegen.py` from `workflow.toml` + `roster.toml` + `skills/*/SKILL.md` (and `--check`).
  2. Zig `host.zig` -> `libhost.a` + Roc `main.roc` -> static-PIE ELF build.
  3. Real inherited fd 3 Unix `socketpair` RPC with `FD_CLOEXEC` verified in child gates.
  4. Full 24-activation `deliver` Loop walkthrough on both `fake` and `t3code-dry-run` adapters:
       - Triage -> WaitTriage (Owner approves)
       - Phase 1 Implement -> Phase 2 Prove (fails -> Rework -> passes + visual screenshot `.png`)
       - Phase 3 ArchCycle -> ArchVerify (test-hash lock + re-gate)
       - Phase 4 ReviewCycle (**PARALLEL `dispatchWave`** across 3 seats with wall-clock concurrency proof!)
       - Phase 5 SyncAndOpenPr (base sync, secret scan, push, PR with screenshot `attachments`)
       - Phase 6 WaitPr -> BabysitPr (pushback -> immediate WIP + draft) -> Rework -> WaitMerge -> Merge
         (stale_approval refusal -> WIP + Rework -> live approval -> Merged)
  5. Deterministic `SkillTracker` SQLite ledger: verifies every declared skill invocation,
     content digest, workflow friction (`gate_failed`, `review_blocker`, `owner_pushback`),
     resolution closure (`resolve`), and live read-only T3 DB extraction (`extract_t3_thread_telemetry`).
  6. Five negative compile checks via `roc check`:
       A) Missing handler branch (`ArchVerify`)
       B) Skipping Phase 3 (`Prove` -> `ReviewCycle`)
       C) Auto-merge bypass (`BabysitPr` -> `Merge`)
       D) Undeclared project-owned skill (`UnknownSkill`)
       E) Undeclared roster seat (`UnknownSeat`)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from adapters import AgentTask, FakeRuntimeAdapter, RuntimeAdapter, T3CodeRuntimeAdapter
from codegen import generate, load_and_validate
from factory import BIN, PLAT, ROOT, STRIPPED, WORKFLOW, _format_wave_response, build_workflow, find_roc, recv_exact
from skill_tracker import SkillTracker, default_t3_db_path, extract_t3_thread_telemetry


class MockDaemon:
    """Offline mock daemon exercising all 9 mediated ops (including parallel `dispatchWave`) + `SkillTracker`."""

    def __init__(self, spec, repo_dir: Path, artifacts_dir: Path, adapter: RuntimeAdapter, tracker: SkillTracker):
        self.spec = spec
        self.repo_dir = repo_dir
        self.artifacts_dir = artifacts_dir
        self.adapter = adapter
        self.tracker = tracker
        self.pr_number = "42"
        self.pr_draft = False
        self.pr_title = ""
        self.pr_attachments: list[str] = []
        self.feedback_digest = "fb-0"
        self.pending_pr_feedback = ""
        self.checks_green = True
        self.has_conflicts = False
        self.owner_approved_sha = ""
        self.owner_approved_feedback = ""
        self.activation_seq = 0
        self.rpc_log: list[tuple[str, str, dict]] = []
        self.wave_wall_ms: list[tuple[int, float]] = []

    @property
    def head_sha(self) -> str:
        return getattr(self.adapter, "head_sha", "111aaaa")

    def _to_task(self, act_id: str, state_name: str, p: dict) -> AgentTask:
        skills = tuple(p.get("skills", []))
        return AgentTask(
            activation_id=act_id,
            roster_entry=p["roster_entry"],
            prompt=p["prompt"],
            required_output=p.get("required_output", ""),
            repo_dir=self.repo_dir,
            artifacts_dir=self.artifacts_dir,
            skills=skills,
            skill_files={sk: self.spec.skills[sk].path for sk in skills if sk in self.spec.skills},
            skill_digests={sk: f"sha256:{self.spec.skills[sk].sha256[:16]}" for sk in skills if sk in self.spec.skills},
            state_name=state_name,
            task_id="issue-101",
        )

    def _track(self, task: AgentTask, outcome) -> None:
        self.tracker.record_dispatch(
            task_id=task.task_id,
            activation_id=task.activation_id,
            state=task.state_name,
            seat=task.roster_entry,
            skills=list(task.skills),
            skill_digests=task.skill_digests,
            adapter=outcome.adapter_kind,
            provider=outcome.provider,
            model=outcome.resolved_model,
            t3_thread_id=outcome.t3_thread_id,
            t3_thread_link=outcome.t3_thread_link,
            repo="demo-repo",
            worktree=str(self.repo_dir),
            duration_ms=outcome.duration_ms,
            outcome_status=outcome.status,
        )

    def handle_rpc(self, req: dict, act_id: str, state_name: str) -> dict:
        method = req["method"]
        params = req.get("params", {})
        idem = req.get("idempotency_key", "")
        self.rpc_log.append((method, idem, params))

        if method == "dispatchAgent":
            atask = self._to_task(act_id, state_name, params)
            outcome = self.adapter.dispatch(atask)
            self._track(atask, outcome)
            return {
                "roster_entry": outcome.roster_entry or atask.roster_entry,
                "status": outcome.status,
                "summary": outcome.summary,
                "artifact_path": outcome.artifact_path,
                "transcript_ref": outcome.transcript_ref,
                "resolved_model": outcome.resolved_model,
                "adapter_kind": outcome.adapter_kind,
            }

        if method == "dispatchWave":
            atasks = [self._to_task(act_id, state_name, r) for r in params.get("requests", [])]
            t0 = time.perf_counter()
            outcomes = self.adapter.dispatch_wave(atasks)
            wall_ms = (time.perf_counter() - t0) * 1000
            self.wave_wall_ms.append((len(atasks), round(wall_ms, 1)))
            for t, o in zip(atasks, outcomes):
                self._track(t, o)
            return _format_wave_response(outcomes)

        if method == "push":
            return {"branch": "factory/issue-101", "head_sha": self.head_sha}

        if method == "openOrUpdatePR":
            self.pr_draft = bool(params.get("draft", False))
            self.pr_title = params.get("title", "")
            self.pr_attachments = list(params.get("attachments", []))
            for att in self.pr_attachments:
                if not Path(att).resolve().is_relative_to(self.artifacts_dir.resolve()):
                    return {"error": {"code": "task_mismatch", "message": f"attachment outside artifacts dir: {att}"}}
            return {
                "pr_number": self.pr_number,
                "pr_url": f"https://github.com/example/repo/pull/{self.pr_number}",
                "head_sha": self.head_sha,
            }

        if method == "getPRStatus":
            since = params.get("since_feedback_digest", "")
            new_fb = self.pending_pr_feedback if (self.pending_pr_feedback and since != self.feedback_digest) else ""
            return {
                "state": "open",
                "head_sha": self.head_sha,
                "base_sha": "main-999",
                "checks_green": "true" if self.checks_green else "false",
                "has_conflicts": "true" if self.has_conflicts else "false",
                "feedback_digest": self.feedback_digest,
                "new_feedback": new_fb,
            }

        if method == "requestMerge":
            if self.owner_approved_sha != self.head_sha or self.owner_approved_feedback != self.feedback_digest:
                return {"error": {"code": "stale_approval", "message": "head_or_feedback_moved"}}
            return {"merged_sha": f"squash-{self.head_sha}"}

        if method == "trackerTransition":
            return {"applied": params.get("target_state", "")}

        if method == "trackerComment":
            return {"comment_id": "c-9001"}

        if method == "trackerCreateIssue":
            return {"issue_number": "102"}

        return {"error": {"code": "unknown_method", "message": method}}

    def invoke(self, state_obj: dict, cause: str = "entry") -> tuple[dict, float]:
        self.activation_seq += 1
        act_id = f"act-{self.activation_seq:03d}"
        state_name = state_obj["state"]
        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        os.set_inheritable(child_sock.fileno(), True)

        def server() -> None:
            try:
                while True:
                    hdr = recv_exact(parent_sock, 4)
                    if not hdr:
                        break
                    (length,) = struct.unpack(">I", hdr)
                    body = recv_exact(parent_sock, length)
                    if not body:
                        break
                    req = json.loads(body.decode("utf-8"))
                    resp = self.handle_rpc(req, act_id, state_name)
                    resp_bytes = json.dumps(resp, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                    parent_sock.sendall(struct.pack(">I", len(resp_bytes)) + resp_bytes)
            finally:
                parent_sock.close()

        t = threading.Thread(target=server, daemon=True)
        t.start()

        env = os.environ.copy()
        env["FACTORY_WORKDIR"] = str(self.repo_dir)
        env["FACTORY_ARTIFACTS"] = str(self.artifacts_dir)
        env["FACTORY_ACTIVATION_ID"] = act_id

        payload = {"activation_id": act_id, "cause": cause, **state_obj}
        stdin_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

        def setup_fd3() -> None:
            if child_sock.fileno() != 3:
                os.dup2(child_sock.fileno(), 3)
                os.close(child_sock.fileno())
            os.set_inheritable(3, True)

        t0 = time.perf_counter()
        proc = subprocess.Popen(
            [str(BIN)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            preexec_fn=setup_fd3,
            close_fds=False,
        )
        child_sock.close()
        stdout_b, stderr_b = proc.communicate(stdin_bytes)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        t.join(timeout=2.0)

        if proc.returncode != 0:
            raise RuntimeError(f"Activation {act_id} exited {proc.returncode}: {stderr_b.decode()}")

        nxt = json.loads(stdout_b.decode().strip())
        if nxt.get("state") == "rework":
            fb = nxt.get("feedback", "")
            kind = {
                "prove": "gate_failed",
                "arch_verify": "test_lock_violated" if "test_lock" in fb else "gate_failed",
                "review_cycle": "review_blocker",
                "babysit_pr": "owner_pushback",
            }.get(state_name, "workflow_rework")
            self.tracker.record_workflow_friction("issue-101", kind, fb)
        return nxt, round(elapsed_ms, 2)


def setup_demo_repo(repo_dir: Path) -> None:
    scripts = {
        "run-gates.sh": (
            "#!/bin/sh\n"
            "if [ -e /proc/self/fd/3 ]; then\n"
            "  echo 'SECURITY_VIOLATION: fd 3 leaked into child command!' >&2\n"
            "  exit 99\n"
            "fi\n"
            "if [ \"$(cat gate-pass.flag 2>/dev/null)\" = 'pass' ]; then\n"
            "  echo 'tests=14 passed, lint=ok, typecheck=ok, fd3_closed=true'\n"
            "  exit 0\n"
            "else\n"
            "  echo 'unit test TestParserNil failed' >&2\n"
            "  exit 1\n"
            "fi\n"
        ),
        "check-diff.sh": "#!/bin/sh\necho 'diff_non_empty=true'\nexit 0\n",
        "hash-tests.sh": "#!/bin/sh\necho 'sha256:tests-locked-aaa111'\nexit 0\n",
        "diff-added-lines.sh": "#!/bin/sh\ncat diff-lines.txt 2>/dev/null || echo 40\n",
        "sync-base.sh": "#!/bin/sh\necho 'base_synced=clean'\nexit 0\n",
        "check-secrets.sh": "#!/bin/sh\necho 'secrets=none'\nexit 0\n",
        "capture-visual-proof.sh": "#!/bin/sh\nprintf 'PNG_PLACEHOLDER_1280x720_DESKTOP_MOBILE'\nexit 0\n",
    }
    for name, content in scripts.items():
        p = repo_dir / name
        p.write_text(content, encoding="utf-8")
        p.chmod(0o755)


def run_negative_compile_tests(roc: str) -> None:
    print("\n=== Negative compile checks (5 compiler-enforced guarantees) ===")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        shutil.copytree(PLAT, tmp_root / "platform")
        shutil.copytree(WORKFLOW, tmp_root / "workflow")
        wf = tmp_root / "workflow"

        def expect_fail(label: str, filename: str, old: str, new: str) -> None:
            p = wf / filename
            orig = p.read_text(encoding="utf-8")
            assert old in orig, f"pattern not found in {filename} for {label}"
            p.write_text(orig.replace(old, new, 1), encoding="utf-8")
            res = subprocess.run([roc, "check", "--no-cache", "main.roc"], cwd=wf, capture_output=True, text=True)
            p.write_text(orig, encoding="utf-8")
            assert res.returncode != 0, f"Expected compile error for {label}"
            first_err = next((ln for ln in (res.stdout + res.stderr).splitlines() if "ERROR" in ln or "missing" in ln.lower() or "does not" in ln.lower() or "TYPE" in ln), "compile error")
            print(f"  [PASS] {label}: rejected ({first_err.strip()})")

        expect_fail(
            "A) Missing handler branch (ArchVerify)",
            "main.roc",
            "\t\tArchVerify(p) =>\n\t\t\tmatch Loop.on_arch_verify!(p, wd)? {\n\t\t\t\tReviewCycle(x) => Ok(ReviewCycle(x))\n\t\t\t\tRework(x) => Ok(Rework(x))\n\t\t\t}\n",
            "",
        )
        expect_fail(
            "B) Skipping Phase 3 (Prove -> ReviewCycle)",
            "Loop.roc",
            "Ok(ArchCycle({",
            "Ok(ReviewCycle({",
        )
        expect_fail(
            "C) Auto-merge bypass (BabysitPr -> Merge)",
            "Loop.roc",
            "Ok(WaitMerge({",
            "Ok(Merge({",
        )
        expect_fail(
            "D) Undeclared project-owned skill (UnknownSkill)",
            "Loop.roc",
            "[Triage],",
            "[UnknownSkill],",
        )
        expect_fail(
            "E) Undeclared roster seat (UnknownSeat)",
            "Loop.roc",
            "Triager,",
            "UnknownSeat,",
        )


def run_walkthrough(adapter_name: str, spec) -> None:
    print(f"\n=== 24-activation deliver walkthrough (adapter={adapter_name}) ===")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        repo_dir = tmp_path / "repo"
        artifacts_dir = tmp_path / "artifacts"
        repo_dir.mkdir()
        artifacts_dir.mkdir()
        setup_demo_repo(repo_dir)

        tracker_db = tmp_path / "skill-telemetry.sqlite"
        tracker = SkillTracker(db_path=tracker_db, project_skills_dir=spec.skills_dir)

        if adapter_name == "fake":
            adapter: RuntimeAdapter = FakeRuntimeAdapter(wave_delay_s=0.12)
        else:
            adapter = T3CodeRuntimeAdapter(WORKFLOW / "roster.toml", dry_run=True, wave_delay_s=0.12)

        daemon = MockDaemon(spec, repo_dir, artifacts_dir, adapter, tracker)

        def step(state_obj: dict, cause: str = "entry") -> dict:
            nxt, ms = daemon.invoke(state_obj, cause)
            print(f"  {daemon.activation_seq:02d}. {state_obj['state']:16s} -> {nxt['state']:16s} ({ms:5.1f} ms)")
            return nxt

        # 0. Triage -> WaitTriage -> Owner approves -> Implement
        st = step({"state": "triage", "issue": "101", "attempt": "1"})
        assert st["state"] == "wait_triage"
        st = step({"state": "implement", "issue": "101", "branch": "factory/issue-101", "spec_artifact": st["decision_artifact"]}, "owner_approved_triage")
        assert st["state"] == "prove"

        # 1. Phase 2 Prove fails -> Rework -> Prove passes -> ArchCycle -> ArchVerify -> ReviewCycle
        st = step(st)
        assert st["state"] == "rework" and "phase2_gates_failed" in st["feedback"]
        st = step(st)
        assert st["state"] == "prove"
        st = step(st)
        assert st["state"] == "arch_cycle" and st["visual_artifact"].endswith(".png")
        st = step(st)
        assert st["state"] == "arch_verify"
        st = step(st)
        assert st["state"] == "review_cycle"

        # 2. Phase 4 ReviewCycle (PARALLEL 3-seat dispatchWave) -> SHOULD -> Rework -> Prove -> Arch -> Review (clean)
        st = step(st)
        assert st["state"] == "rework" and "SHOULD" in st["feedback"]
        st = step(st)
        st = step(st)
        st = step(st)
        st = step(st)
        assert st["state"] == "review_cycle"
        st = step(st)
        assert st["state"] == "sync_and_open_pr"

        # 3. Phase 5 SyncAndOpenPr -> WaitPr -> BabysitPr (pushback -> WIP + draft!) -> Rework -> ... -> WaitMerge
        st = step(st)
        assert st["state"] == "wait_pr"
        assert daemon.pr_draft is False and len(daemon.pr_attachments) == 1 and daemon.pr_attachments[0].endswith(".png")

        daemon.pending_pr_feedback = "Please tighten empty-input error message."
        daemon.feedback_digest = "fb-1"
        st = step({**st, "state": "babysit_pr"}, "pr_feedback")
        assert st["state"] == "rework" and st["wip"] == "true"
        assert daemon.pr_draft is True and daemon.pr_title.startswith("WIP:")

        st = step(st)  # rework -> prove
        st = step(st)  # prove -> arch_cycle
        st = step(st)  # arch_cycle -> arch_verify
        st = step(st)  # arch_verify -> review_cycle
        st = step(st)  # review_cycle -> sync_and_open_pr
        st = step(st)  # sync_and_open_pr -> wait_pr (un-WIP, draft=False!)
        assert st["state"] == "wait_pr" and daemon.pr_draft is False and not daemon.pr_title.startswith("WIP:")

        daemon.pending_pr_feedback = ""
        st = step({**st, "state": "babysit_pr"}, "checks_completed")
        assert st["state"] == "wait_merge"

        # 4. Stale merge approval rejected -> WIP + Rework; then live approval -> Merged!
        daemon.owner_approved_sha = "old-sha"
        daemon.owner_approved_feedback = "fb-1"
        stale = step({**st, "state": "merge"}, "owner_approved_merge")
        assert stale["state"] == "rework" and "stale_approval" in stale["feedback"] and daemon.pr_draft is True

        daemon.owner_approved_sha = daemon.head_sha
        daemon.owner_approved_feedback = daemon.feedback_digest
        merged = step({**st, "state": "merge"}, "owner_approved_merge")
        assert merged["state"] == "merged" and merged["merged_sha"].startswith("squash-")

        # 5. Verify true wall-clock parallelism on 3-seat dispatchWave (each seat sleeps 120ms; sequential would be >= 360ms)
        assert len(daemon.wave_wall_ms) == 3, f"expected 3 dispatchWave calls, got {daemon.wave_wall_ms}"
        for n_seats, w_ms in daemon.wave_wall_ms:
            assert n_seats == 3, f"expected 3 seats (>300 lines), got {n_seats}"
            assert w_ms < 280.0, f"expected parallel wave < 280ms (3 x 120ms sequential = 360ms), got {w_ms}ms"
        print(f"  [PASS] parallel dispatchWave verified: {daemon.wave_wall_ms} (all 3-seat waves < 280ms vs 360ms sequential)")

        # 6. Verify deterministic SkillTracker SQLite ledger
        stats = tracker.stats()
        total_inv = sum(r["invocations"] for r in stats)
        total_frict = sum(r["friction_events"] for r in stats)
        assert total_inv == 17, f"expected 17 deterministic skill invocations, got {total_inv}"
        assert total_frict >= 3, f"expected >= 3 workflow friction rows (gate/review/pushback), got {total_frict}"
        assert tracker.resolve(1, "abc1234") is True
        print(f"  [PASS] SkillTracker SQLite ledger verified: {len(stats)} skills, {total_inv} invocations, {total_frict} friction rows")

        if isinstance(adapter, T3CodeRuntimeAdapter):
            assert len(adapter.dispatched_requests) == 17
            assert all("--provider" in r["cmd"] and "--model" in r["cmd"] for r in adapter.dispatched_requests)
            print(f"  [PASS] T3CodeRuntimeAdapter built {len(adapter.dispatched_requests)} valid `t3 thread start` commands")


def verify_live_t3_db_reader(spec) -> None:
    db = default_t3_db_path()
    if not db.is_file():
        print("\n=== T3 DB live read-only probe skipped (statev2.sqlite not found) ===")
        return
    import sqlite3

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5.0)
    try:
        row = con.execute(
            "SELECT thread_id FROM orchestration_v2_projection_provider_turns ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    if not row:
        print("\n=== T3 DB live read-only probe skipped (no provider turns in statev2.sqlite) ===")
        return
    tid = row[0]
    tel = extract_t3_thread_telemetry(db, tid, spec.skills_dir)
    assert tel["found"], f"expected thread {tid} to be found in statev2.sqlite"
    print(
        f"\n=== Live read-only T3 DB telemetry probe ===\n"
        f"  [PASS] statev2.sqlite read-only extraction (thread={tid[:12]}...): input_tokens={tel['input_tokens']}, "
        f"output_tokens={tel['output_tokens']}, ambient_reads={len(tel['ambient_skill_reads'])}, "
        f"friction_rows={len(tel['friction'])}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full offline verification suite for Factory prototype.")
    parser.add_argument("--adapter", choices=["fake", "t3code-dry-run", "all"], default="all")
    args = parser.parse_args()

    roc = find_roc()
    spec = generate(WORKFLOW, check_only=False)
    generate(WORKFLOW, check_only=True)
    info = build_workflow(roc=roc, force=True)
    print(f"[build] {json.dumps(info)}")

    adapters = ["fake", "t3code-dry-run"] if args.adapter == "all" else [args.adapter]
    for ad in adapters:
        run_walkthrough(ad, spec)

    verify_live_t3_db_reader(spec)
    run_negative_compile_tests(roc)
    print("\nALL PROTOTYPE VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
