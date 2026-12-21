#!/usr/bin/env python3
"""
Factory Workflow Program — Full Working Prototype Daemon & CLI.

Dogfoods Factory's deterministic `deliver` Loop directly on this repository (or any git repo):
  - Codegen from `workflow/workflow.toml` + `workflow/roster.toml` + `skills/*/SKILL.md`
  - Compiled Roc `0.1.0-RC2` workflow binary on custom Zig `x86_64-linux-musl` platform
  - Inherited fd 3 framed JSON-RPC 2.0 channel with FD_CLOEXEC isolation
  - Real parallel review waves (`dispatchWave`) via T3 Code (`t3 thread start --wait --json`)
  - Deterministic project-owned skill tracking + read-only T3 `statev2.sqlite` telemetry
  - Real GitHub reads + real branch/PR/merge writes (with interactive Owner checkpoints and `--dry-run-github`)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from adapters import AgentTask, FakeRuntimeAdapter, RuntimeAdapter, T3CodeRuntimeAdapter
from codegen import CompiledSpec, ValidationError, describe_spec, generate, load_and_validate
from skill_tracker import SkillTracker, audit_t3_database, default_t3_db_path

ROOT = Path(__file__).resolve().parent
PLAT = ROOT / "platform"
WORKFLOW = ROOT / "workflow"
GATES = ROOT / "gates"
BIN = WORKFLOW / "default-loop.bin"
STRIPPED = WORKFLOW / "default-loop.stripped"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def find_roc() -> str:
    env_roc = os.environ.get("ROC_BIN")
    if env_roc:
        return env_roc
    which = shutil.which("roc")
    if which:
        return which
    sys.exit(
        "roc 0.1.0-RC2 binary not found on PATH; install roc 0.1.0-RC2 or set ROC_BIN=/path/to/roc"
    )


def repo_root_from(cwd: Path) -> Path:
    """Resolve the main git repository root (works from both main checkouts and linked worktrees)."""
    common_dir = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=str(cwd),
        text=True,
    ).strip()
    common_path = Path(common_dir)
    if common_path.name == ".git":
        return common_path.parent
    out = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(cwd),
        text=True,
    ).strip()
    return Path(out)


def state_root_for(repo_root: Path) -> Path:
    base = Path(
        os.environ.get("FACTORY_STATE_DIR")
        or (Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))) / "factory-proto")
    )
    return base / repo_root.name


def _ensure_musl_crt(target_dir: Path) -> None:
    """Auto-provision x86_64-linux-musl CRT/libc/compiler-rt archives via `zig cc` on fresh clones."""
    target_dir.mkdir(parents=True, exist_ok=True)
    needed = ("rcrt1.o", "libc.a", "libzigc.a", "libcompiler_rt.a")
    if all((target_dir / name).is_file() for name in needed):
        return
    with tempfile.TemporaryDirectory() as tmp:
        c_src = Path(tmp) / "stub.c"
        c_out = Path(tmp) / "stub"
        c_src.write_text("int main(void){return 0;}\n", encoding="utf-8")
        out = subprocess.check_output(
            ["zig", "cc", "-target", "x86_64-linux-musl", "-static", "-pie", "-v", str(c_src), "-o", str(c_out)],
            stderr=subprocess.STDOUT,
            text=True,
        )
        found: dict[str, Path] = {}
        for tok in out.split():
            p = Path(tok)
            if p.name in needed and p.is_file():
                found[p.name] = p
        missing = [name for name in needed if name not in found]
        if missing:
            raise RuntimeError(
                f"Could not locate musl link inputs ({', '.join(missing)}) from `zig cc -v` output"
            )
        for name in needed:
            shutil.copy2(found[name], target_dir / name)


def build_workflow(roc: str | None = None, force: bool = False) -> dict:
    roc_bin = roc or find_roc()
    spec = generate(WORKFLOW, check_only=False)

    musl_dir = PLAT / "targets/x64musl"
    _ensure_musl_crt(musl_dir)
    libhost = musl_dir / "libhost.a"
    zig_inputs = [PLAT / "host.zig"]
    zig_needed = force or not libhost.exists() or any(p.stat().st_mtime > libhost.stat().st_mtime for p in zig_inputs)
    zig_ms = 0.0
    if zig_needed:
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
                f"-femit-bin={libhost}",
            ],
            check=True,
        )
        zig_ms = (time.perf_counter() - t0) * 1000

    roc_inputs = list(WORKFLOW.glob("*.roc")) + list(PLAT.glob("*.roc")) + [libhost]
    roc_needed = force or not BIN.exists() or any(p.stat().st_mtime > BIN.stat().st_mtime for p in roc_inputs)
    roc_ms = 0.0
    if roc_needed:
        t0 = time.perf_counter()
        subprocess.run(
            [roc_bin, "build", "--no-cache", "--opt=speed", f"--output={BIN}", "main.roc"],
            cwd=WORKFLOW,
            check=True,
        )
        roc_ms = (time.perf_counter() - t0) * 1000
        subprocess.run(["strip", "-o", str(STRIPPED), str(BIN)], check=True)

    return {
        "workflow_digest": spec.workflow_digest,
        "zig_ms": round(zig_ms, 1),
        "libhost_bytes": libhost.stat().st_size,
        "roc_speed_ms": round(roc_ms, 1),
        "bin_bytes": BIN.stat().st_size,
        "stripped_bytes": STRIPPED.stat().st_size if STRIPPED.exists() else 0,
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


def _format_wave_response(outcomes: list) -> dict:
    """Return both structured `results` and flat indexed `r{i}_*` fields for Roc's Mediated.roc."""
    payload: dict = {"count": str(len(outcomes)), "results": []}
    for i, o in enumerate(outcomes):
        p = f"r{i}_"
        payload[f"{p}roster_entry"] = o.roster_entry
        payload[f"{p}status"] = o.status
        payload[f"{p}summary"] = o.summary
        payload[f"{p}artifact_path"] = o.artifact_path
        payload[f"{p}transcript_ref"] = o.transcript_ref
        payload["results"].append(
            {
                "roster_entry": o.roster_entry,
                "status": o.status,
                "summary": o.summary,
                "artifact_path": o.artifact_path,
                "transcript_ref": o.transcript_ref,
                "provider": o.provider,
                "resolved_model": o.resolved_model,
                "t3_thread_id": o.t3_thread_id,
                "t3_thread_link": o.t3_thread_link,
                "duration_ms": o.duration_ms,
            }
        )
    return payload


class FactoryDaemon:
    """
    Host-side Factory prototype daemon.
    Owns the Task worktree, artifacts directory, fd 3 RPC server, GitHub mediated ops,
    RuntimeAdapter dispatch/waves, and deterministic SkillTracker.
    """

    def __init__(
        self,
        *,
        spec: CompiledSpec,
        repo_root: Path,
        worktree_dir: Path,
        artifacts_dir: Path,
        task_state_path: Path,
        adapter: RuntimeAdapter,
        tracker: SkillTracker,
        task_data: dict,
        dry_run_github: bool = False,
        base_ref: str = "main",
    ) -> None:
        self.spec = spec
        self.repo_root = repo_root
        self.worktree_dir = worktree_dir
        self.artifacts_dir = artifacts_dir
        self.task_state_path = task_state_path
        self.adapter = adapter
        self.tracker = tracker
        self.task = task_data
        self.dry_run_github = dry_run_github
        self.base_ref = base_ref
        self._dedupe_cache: dict[str, dict] = {}
        self._logical_key_cache: dict[str, dict] = {}

    def save_task(self) -> None:
        self.task_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.task["updated_at"] = _iso_now()
        self.task_state_path.write_text(json.dumps(self.task, indent=2), encoding="utf-8")

    def _git_head_sha(self) -> str:
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(self.worktree_dir),
                text=True,
            ).strip()
        except subprocess.CalledProcessError:
            return getattr(self.adapter, "head_sha", "0000000")

    def _build_agent_task(self, act_id: str, state_name: str, req: dict) -> AgentTask:
        skills = tuple(req.get("skills", []))
        skill_files = {sk: self.spec.skills[sk].path for sk in skills if sk in self.spec.skills}
        skill_digests = {sk: f"sha256:{self.spec.skills[sk].sha256[:16]}" for sk in skills if sk in self.spec.skills}

        # Enrich prompt with real issue metadata if saved in artifacts dir.
        prompt = req.get("prompt", "")
        issue_json = self.artifacts_dir / "issue.json"
        if issue_json.is_file() and state_name in ("triage", "implement"):
            try:
                iss = json.loads(issue_json.read_text(encoding="utf-8"))
                prompt = (
                    f"Issue #{iss.get('number')}: {iss.get('title')}\n"
                    f"URL: {iss.get('url')}\n\n"
                    f"Issue body:\n{iss.get('body', '')}\n\n"
                    f"---\n{prompt}"
                )
            except json.JSONDecodeError:
                pass

        return AgentTask(
            activation_id=act_id,
            roster_entry=req["roster_entry"],
            prompt=prompt,
            required_output=req.get("required_output", ""),
            repo_dir=self.worktree_dir,
            artifacts_dir=self.artifacts_dir,
            skills=skills,
            skill_files=skill_files,
            skill_digests=skill_digests,
            state_name=state_name,
            task_id=self.task["task_id"],
        )

    def _record_outcome_telemetry(self, task: AgentTask, outcome) -> None:
        self.tracker.record_dispatch(
            task_id=self.task["task_id"],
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
            repo=self.repo_root.name,
            worktree=str(self.worktree_dir),
            duration_ms=outcome.duration_ms,
            outcome_status=outcome.status,
        )

    def handle_rpc(self, req: dict, act_id: str, state_name: str, call_counts: dict[str, int]) -> dict:
        method = req["method"]
        params = req.get("params", {})
        idem = req.get("idempotency_key", "")

        if idem and idem in self._dedupe_cache:
            return self._dedupe_cache[idem]

        # Enforce configurable per-activation call caps from workflow.toml (#13)
        cap_key_map = {
            "dispatchAgent": "dispatch_agent",
            "dispatchWave": "dispatch_wave",
            "push": "push",
            "openOrUpdatePR": "open_or_update_pr",
            "requestMerge": "request_merge",
            "trackerComment": "tracker_comment",
            "trackerCreateIssue": "tracker_create_issue",
        }
        cap_name = cap_key_map.get(method)
        if cap_name and cap_name in self.spec.mediated_caps:
            call_counts[method] = call_counts.get(method, 0) + 1
            if call_counts[method] > self.spec.mediated_caps[cap_name]:
                return {
                    "error": {
                        "code": "rate_limited",
                        "message": f"activation cap exceeded for {method} ({self.spec.mediated_caps[cap_name]})",
                    }
                }

        resp = self._dispatch_rpc_inner(method, params, act_id, state_name)
        if idem and "error" not in resp:
            self._dedupe_cache[idem] = resp
        return resp

    def _dispatch_rpc_inner(self, method: str, params: dict, act_id: str, state_name: str) -> dict:
        if method == "dispatchAgent":
            atask = self._build_agent_task(act_id, state_name, params)
            print(f"    -> dispatchAgent seat={atask.roster_entry} skills={list(atask.skills)}")
            outcome = self.adapter.dispatch(atask)
            self._record_outcome_telemetry(atask, outcome)
            link_note = f" link={outcome.t3_thread_link}" if outcome.t3_thread_link else ""
            print(
                f"       <- {outcome.status} ({outcome.provider}/{outcome.resolved_model}, "
                f"{outcome.duration_ms}ms){link_note}"
            )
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
            raw_reqs = params.get("requests", [])
            atasks = [self._build_agent_task(act_id, state_name, r) for r in raw_reqs]
            seats_desc = ", ".join(f"{t.roster_entry}({','.join(t.skills)})" for t in atasks)
            print(f"    -> dispatchWave PARALLEL [{len(atasks)} seats]: {seats_desc}")
            t0 = time.perf_counter()
            outcomes = self.adapter.dispatch_wave(atasks)
            wall_ms = int((time.perf_counter() - t0) * 1000)
            for atask, outcome in zip(atasks, outcomes):
                self._record_outcome_telemetry(atask, outcome)
                link_note = f" link={outcome.t3_thread_link}" if outcome.t3_thread_link else ""
                print(
                    f"       <- [{atask.roster_entry}] {outcome.status} "
                    f"({outcome.provider}/{outcome.resolved_model}, {outcome.duration_ms}ms){link_note}"
                )
            print(f"       == wave finished in {wall_ms}ms wall-clock")
            return _format_wave_response(outcomes)

        if method == "push":
            branch = self.task["branch"]
            if branch in ("main", "master", self.base_ref):
                return {"error": {"code": "not_approved", "message": f"refusing to push protected base branch {branch}"}}
            head_sha = self._git_head_sha()
            if self.dry_run_github:
                print(f"    -> [dry-run-github] push branch={branch} head={head_sha}")
                return {"branch": branch, "head_sha": head_sha}
            print(f"    -> git push -u origin {branch} (head={head_sha})")
            proc = subprocess.run(
                ["git", "push", "-u", "origin", branch],
                cwd=str(self.worktree_dir),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
            return {"branch": branch, "head_sha": head_sha}

        if method == "openOrUpdatePR":
            title = params.get("title", "")
            body = params.get("body", "")
            draft = bool(params.get("draft", False))
            attachments = list(params.get("attachments", []))
            for att in attachments:
                if not Path(att).resolve().is_relative_to(self.artifacts_dir.resolve()):
                    return {"error": {"code": "task_mismatch", "message": f"attachment outside artifacts dir: {att}"}}
            head_sha = self._git_head_sha()
            self.task["pr_draft"] = draft
            self.task["pr_title"] = title
            if self.dry_run_github:
                pr_num = self.task.get("pr_number") or "999"
                pr_url = f"https://github.com/dry-run/{self.repo_root.name}/pull/{pr_num}"
                self.task["pr_number"] = pr_num
                self.task["pr_url"] = pr_url
                print(f"    -> [dry-run-github] openOrUpdatePR #{pr_num} draft={draft} title={title!r}")
                return {"pr_number": pr_num, "pr_url": pr_url, "head_sha": head_sha}

            existing = self.task.get("pr_number", "")
            if not existing:
                # Check if a PR already exists for this branch
                chk = subprocess.run(
                    ["gh", "pr", "list", "--head", self.task["branch"], "--json", "number,url", "--limit", "1"],
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                )
                if chk.returncode == 0 and chk.stdout.strip():
                    arr = json.loads(chk.stdout)
                    if arr:
                        existing = str(arr[0]["number"])
                        self.task["pr_number"] = existing
                        self.task["pr_url"] = arr[0]["url"]

            if not existing:
                cmd = [
                    "gh",
                    "pr",
                    "create",
                    "--base",
                    self.base_ref,
                    "--head",
                    self.task["branch"],
                    "--title",
                    title,
                    "--body",
                    body,
                ]
                if draft:
                    cmd.append("--draft")
                proc = subprocess.run(cmd, cwd=str(self.worktree_dir), capture_output=True, text=True)
                if proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
                pr_url = proc.stdout.strip().splitlines()[-1]
                pr_num = pr_url.rstrip("/").split("/")[-1]
                self.task["pr_number"] = pr_num
                self.task["pr_url"] = pr_url
                print(f"    -> opened PR #{pr_num}: {pr_url}")
                return {"pr_number": pr_num, "pr_url": pr_url, "head_sha": head_sha}
            else:
                proc = subprocess.run(
                    ["gh", "pr", "edit", existing, "--title", title, "--body", body],
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
                # Flip draft status if requested
                ready_cmd = ["gh", "pr", "ready", existing] + (["--undo"] if draft else [])
                ready_proc = subprocess.run(ready_cmd, cwd=str(self.worktree_dir), capture_output=True, text=True)
                if ready_proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": f"gh pr ready failed: {ready_proc.stderr.strip()[:200]}"}}
                print(f"    -> updated PR #{existing} (draft={draft}): {self.task.get('pr_url', '')}")
                return {"pr_number": existing, "pr_url": self.task.get("pr_url", ""), "head_sha": head_sha}

        if method == "getPRStatus":
            since = params.get("since_feedback_digest", "")
            head_sha = self._git_head_sha()
            if self.dry_run_github:
                fb_digest = self.task.get("sim_feedback_digest", "fb-0")
                pending = self.task.get("sim_pending_feedback", "")
                new_fb = pending if (pending and since != fb_digest) else ""
                return {
                    "state": "open",
                    "head_sha": head_sha,
                    "base_sha": self.base_ref,
                    "checks_green": "true" if self.task.get("sim_checks_green", True) else "false",
                    "has_conflicts": "false",
                    "feedback_digest": fb_digest,
                    "new_feedback": new_fb,
                }
            pr_num = self.task.get("pr_number", "")
            if not pr_num:
                return {"error": {"code": "provider_failed", "message": "no PR open for this Task"}}
            proc = subprocess.run(
                [
                    "gh",
                    "pr",
                    "view",
                    pr_num,
                    "--json",
                    "state,headRefOid,baseRefName,mergeable,statusCheckRollup,comments,reviews",
                ],
                cwd=str(self.worktree_dir),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
            info = json.loads(proc.stdout)
            checks = info.get("statusCheckRollup") or []
            checks_green = all(
                (c.get("conclusion") in ("SUCCESS", "NEUTRAL", "SKIPPED") or c.get("state") == "SUCCESS")
                for c in checks
            )
            has_conflicts = info.get("mergeable") == "CONFLICTING"

            feedback_entries = []
            for r in info.get("reviews") or []:
                if r.get("state") in ("CHANGES_REQUESTED", "COMMENTED") and r.get("body"):
                    feedback_entries.append(f"{r.get('author', {}).get('login', 'reviewer')}:{r.get('body')}")
            for c in info.get("comments") or []:
                if c.get("body"):
                    feedback_entries.append(f"{c.get('author', {}).get('login', 'commenter')}:{c.get('body')}")
            fb_blob = "\n".join(feedback_entries)
            fb_digest = "fb-" + hashlib.sha256(fb_blob.encode("utf-8")).hexdigest()[:12]
            new_fb = feedback_entries[-1][:240] if (feedback_entries and since and since != fb_digest) else ""
            return {
                "state": str(info.get("state", "OPEN")).lower(),
                "head_sha": str(info.get("headRefOid", head_sha)),
                "base_sha": str(info.get("baseRefName", self.base_ref)),
                "checks_green": "true" if checks_green else "false",
                "has_conflicts": "true" if has_conflicts else "false",
                "feedback_digest": fb_digest,
                "new_feedback": new_fb,
            }

        if method == "requestMerge":
            status = self._dispatch_rpc_inner("getPRStatus", {"since_feedback_digest": ""}, act_id, state_name)
            if "error" in status:
                return status
            live_sha = status["head_sha"]
            live_fb = status["feedback_digest"]
            if (
                self.task.get("owner_approved_sha") != live_sha
                or self.task.get("owner_approved_feedback") != live_fb
            ):
                return {"error": {"code": "stale_approval", "message": "head_sha_or_feedback_changed_since_approval"}}
            if status["has_conflicts"] == "true":
                return {"error": {"code": "merge_conflict", "message": "pr_has_merge_conflicts"}}
            if status["checks_green"] != "true":
                return {"error": {"code": "checks_not_green", "message": "ci_checks_not_green"}}
            if self.dry_run_github:
                print(f"    -> [dry-run-github] squash merge PR #{self.task.get('pr_number')} at {live_sha}")
                return {"merged_sha": f"squash-{live_sha}"}
            proc = subprocess.run(
                ["gh", "pr", "merge", self.task["pr_number"], "--squash", "--match-head-commit", live_sha],
                cwd=str(self.worktree_dir),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
            return {"merged_sha": f"merged-{live_sha}"}

        if method == "trackerTransition":
            target_state = params.get("target_state", "")
            if self.dry_run_github:
                print(f"    -> [dry-run-github] trackerTransition issue #{self.task['issue']} -> {target_state}")
                return {"applied": target_state}
            if target_state == "closed":
                proc = subprocess.run(
                    ["gh", "issue", "close", str(self.task["issue"])],
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
            return {"applied": target_state}

        if method == "trackerComment":
            lkey = params.get("logical_key", "")
            if lkey and lkey in self._logical_key_cache:
                return self._logical_key_cache[lkey]
            body = params.get("body", "")
            if self.dry_run_github:
                print(f"    -> [dry-run-github] trackerComment #{self.task['issue']}: {body}")
                res = {"comment_id": f"dry-c-{len(self._logical_key_cache) + 1}"}
            else:
                proc = subprocess.run(
                    ["gh", "issue", "comment", str(self.task["issue"]), "--body", body],
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
                res = {"comment_id": proc.stdout.strip().splitlines()[-1]}
            if lkey:
                self._logical_key_cache[lkey] = res
            return res

        if method == "trackerCreateIssue":
            lkey = params.get("logical_key", "")
            if lkey and lkey in self._logical_key_cache:
                return self._logical_key_cache[lkey]
            title = params.get("title", "")
            body = params.get("body", "")
            if self.dry_run_github:
                print(f"    -> [dry-run-github] trackerCreateIssue: {title}")
                res = {"issue_number": "998"}
            else:
                proc = subprocess.run(
                    ["gh", "issue", "create", "--title", title, "--body", body],
                    cwd=str(self.worktree_dir),
                    capture_output=True,
                    text=True,
                )
                if proc.returncode != 0:
                    return {"error": {"code": "provider_failed", "message": proc.stderr.strip()[:240]}}
                url = proc.stdout.strip().splitlines()[-1]
                res = {"issue_number": url.rstrip("/").split("/")[-1]}
            if lkey:
                self._logical_key_cache[lkey] = res
            return res

        return {"error": {"code": "unknown_method", "message": method}}

    def run_activation(self, state_obj: dict, cause: str = "entry") -> dict:
        self.task["activation_seq"] = self.task.get("activation_seq", 0) + 1
        seq = self.task["activation_seq"]
        act_id = f"act-{self.task['task_id']}-{seq:03d}"
        state_name = state_obj["state"]
        call_counts: dict[str, int] = {}
        rpc_trace: list[str] = []

        parent_sock, child_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        os.set_inheritable(child_sock.fileno(), True)

        def rpc_server() -> None:
            try:
                while True:
                    hdr = recv_exact(parent_sock, 4)
                    if not hdr:
                        break
                    (length,) = struct.unpack(">I", hdr)
                    body = recv_exact(parent_sock, length)
                    if not body:
                        break
                    try:
                        req = json.loads(body.decode("utf-8"))
                        rpc_trace.append(req.get("method", "?"))
                        resp = self.handle_rpc(req, act_id, state_name, call_counts)
                    except Exception as exc:
                        resp = {"error": {"code": "provider_failed", "message": f"rpc_server_error:{exc}"}}
                    resp_bytes = json.dumps(resp, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                    parent_sock.sendall(struct.pack(">I", len(resp_bytes)) + resp_bytes)
            finally:
                parent_sock.close()

        srv = threading.Thread(target=rpc_server, daemon=True)
        srv.start()

        env = os.environ.copy()
        env["FACTORY_WORKDIR"] = str(self.worktree_dir)
        env["FACTORY_ARTIFACTS"] = str(self.artifacts_dir)
        env["FACTORY_GATES_DIR"] = str(GATES)
        env["FACTORY_BASE_REF"] = self.task.get("resolved_base_ref") or _resolve_base_ref(self.worktree_dir, self.base_ref)
        env["FACTORY_ACTIVATION_ID"] = act_id
        if self.dry_run_github:
            env["FACTORY_SKIP_FETCH"] = "1"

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
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        srv.join(timeout=5.0)

        if proc.returncode != 0:
            raise RuntimeError(
                f"Activation {act_id} ({state_name}) exited {proc.returncode}: "
                f"{stderr_b.decode('utf-8', errors='replace')}"
            )

        next_state = json.loads(stdout_b.decode("utf-8").strip())

        # Record workflow-level friction deterministically when transitioning back to Rework
        if next_state.get("state") == "rework":
            fb = next_state.get("feedback", "")
            if state_name == "prove":
                self.tracker.record_workflow_friction(self.task["task_id"], "gate_failed", fb)
            elif state_name == "arch_verify":
                fkind = "test_lock_violated" if "test_lock" in fb else "gate_failed"
                self.tracker.record_workflow_friction(self.task["task_id"], fkind, fb)
            elif state_name == "review_cycle":
                self.tracker.record_workflow_friction(self.task["task_id"], "review_blocker", fb)
            elif state_name == "babysit_pr":
                self.tracker.record_workflow_friction(self.task["task_id"], "owner_pushback", fb)

        self.task.setdefault("activations", []).append(
            {
                "activation_id": act_id,
                "ts": _iso_now(),
                "from": state_name,
                "to": next_state["state"],
                "duration_ms": elapsed_ms,
                "rpcs": rpc_trace,
            }
        )
        self.task["current_state"] = next_state
        self.save_task()
        return next_state


def _resolve_base_ref(repo_root: Path, base_ref: str) -> str:
    # Prefer origin/<base> so worktrees and three-dot diffs never lag behind a stale local branch.
    for cand in (f"origin/{base_ref}", base_ref, "HEAD"):
        chk = subprocess.run(
            ["git", "rev-parse", "--verify", cand],
            cwd=str(repo_root),
            capture_output=True,
        )
        if chk.returncode == 0:
            return cand
    return base_ref


def _ensure_worktree(state_root: Path, repo_root: Path, issue_num: str, base_ref: str) -> tuple[Path, str, str]:
    branch = f"factory/issue-{issue_num}"
    wt_dir = state_root / "worktrees" / f"issue-{issue_num}"
    resolved_base = _resolve_base_ref(repo_root, base_ref)
    if wt_dir.exists():
        return wt_dir, branch, resolved_base
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    # Reuse existing branch if present, else create from resolved base ref
    chk = subprocess.run(
        ["git", "show-ref", "--verify", f"refs/heads/{branch}"],
        cwd=str(repo_root),
        capture_output=True,
    )
    if chk.returncode == 0:
        cmd = ["git", "worktree", "add", str(wt_dir), branch]
    else:
        cmd = ["git", "worktree", "add", "-b", branch, str(wt_dir), resolved_base]
    subprocess.run(cmd, cwd=str(repo_root), check=True)
    return wt_dir, branch, resolved_base


def _fetch_issue(repo_root: Path, issue_num: str) -> dict:
    proc = subprocess.run(
        ["gh", "issue", "view", str(issue_num), "--json", "number,title,body,url,state,labels"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to fetch GitHub issue #{issue_num}: {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def _make_adapter(name: str, project_target: str | None) -> RuntimeAdapter:
    roster = WORKFLOW / "roster.toml"
    if name == "fake":
        return FakeRuntimeAdapter()
    if name == "t3code-dry-run":
        return T3CodeRuntimeAdapter(roster, dry_run=True, project_target=project_target)
    if name == "t3code":
        return T3CodeRuntimeAdapter(roster, dry_run=False, project_target=project_target)
    raise ValueError(f"Unknown adapter: {name}")


def _interactive_wait(daemon: FactoryDaemon) -> str | None:
    """
    Handle `wait` states interactively in the terminal.
    Returns the next activation cause string, or None to park and exit cleanly.
    """
    st = daemon.task["current_state"]
    sname = st["state"]

    if sname == "wait_triage":
        print("\n=== OWNER CHECKPOINT: WaitTriage ===")
        art = daemon.artifacts_dir / "triage-decision.json"
        if art.is_file():
            print(art.read_text(encoding="utf-8"))
        else:
            print(f"(triage artifact: {st.get('decision_artifact')})")
        while True:
            ans = input("\nDecision [a=approve->Implement / r=re-triage / x=abandon / p=park]: ").strip().lower()
            if ans == "a":
                daemon.task["current_state"] = {
                    "state": "implement",
                    "issue": st["issue"],
                    "branch": daemon.task["branch"],
                    "spec_artifact": st["decision_artifact"],
                }
                daemon.save_task()
                return "owner_approved_triage"
            if ans == "r":
                daemon.task["current_state"] = {"state": "triage", "issue": st["issue"], "attempt": "2"}
                daemon.save_task()
                return "owner_requested_retriage"
            if ans == "x":
                reason = input("Abandon reason: ").strip() or "owner_abandoned_at_triage"
                daemon.task["current_state"] = {"state": "abandoned", "issue": st["issue"], "reason": reason}
                daemon.save_task()
                return None
            if ans == "p":
                print(f"Parked at wait_triage. Resume later with: factory.py resume --issue {st['issue']}")
                return None

    if sname == "wait_pr":
        print(f"\n=== WAIT STATE: WaitPr (PR #{st.get('pr_number')} | {daemon.task.get('pr_url', '')}) ===")
        opts = "[c=check PR now (BabysitPr) / p=park]"
        if daemon.dry_run_github:
            opts = "[c=check PR now / f=simulate PR pushback / p=park]"
        while True:
            ans = input(f"Action {opts}: ").strip().lower()
            if ans == "c":
                daemon.task["current_state"] = {**st, "state": "babysit_pr"}
                daemon.save_task()
                return "checks_completed"
            if ans == "f" and daemon.dry_run_github:
                fb = input("Simulated PR feedback: ").strip() or "Please add an edge-case test."
                daemon.task["sim_pending_feedback"] = fb
                daemon.task["sim_feedback_digest"] = "fb-" + hashlib.sha256(fb.encode()).hexdigest()[:8]
                daemon.task["current_state"] = {**st, "state": "babysit_pr"}
                daemon.save_task()
                return "pr_feedback"
            if ans == "p":
                print(f"Parked at wait_pr. Resume later with: factory.py resume --issue {st['issue']}")
                return None

    if sname == "wait_merge":
        print(f"\n=== OWNER MERGE CHECKPOINT: WaitMerge ===")
        print(f"  PR:              #{st.get('pr_number')} ({daemon.task.get('pr_url', '')})")
        print(f"  Bound head_sha:  {st.get('head_sha')}")
        print(f"  Feedback digest: {st.get('feedback_digest')}")
        while True:
            ans = input("Decision [m=approve merge / r=rework / x=abandon / p=park]: ").strip().lower()
            if ans == "m":
                daemon.task["owner_approved_sha"] = st["head_sha"]
                daemon.task["owner_approved_feedback"] = st["feedback_digest"]
                daemon.task["current_state"] = {**st, "state": "merge"}
                daemon.save_task()
                return "owner_approved_merge"
            if ans == "r":
                fb = input("Rework feedback: ").strip() or "Owner requested rework before merge."
                daemon.task["current_state"] = {
                    "state": "rework",
                    "issue": st["issue"],
                    "branch": st["branch"],
                    "spec_artifact": st["spec_artifact"],
                    "feedback": fb,
                    "round": "1",
                    "pr_number": st["pr_number"],
                    "wip": "true",
                }
                daemon.save_task()
                return "owner_requested_rework"
            if ans == "x":
                reason = input("Abandon reason: ").strip() or "owner_abandoned_at_merge"
                daemon.task["current_state"] = {"state": "abandoned", "issue": st["issue"], "reason": reason}
                daemon.save_task()
                return None
            if ans == "p":
                print(f"Parked at wait_merge. Resume later with: factory.py resume --issue {st['issue']}")
                return None

    return None


def _run_loop(daemon: FactoryDaemon) -> None:
    cause = "entry"
    while True:
        cur = daemon.task["current_state"]
        sname = cur["state"]
        st_def = daemon.spec.states[sname]

        if st_def.kind == "terminal":
            print(f"\n=== TERMINAL STATE: {sname} ({st_def.disposition}) ===")
            print(json.dumps(cur, indent=2))
            return

        if st_def.kind == "wait":
            next_cause = _interactive_wait(daemon)
            if next_cause is None:
                return
            cause = next_cause
            continue

        print(f"\n[{sname}] running Roc activation (digest={daemon.spec.workflow_digest})...")
        nxt = daemon.run_activation(cur, cause=cause)
        print(f"[{sname}] -> {nxt['state']}")
        cause = "entry"


def cmd_run_or_resume(args: argparse.Namespace, is_resume: bool) -> None:
    issue_num = str(args.issue).strip()
    if not re.fullmatch(r"\d+", issue_num):
        sys.exit(f"Invalid --issue value {issue_num!r}: expected a positive integer")

    repo_root = repo_root_from(Path.cwd())
    state_root = state_root_for(repo_root)
    build_info = build_workflow()
    spec = load_and_validate(WORKFLOW / "workflow.toml", WORKFLOW / "roster.toml")

    task_state_path = state_root / "tasks" / f"issue-{issue_num}.json"
    artifacts_dir = state_root / "artifacts" / f"issue-{issue_num}"
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    dry_run_github = bool(args.dry_run_github)

    if is_resume:
        if not task_state_path.is_file():
            sys.exit(f"No saved Task found for issue #{issue_num} at {task_state_path}")
        task_data = json.loads(task_state_path.read_text(encoding="utf-8"))
        saved_dry = bool(task_data.get("dry_run_github", False))
        if saved_dry and not dry_run_github:
            print("[factory] Preserving dry_run_github=True from saved Task (pass `run --reset` to switch to live GitHub).")
            dry_run_github = True
        wt_dir = Path(task_data["worktree"])
        base_ref = task_data.get("base_ref", args.base)
    else:
        if task_state_path.is_file() and not args.reset:
            print(f"[factory] Existing Task found for issue #{issue_num}; resuming (pass --reset to start fresh).")
            task_data = json.loads(task_state_path.read_text(encoding="utf-8"))
            saved_dry = bool(task_data.get("dry_run_github", False))
            if saved_dry and not dry_run_github:
                print("[factory] Preserving dry_run_github=True from saved Task (pass --reset to switch to live GitHub).")
                dry_run_github = True
            wt_dir = Path(task_data["worktree"])
            base_ref = task_data.get("base_ref", args.base)
        else:
            issue_info = _fetch_issue(repo_root, issue_num)
            (artifacts_dir / "issue.json").write_text(json.dumps(issue_info, indent=2), encoding="utf-8")
            wt_dir, branch, resolved_base = _ensure_worktree(state_root, repo_root, issue_num, args.base)
            base_ref = args.base
            task_data = {
                "task_id": f"issue-{issue_num}",
                "issue": issue_num,
                "issue_title": issue_info.get("title", ""),
                "issue_url": issue_info.get("url", ""),
                "branch": branch,
                "base_ref": base_ref,
                "resolved_base_ref": resolved_base,
                "dry_run_github": dry_run_github,
                "worktree": str(wt_dir),
                "artifacts_dir": str(artifacts_dir),
                "workflow_digest": spec.workflow_digest,
                "created_at": _iso_now(),
                "activation_seq": 0,
                "activations": [],
                "current_state": {"state": spec.entry, "issue": issue_num, "attempt": "1"},
            }
            print(f"[factory] Issue #{issue_num}: {issue_info.get('title')}")
            print(f"[factory] Worktree: {wt_dir} (branch {branch})")
            print(f"[factory] Artifacts: {artifacts_dir}")

    print(
        f"[factory] workflow={spec.workflow_id} digest={build_info['workflow_digest']} "
        f"adapter={args.adapter} dry_run_github={dry_run_github}"
    )

    project_target = str(repo_root)
    adapter = _make_adapter(args.adapter, project_target=project_target)
    tracker = SkillTracker(
        db_path=state_root / "skill-telemetry.sqlite",
        t3_db_path=default_t3_db_path(),
        project_skills_dir=spec.skills_dir,
    )
    daemon = FactoryDaemon(
        spec=spec,
        repo_root=repo_root,
        worktree_dir=wt_dir,
        artifacts_dir=artifacts_dir,
        task_state_path=task_state_path,
        adapter=adapter,
        tracker=tracker,
        task_data=task_data,
        dry_run_github=dry_run_github,
        base_ref=base_ref,
    )
    daemon.save_task()
    _run_loop(daemon)


def cmd_status(args: argparse.Namespace) -> None:
    state_root = state_root_for(repo_root_from(Path.cwd()))
    tasks_dir = state_root / "tasks"
    if not tasks_dir.exists():
        print("No prototype Tasks recorded yet.")
        return
    files = [tasks_dir / f"issue-{args.issue}.json"] if args.issue else sorted(tasks_dir.glob("issue-*.json"))
    for f in files:
        if not f.is_file():
            print(f"Task not found: {f}")
            continue
        d = json.loads(f.read_text(encoding="utf-8"))
        st = d.get("current_state", {})
        print(
            f"Task {d['task_id']} | state={st.get('state')} | branch={d.get('branch')} | "
            f"dry_run_gh={d.get('dry_run_github', False)} | "
            f"activations={len(d.get('activations', []))} | pr={d.get('pr_url') or '-'}"
        )
        if args.issue:
            for act in d.get("activations", []):
                print(
                    f"  {act['activation_id']}  {act['from']:16s} -> {act['to']:16s}  "
                    f"{act['duration_ms']:6.1f}ms  rpcs={act['rpcs']}"
                )


def cmd_skills(args: argparse.Namespace) -> None:
    state_root = state_root_for(repo_root_from(Path.cwd()))
    db_path = args.db or (state_root / "skill-telemetry.sqlite")
    if args.skills_cmd == "audit-t3":
        rep = audit_t3_database(default_t3_db_path(), since_iso=args.since)
        print(json.dumps(rep, indent=2))
        return

    tracker = SkillTracker(db_path=db_path)
    if args.skills_cmd == "stats":
        rows = tracker.stats()
        if not rows:
            print("No skill invocations logged yet.")
            return
        print(f"{'SKILL':20s} {'DIGEST':23s} {'RUNS':>5s} {'FRICT':>6s} {'FIXED':>6s} {'AVG_MS':>8s} {'IN_TOK':>9s} {'OUT_TOK':>8s}")
        for r in rows:
            print(
                f"{r['skill']:20s} {r['skill_digest']:23s} {r['invocations']:5d} "
                f"{r['friction_events']:6d} {r['resolved']:6d} {r['avg_ms']:8.1f} "
                f"{r['input_tokens']:9d} {r['output_tokens']:8d}"
            )
    elif args.skills_cmd == "show":
        rows = tracker.show(limit=args.limit, skill=args.skill, unresolved_only=args.unresolved)
        print(json.dumps(rows, indent=2))
    elif args.skills_cmd == "resolve":
        ok = tracker.resolve(args.id, args.commit)
        print(f"resolved={ok} id={args.id} commit={args.commit}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Factory workflow-program prototype CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cg = sub.add_parser("codegen", help="Validate workflow.toml/roster.toml/skills and generate Roc bindings.")
    p_cg.add_argument("--check", action="store_true")

    p_desc = sub.add_parser("describe", help="Render the compiled state graph, seats, and pinned skills.")
    p_desc.add_argument("--json", action="store_true")

    p_bld = sub.add_parser("build", help="Run codegen + Zig platform host + Roc workflow binary build.")
    p_bld.add_argument("--force", action="store_true")

    for name in ("run", "resume"):
        p = sub.add_parser(name, help=f"{'Start or resume' if name == 'run' else 'Resume'} a Task for a GitHub issue.")
        p.add_argument("--issue", required=True, help="GitHub issue number")
        p.add_argument("--adapter", choices=["t3code", "t3code-dry-run", "fake"], default="t3code")
        p.add_argument("--dry-run-github", action="store_true", help="Simulate GitHub writes (push, PR, comments, merge)")
        p.add_argument("--base", default="main", help="Base git ref (default: main)")
        if name == "run":
            p.add_argument("--reset", action="store_true", help="Reset saved Task state and start from entry")

    p_st = sub.add_parser("status", help="Inspect Task state and activation history.")
    p_st.add_argument("--issue", help="Optional issue number for full activation log")

    p_sk = sub.add_parser("skills", help="Deterministic skill invocation telemetry (stats, show, audit-t3, resolve).")
    p_sk.add_argument("--db", type=Path, help="Override skill telemetry SQLite path")
    sk_sub = p_sk.add_subparsers(dest="skills_cmd", required=True)
    sk_sub.add_parser("stats", help="Per-skill invocation, friction, token, and resolution counts.")
    p_show = sk_sub.add_parser("show", help="Show recent skill invocations and attached friction rows.")
    p_show.add_argument("--skill")
    p_show.add_argument("--unresolved", action="store_true")
    p_show.add_argument("--limit", type=int, default=20)
    p_aud = sk_sub.add_parser("audit-t3", help="Read-only audit of ~/.t3/userdata/statev2.sqlite skill loads vs skill-log.")
    p_aud.add_argument("--since", default="2026-12-01")
    p_res = sk_sub.add_parser("resolve", help="Mark a skill invocation row resolved by a fix commit.")
    p_res.add_argument("--id", type=int, required=True)
    p_res.add_argument("--commit", required=True)

    args = parser.parse_args()
    try:
        if args.cmd == "codegen":
            spec = generate(WORKFLOW, check_only=args.check)
            print(f"[codegen] ok: {len(spec.states)} states, {len(spec.seats)} seats, {len(spec.skills)} skills, digest={spec.workflow_digest}")
        elif args.cmd == "describe":
            spec = load_and_validate(WORKFLOW / "workflow.toml", WORKFLOW / "roster.toml")
            print(describe_spec(spec, as_json=args.json))
        elif args.cmd == "build":
            info = build_workflow(force=args.force)
            print(json.dumps(info, indent=2))
        elif args.cmd == "run":
            cmd_run_or_resume(args, is_resume=False)
        elif args.cmd == "resume":
            cmd_run_or_resume(args, is_resume=True)
        elif args.cmd == "status":
            cmd_status(args)
        elif args.cmd == "skills":
            cmd_skills(args)
    except ValidationError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
