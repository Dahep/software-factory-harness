#!/usr/bin/env python3
"""
Throwaway prototype driver for Factory's deterministic `deliver` Default Loop in Roc 0.1.0-RC2
on a custom Zig platform (#17).

Proves end-to-end, strictly offline:
  1. Compiles platform/host.zig -> libhost.a (x86_64-linux-musl) with Zig.
  2. Compiles workflow/main.roc -> static-PIE ELF with `roc build --no-cache --opt=speed`.
  3. Runs a mock Go-daemon simulator speaking 4-byte big-endian length-prefixed JSON-RPC 2.0
     over a real inherited bidirectional Unix socketpair on fd 3.
  4. Proves FD_CLOEXEC: `./run-gates.sh` fails if `/proc/self/fd/3` exists in child processes.
  5. Walks a Task through all 6 `deliver` phases + Triage + Merge:
       Triage -> WaitTriage (Owner approves)
       -> Phase 1 Implement
       -> Phase 2 Prove (fails!) -> Rework -> Prove (passes!)
       -> Phase 3 ArchCycle (fresh context) -> ArchVerify (test-hash lock + re-gate)
       -> Phase 4 ReviewCycle (diff+spec assert, >300-line runner-contrast, SHOULD -> Rework -> re-prove -> clean)
       -> Phase 5 SyncAndOpenPr (sync-base, secret scan, push, real PR Summary/Evidence/Merge Danger)
       -> Phase 6 WaitPr -> BabysitPr (human pushback -> IMMEDIATE WIP+draft PR -> Rework -> ... -> ready PR -> WaitMerge)
       -> Merge (stale_approval -> WIP+Rework; live approval -> squash merge -> Merged).
  6. Runs three negative compile checks via `roc check`:
       A) Missing handler branch (`ArchVerify`)
       B) Trying to skip Phase 3 (`Prove` -> `ReviewCycle`)
       C) Trying to auto-merge (`BabysitPr` -> `Merge`)
"""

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

ROOT = Path(__file__).resolve().parent
PLAT = ROOT / "platform"
WORKFLOW = ROOT / "workflow"
BIN = WORKFLOW / "default-loop.bin"
STRIPPED = WORKFLOW / "default-loop.stripped"

DEFAULT_ROC = Path(
    "/home/dherrmann/.t3/userdata/providers/antigravity/"
    "ac0a3dfd6dddb20962cecff6ee5fe65e19d3923be20e52c5ab52ff877f7e4c32/"
    "antigravity-acp/brain/59ec8a61-97cb-4a0d-818a-c5d19b142373/"
    "scratch/lang-spike/tools/roc/roc-linux_x86_64-0.1.0-RC2/roc"
)


def find_roc() -> str:
    env_roc = os.environ.get("ROC_BIN")
    if env_roc:
        return env_roc
    which = shutil.which("roc")
    if which:
        return which
    if DEFAULT_ROC.exists():
        return str(DEFAULT_ROC)
    sys.exit("roc 0.1.0-RC2 binary not found; set ROC_BIN=/path/to/roc")


def build(roc: str) -> dict:
    t0 = time.perf_counter()
    subprocess.run(
        [
            "zig",
            "build-lib",
            str(PLAT / "host.zig"),
            "-target",
            "x86_64-linux-musl",
            "-O",
            "ReleaseSmall",
            "-fPIE",
            "-lc",
            f"-femit-bin={PLAT / 'targets/x64musl/libhost.a'}",
        ],
        check=True,
    )
    zig_ms = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    subprocess.run(
        [roc, "build", "--no-cache", "--opt=speed", f"--output={BIN}", "main.roc"],
        cwd=WORKFLOW,
        check=True,
    )
    roc_ms = (time.perf_counter() - t0) * 1000

    subprocess.run(["strip", "-o", str(STRIPPED), str(BIN)], check=True)
    return {
        "zig_ms": round(zig_ms, 1),
        "libhost_bytes": (PLAT / "targets/x64musl/libhost.a").stat().st_size,
        "roc_speed_ms": round(roc_ms, 1),
        "bin_bytes": BIN.stat().st_size,
        "stripped_bytes": STRIPPED.stat().st_size,
    }


def recv_exact(sock: socket.socket, n: int) -> bytes:
    chunks = []
    got = 0
    while got < n:
        part = sock.recv(n - got)
        if not part:
            return b""
        chunks.append(part)
        got += len(part)
    return b"".join(chunks)


class MockDaemon:
    """Simulates Factory's Go daemon: owns worktree, artifacts, fd 3 RPC, PR state, and wait states."""

    def __init__(self, repo_dir: Path, artifacts_dir: Path):
        self.repo_dir = repo_dir
        self.artifacts_dir = artifacts_dir
        self.head_sha = "111aaaa"
        self.pr_number = "42"
        self.pr_draft = False
        self.pr_title = ""
        self.pr_attachments = []
        self.feedback_digest = "fb-0"
        self.pending_pr_feedback = ""
        self.checks_green = True
        self.has_conflicts = False
        self.owner_approved_sha = ""
        self.owner_approved_feedback = ""
        self.review_round = 0
        self.activation_seq = 0
        self.rpc_log = []

    def handle_rpc(self, req: dict) -> dict:
        method = req["method"]
        params = req.get("params", {})
        idem = req.get("idempotency_key", "")
        self.rpc_log.append((method, idem, params))

        if method == "dispatchAgent":
            seat = params["roster_entry"]
            prompt = params["prompt"]
            if seat == "triager":
                p = self.artifacts_dir / "triage-decision.json"
                p.write_text('{"acceptance_criteria":["tests pass","fd 3 cloexec holds","no auto-merge"]}\n')
                return {"status": "completed", "summary": "triaged", "artifact_path": str(p), "transcript_ref": "tx-triage"}
            if seat == "runner-worker":
                if "Rework #" in prompt:
                    (self.repo_dir / "tests_pass.flag").write_text("fixed\n")
                    self.head_sha = f"sha-{self.activation_seq}"
                    return {"status": "completed", "summary": "reworked", "artifact_path": "", "transcript_ref": f"tx-rework-{self.activation_seq}"}
                return {"status": "completed", "summary": "phase1 tdd impl", "artifact_path": "", "transcript_ref": "tx-impl"}
            if seat == "arch-refactorer":
                # Behavior-preserving refactor: does NOT touch test_suite.txt (passes test lock)
                return {"status": "completed", "summary": "refactored(+12/-28,aligned-glossary)", "artifact_path": "", "transcript_ref": f"tx-arch-{self.activation_seq}"}
            if seat == "diff-reviewer":
                self.review_round += 1
                if self.review_round == 1:
                    return {"status": "completed", "summary": "SHOULD(R1:check-nil-guard)", "artifact_path": "", "transcript_ref": "tx-sec-1"}
                return {"status": "completed", "summary": "OK(0-blockers,0-shoulds,1-nit)", "artifact_path": "", "transcript_ref": f"tx-sec-{self.review_round}"}
            if seat == "runner-review":
                return {"status": "completed", "summary": "OK(spec-faithful)", "artifact_path": "", "transcript_ref": f"tx-spec-{self.review_round}"}
            if seat == "runner-contrast":
                return {"status": "completed", "summary": "OK(net=-16-lines)", "artifact_path": "", "transcript_ref": f"tx-struct-{self.review_round}"}
            return {"status": "refused", "summary": "unknown seat", "artifact_path": "", "transcript_ref": ""}

        if method == "push":
            return {"branch": "factory/issue-101", "head_sha": self.head_sha}

        if method == "openOrUpdatePR":
            self.pr_draft = bool(params.get("draft", False))
            self.pr_title = params.get("title", "")
            self.pr_attachments = list(params.get("attachments", []))
            # Host-side verification: every attachment must live inside the Task's artifacts dir
            for att in self.pr_attachments:
                if not str(Path(att).resolve()).startswith(str(self.artifacts_dir.resolve())):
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
            return {"applied": f"{params.get('target_state')}:{params.get('label')}"}

        if method == "trackerComment":
            return {"comment_id": f"cmt-{len(self.rpc_log)}"}

        if method == "trackerCreateIssue":
            return {"issue_number": "102"}

        return {"error": {"code": "unknown_op", "message": method}}

    def invoke(self, state_dict: dict, cause: str = "entry") -> dict:
        self.activation_seq += 1
        act_id = f"act-{self.activation_seq}"
        payload = {"activation_id": act_id, "cause": cause, **state_dict}
        raw_in = json.dumps(payload, separators=(",", ":"))

        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        rpc_calls_this_act = []

        def serve_fd3():
            try:
                while True:
                    hdr = recv_exact(parent_sock, 4)
                    if not hdr:
                        break
                    (length,) = struct.unpack(">I", hdr)
                    body = recv_exact(parent_sock, length)
                    req = json.loads(body.decode("utf-8"))
                    res = self.handle_rpc(req)
                    rpc_calls_this_act.append((req["method"], req.get("idempotency_key"), req.get("params", {}), res))
                    if "error" in res:
                        resp_obj = {"jsonrpc": "2.0", "id": req["id"], "error": res["error"]}
                    else:
                        resp_obj = {"jsonrpc": "2.0", "id": req["id"], "result": res}
                    encoded = json.dumps(resp_obj, separators=(",", ":")).encode("utf-8")
                    parent_sock.sendall(struct.pack(">I", len(encoded)) + encoded)
            finally:
                parent_sock.close()

        t = threading.Thread(target=serve_fd3, daemon=True)
        t.start()

        def preexec():
            os.dup2(child_sock.fileno(), 3)
            os.set_inheritable(3, True)

        env = dict(
            os.environ,
            FACTORY_WORKDIR=str(self.repo_dir),
            FACTORY_ARTIFACTS=str(self.artifacts_dir),
            FACTORY_ACTIVATION_ID=act_id,
        )
        t0 = time.perf_counter()
        proc = subprocess.run(
            [str(STRIPPED)],
            input=raw_in.encode("utf-8"),
            capture_output=True,
            env=env,
            preexec_fn=preexec,
            close_fds=False,
        )
        ms = (time.perf_counter() - t0) * 1000
        child_sock.close()
        t.join(timeout=2)

        if proc.returncode != 0:
            raise RuntimeError(
                f"Activation {act_id} ({state_dict['state']}) exited {proc.returncode}:\n"
                f"stdout={proc.stdout.decode()}\nstderr={proc.stderr.decode()}"
            )

        out = json.loads(proc.stdout.decode("utf-8").strip())
        print(f"[{act_id:>6}] {state_dict['state']:<16} -> {out['state']:<16} ({ms:4.1f} ms)")
        for m, idem, params, res in rpc_calls_this_act:
            extra = ""
            if m == "dispatchAgent":
                extra = f" seat={params.get('roster_entry')}"
            elif m == "openOrUpdatePR":
                extra = f" draft={params.get('draft')} attachments={len(params.get('attachments', []))} title={params.get('title')!r}"
            tag = f"ERR:{res['error']['code']}" if "error" in res else "OK"
            print(f"         fd3 {m:<18} key={idem:<34} -> {tag}{extra}")
        return out


def make_exec(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def run_negative_compile_checks(roc: str) -> None:
    print("\n=== Negative compile checks (`roc check --no-cache`) ===")
    main_p = WORKFLOW / "main.roc"
    loop_p = WORKFLOW / "Loop.roc"
    main_orig = main_p.read_text()
    loop_orig = loop_p.read_text()
    try:
        # A) Delete ArchVerify handler branch -> non exhaustive match
        broken_main = main_orig.replace(
            """\t\tArchVerify(p) =>
\t\t\tmatch Loop.on_arch_verify!(p, wd)? {
\t\t\t\tReviewCycle(x) => Ok(ReviewCycle(x))
\t\t\t\tRework(x) => Ok(Rework(x))
\t\t\t}""",
            "",
        )
        main_p.write_text(broken_main)
        r = subprocess.run([roc, "check", "--no-cache", "--no-color", "main.roc"], cwd=WORKFLOW, capture_output=True, text=True)
        print(f"A) Missing handler branch (ArchVerify) -> exit={r.returncode}")
        print("\n".join((r.stdout + r.stderr).splitlines()[:12]))
        main_p.write_text(main_orig)

        # B) Try to skip Phase 3: Prove returning ReviewCycle directly
        broken_loop = loop_orig.replace(
            "Ok(ArchCycle({",
            "Ok(ReviewCycle({ arch_summary: \"skipped\",",
            1,
        )
        loop_p.write_text(broken_loop)
        r = subprocess.run([roc, "check", "--no-cache", "--no-color", "main.roc"], cwd=WORKFLOW, capture_output=True, text=True)
        print(f"\nB) Skipping Phase 3 (Prove -> ReviewCycle) -> exit={r.returncode}")
        print("\n".join((r.stdout + r.stderr).splitlines()[:10]))
        loop_p.write_text(loop_orig)

        # C) Try to auto-merge: BabysitPr returning Merge directly instead of WaitMerge
        broken_loop = loop_orig.replace("Ok(WaitMerge({", "Ok(Merge({", 1)
        loop_p.write_text(broken_loop)
        r = subprocess.run([roc, "check", "--no-cache", "--no-color", "main.roc"], cwd=WORKFLOW, capture_output=True, text=True)
        print(f"\nC) Auto-merge bypass (BabysitPr -> Merge) -> exit={r.returncode}")
        print("\n".join((r.stdout + r.stderr).splitlines()[:10]))
    finally:
        main_p.write_text(main_orig)
        loop_p.write_text(loop_orig)


def main() -> None:
    roc = find_roc()
    print("=== Building custom Zig Factory platform + deterministic `deliver` Loop (offline) ===")
    metrics = build(roc)
    print(
        f"zig_build={metrics['zig_ms']}ms  libhost.a={metrics['libhost_bytes']//1024}KiB  "
        f"roc_speed_build={metrics['roc_speed_ms']}ms  "
        f"elf={metrics['bin_bytes']//1024}KiB (stripped={metrics['stripped_bytes']//1024}KiB)"
    )

    with tempfile.TemporaryDirectory(prefix="factory-deliver-") as tmp:
        repo = Path(tmp) / "repo"
        artifacts = Path(tmp) / "artifacts"
        repo.mkdir()
        artifacts.mkdir()
        (repo / "test_suite.txt").write_text("assert(result == 42)\n")

        # Deterministic repo gate scripts (all run with FD_CLOEXEC on fd 3)
        make_exec(
            repo / "run-gates.sh",
            "#!/bin/sh\n"
            "if [ -e /proc/self/fd/3 ]; then echo 'SECURITY_FAIL: fd 3 leaked!' >&2; exit 99; fi\n"
            "if [ -f tests_pass.flag ]; then echo 'tests+lint+typecheck PASS (fd 3 closed)'; exit 0; fi\n"
            "echo 'unit test failed: missing tests_pass.flag' >&2; exit 1\n",
        )
        make_exec(repo / "check-diff.sh", "#!/bin/sh\necho 'diff --git a/app.go b/app.go'\nexit 0\n")
        make_exec(repo / "hash-tests.sh", "#!/bin/sh\nsha256sum test_suite.txt | cut -d' ' -f1\n")
        # > 300 lines triggers deterministic runner-contrast structure axis in Phase 4!
        make_exec(repo / "diff-added-lines.sh", "#!/bin/sh\necho 340\n")
        make_exec(repo / "capture-visual-proof.sh", "#!/bin/sh\necho 'PNG-SIMULATED-SCREENSHOT-BYTES'\nexit 0\n")
        make_exec(repo / "sync-base.sh", "#!/bin/sh\nexit 0\n")
        make_exec(repo / "check-secrets.sh", "#!/bin/sh\nexit 0\n")

        daemon = MockDaemon(repo, artifacts)
        print("\n=== Running full 6-phase deterministic `deliver` Loop over inherited fd 3 ===")

        # 0. Triage -> WaitTriage
        s = daemon.invoke({"state": "triage", "issue": "101", "attempt": "1"})
        assert s["state"] == "wait_triage"
        print(f"         (parked in wait_triage; channel closed; Owner approves {s['decision_artifact']})")

        # Phases 1 -> 2 (fails) -> Rework -> 2 (passes) -> 3a ArchCycle -> 3b ArchVerify ->
        # 4 ReviewCycle (SHOULD R1 + runner-contrast!) -> Rework -> 2 -> 3a -> 3b -> 4 (clean) -> 5 SyncAndOpenPr -> WaitPr
        s = {"state": "implement", "issue": "101", "branch": "factory/issue-101", "spec_artifact": s["decision_artifact"]}
        while s["state"] != "wait_pr":
            s = daemon.invoke(s)
        assert daemon.pr_draft is False and not daemon.pr_title.startswith("WIP:")
        assert len(daemon.pr_attachments) == 1 and daemon.pr_attachments[0].endswith(".png"), "Visual proof attachment missing!"
        print(f"         (parked in wait_pr; PR #{s['pr_number']} ready, draft={daemon.pr_draft}, attachments={daemon.pr_attachments}, digest={s['feedback_digest']})")

        # Phase 6: Human pushback arrives -> BabysitPr MUST immediately flip PR to draft=True + WIP: BEFORE Rework!
        daemon.feedback_digest = "fb-1"
        daemon.pending_pr_feedback = "drop the unused helper"
        s = daemon.invoke({**s, "state": "babysit_pr"}, cause="event:pr_feedback")
        assert s["state"] == "rework"
        assert daemon.pr_draft is True and daemon.pr_title.startswith("WIP:"), "WIP-on-pushback safety override violated!"
        print(f"         (WIP-on-pushback verified: draft={daemon.pr_draft}, title={daemon.pr_title!r})")

        # Rework -> Prove -> ArchCycle -> ArchVerify -> ReviewCycle -> SyncAndOpenPr (un-WIPs & marks ready!) -> WaitPr
        daemon.pending_pr_feedback = ""
        while s["state"] != "wait_pr":
            s = daemon.invoke(s)
        assert daemon.pr_draft is False and not daemon.pr_title.startswith("WIP:"), "PR was not restored to ready!"

        # Phase 6: CI green, clean -> BabysitPr -> WaitMerge (never auto-merges!)
        s = daemon.invoke({**s, "state": "babysit_pr"}, cause="event:checks_completed")
        assert s["state"] == "wait_merge"
        print(f"         (parked in wait_merge; head={s['head_sha']} digest={s['feedback_digest']})")

        # Stale-approval check -> flips back to WIP+draft and routes to Rework
        daemon.owner_approved_sha = "000stale"
        daemon.owner_approved_feedback = s["feedback_digest"]
        refused = daemon.invoke({**s, "state": "merge"}, cause="decision:approve")
        assert refused["state"] == "rework" and daemon.pr_draft is True

        # Live Owner approval -> Merge -> trackerTransition -> Merged
        daemon.owner_approved_sha = s["head_sha"]
        daemon.owner_approved_feedback = s["feedback_digest"]
        final = daemon.invoke({**s, "state": "merge"}, cause="decision:approve")
        assert final["state"] == "merged"

        print(f"\n=== Deliver Loop completed: {final} ===")
        print("Artifacts written outside git worktree:", sorted(p.name for p in artifacts.iterdir()))

    run_negative_compile_checks(roc)


if __name__ == "__main__":
    main()
