#!/usr/bin/env python3
"""
Throwaway prototype driver for Factory's default Loop in Roc 0.1.0-RC2 on a custom Zig platform (#17).

Proves end-to-end, strictly offline:
  1. Compiles platform/host.zig -> libhost.a (x86_64-linux-musl) with Zig.
  2. Compiles workflow/main.roc -> static-PIE ELF with `roc build --no-cache --opt=speed`.
  3. Runs a mock Go-daemon simulator speaking 4-byte big-endian length-prefixed JSON-RPC 2.0
     over a real inherited bidirectional Unix socketpair on fd 3.
  4. Proves FD_CLOEXEC: the repo's `./run-tests.sh` subprocess checks `/proc/self/fd/3` and fails
     if fd 3 leaked.
  5. Walks a Task through the full Loop:
       Triage -> WaitTriage (Owner approves) -> Implement -> Gate (fails!) -> Rework ->
       Gate (passes!) -> Review -> OpenPr -> WaitPr (PR comment arrives!) -> CheckPr ->
       Rework -> Gate -> Review -> OpenPr -> WaitPr (checks green, clean) -> CheckPr ->
       WaitMerge (Owner approves) -> Merge (stale_approval -> Rework? or clean merge!) -> Merged.
  6. Runs two negative compile-gate checks via `roc check`: missing handler + undeclared target.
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
    # 1. Build Zig libhost.a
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

    # 2. Build Roc workflow binary strictly offline (no remote packages)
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
    """Simulates Factory's Go daemon: owns worktree, artifacts, fd 3 RPC, and wait states."""

    def __init__(self, repo_dir: Path, artifacts_dir: Path):
        self.repo_dir = repo_dir
        self.artifacts_dir = artifacts_dir
        self.head_sha = "111aaaa"
        self.pr_number = "42"
        self.feedback_digest = "fb-0"
        self.pending_pr_feedback = ""
        self.checks_green = True
        self.has_conflicts = False
        self.owner_approved_sha = ""
        self.owner_approved_feedback = ""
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
                p.write_text('{"acceptance_criteria":["tests pass","fd 3 cloexec holds"]}\n')
                return {"status": "completed", "summary": "triaged", "artifact_path": str(p), "transcript_ref": "tx-1"}
            if seat == "implementer":
                # First implement leaves tests failing; rework fixes tests_pass.flag
                if "Address feedback" in prompt:
                    (self.repo_dir / "tests_pass.flag").write_text("fixed\n")
                    self.head_sha = "222bbbb" if self.head_sha == "111aaaa" else "333cccc"
                    return {"status": "completed", "summary": "addressed feedback", "artifact_path": "", "transcript_ref": "tx-rework"}
                return {"status": "completed", "summary": "initial impl", "artifact_path": "", "transcript_ref": "tx-impl"}
            if seat.startswith("reviewer-"):
                return {"status": "completed", "summary": "APPROVE", "artifact_path": "", "transcript_ref": f"tx-{seat}"}
            return {"status": "refused", "summary": "unknown seat", "artifact_path": "", "transcript_ref": ""}

        if method == "push":
            return {"branch": "factory/issue-101", "head_sha": self.head_sha}

        if method == "openOrUpdatePR":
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
                    rpc_calls_this_act.append((req["method"], req.get("idempotency_key"), res))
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
        print(f"[{act_id}] {state_dict['state']:<10} -> {out['state']:<11} ({ms:.1f} ms)  rpcs={[m for m,_,_ in rpc_calls_this_act]}")
        for m, idem, res in rpc_calls_this_act:
            tag = f"ERR:{res['error']['code']}" if "error" in res else "OK"
            print(f"    fd3 RPC  {m:<18} key={idem:<34} -> {tag}")
        return out


def run_negative_compile_checks(roc: str) -> None:
    print("\n=== Negative compile checks (`roc check --no-cache`) ===")
    main_p = WORKFLOW / "main.roc"
    loop_p = WORKFLOW / "Loop.roc"
    main_orig = main_p.read_text()
    loop_orig = loop_p.read_text()
    try:
        # Check A: remove Merge branch from dispatch!
        broken_main = main_orig.replace(
            """\t\tMerge(p) =>
\t\t\tmatch Loop.on_merge!(p, wd)? {
\t\t\t\tMerged(x) => Ok(Merged(x))
\t\t\t\tRework(x) => Ok(Rework(x))
\t\t\t\tWaitMerge(x) => Ok(WaitMerge(x))
\t\t\t}""",
            "",
        )
        main_p.write_text(broken_main)
        r = subprocess.run([roc, "check", "--no-cache", "--no-color", "main.roc"], cwd=WORKFLOW, capture_output=True, text=True)
        print(f"A) Missing handler branch -> exit={r.returncode}")
        print("\n".join((r.stdout + r.stderr).splitlines()[:14]))
        main_p.write_text(main_orig)

        # Check B: make on_implement! return undeclared target Merged(...)
        broken_loop = loop_orig.replace(
            "Completed => Ok(Gate({ issue: p.issue, branch: p.branch, round: 1 }))",
            'Completed => Ok(Merged({ issue: p.issue, pr_number: "0", merged_sha: "illegal" }))',
        )
        loop_p.write_text(broken_loop)
        r = subprocess.run([roc, "check", "--no-cache", "--no-color", "main.roc"], cwd=WORKFLOW, capture_output=True, text=True)
        print(f"\nB) Undeclared target (Implement -> Merged) -> exit={r.returncode}")
        print("\n".join((r.stdout + r.stderr).splitlines()[:14]))
    finally:
        main_p.write_text(main_orig)
        loop_p.write_text(loop_orig)


def main() -> None:
    roc = find_roc()
    print("=== Building custom Zig Factory platform + Roc default Loop (offline) ===")
    metrics = build(roc)
    print(
        f"zig_build={metrics['zig_ms']}ms  libhost.a={metrics['libhost_bytes']//1024}KiB  "
        f"roc_speed_build={metrics['roc_speed_ms']}ms  "
        f"elf={metrics['bin_bytes']//1024}KiB (stripped={metrics['stripped_bytes']//1024}KiB)"
    )

    with tempfile.TemporaryDirectory(prefix="factory-proto-") as tmp:
        repo = Path(tmp) / "repo"
        artifacts = Path(tmp) / "artifacts"
        repo.mkdir()
        artifacts.mkdir()

        # Repo test script: explicitly verifies fd 3 did NOT leak (FD_CLOEXEC), then checks tests_pass.flag
        test_script = repo / "run-tests.sh"
        test_script.write_text(
            "#!/bin/sh\n"
            "if [ -e /proc/self/fd/3 ]; then\n"
            "  echo 'SECURITY_FAIL: fd 3 leaked into child process!' >&2\n"
            "  exit 99\n"
            "fi\n"
            "if [ -f tests_pass.flag ]; then\n"
            "  echo 'ALL TESTS PASSED (fd 3 closed)'\n"
            "  exit 0\n"
            "fi\n"
            "echo 'unit test failed: missing tests_pass.flag' >&2\n"
            "exit 1\n"
        )
        test_script.chmod(0o755)

        daemon = MockDaemon(repo, artifacts)
        print("\n=== Running end-to-end Default Loop over inherited fd 3 ===")

        # 1. Triage -> WaitTriage
        s = daemon.invoke({"state": "triage", "issue": "101", "attempt": "1"})
        assert s["state"] == "wait_triage"
        print(f"    (parked in wait_triage; channel closed; Owner approves {s['decision_artifact']})")

        # 2. Owner approves -> Implement -> Gate -> Rework (tests fail!) -> Gate (tests pass!) -> Review -> OpenPr -> WaitPr
        s = {"state": "implement", "issue": "101", "branch": "factory/issue-101", "plan_artifact": s["decision_artifact"]}
        while s["state"] != "wait_pr":
            s = daemon.invoke(s)
        print(f"    (parked in wait_pr; channel closed; PR #{s['pr_number']}, digest={s['feedback_digest']})")

        # 3. Human leaves PR review comment -> wakes CheckPr -> routes to Rework -> Gate -> Review -> OpenPr -> WaitPr
        daemon.feedback_digest = "fb-1"
        daemon.pending_pr_feedback = "please add doc comment"
        s = daemon.invoke({**s, "state": "check_pr"}, cause="event:pr_feedback")
        assert s["state"] == "rework"
        daemon.pending_pr_feedback = ""  # addressed on next push
        while s["state"] != "wait_pr":
            s = daemon.invoke(s)

        # 4. Checks green, no new feedback -> CheckPr -> WaitMerge
        s = daemon.invoke({**s, "state": "check_pr"}, cause="event:checks_completed")
        assert s["state"] == "wait_merge"
        print(f"    (parked in wait_merge; channel closed; head={s['head_sha']} digest={s['feedback_digest']})")

        # 5. Demonstrate stale-approval refusal before clean approval:
        print("    (Owner approved stale head; testing host-side stale_approval refusal...)")
        daemon.owner_approved_sha = "000stale"
        daemon.owner_approved_feedback = s["feedback_digest"]
        refused = daemon.invoke({**s, "state": "merge"}, cause="decision:approve")
        assert refused["state"] == "rework" and "stale_approval" in refused["feedback"]

        # 6. Now Owner approves exact live head_sha + feedback_digest -> Merge -> Merged!
        print("    (Owner approves live head_sha + feedback_digest -> clean squash merge)")
        daemon.owner_approved_sha = s["head_sha"]
        daemon.owner_approved_feedback = s["feedback_digest"]
        final = daemon.invoke({**s, "state": "merge"}, cause="decision:approve")
        assert final["state"] == "merged"

        print(f"\n=== Loop completed: {final} ===")
        print("Artifacts written outside git worktree:", sorted(p.name for p in artifacts.iterdir()))

    run_negative_compile_checks(roc)


if __name__ == "__main__":
    main()
