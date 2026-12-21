"""
T3 Code RuntimeAdapter (ADR-0002 seam).

Drives T3 Code via its documented CLI (`t3 thread start --wait --json`), resolving
harness-independent role seats from `workflow/roster.toml` into `(provider, model, options)`
and executing parallel review waves concurrently via `ThreadPoolExecutor`.

Modes:
  - `dry_run=False` (live): executes real `t3 thread start --wait --json` against the
    running local T3 Code server (or `--base-dir` when targeting a VM/isolated server).
  - `dry_run=True` (offline CI / `run_demo.py`): validates `roster.toml`, constructs the
    exact `t3 thread start` command + pinned project-owned skill prompt envelope, records
    the request, and simulates completion via `FakeRuntimeAdapter`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .base import AdapterCapabilities, AgentOutcome, AgentTask, RuntimeAdapter
from .fake import FakeRuntimeAdapter


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class T3CodeRuntimeAdapter(RuntimeAdapter):
    def __init__(
        self,
        roster_path: Path,
        dry_run: bool = False,
        t3_bin: str | None = None,
        base_dir: Path | None = None,
        project_target: str | None = None,
        wave_delay_s: float = 0.0,
        timeout_s: int = 900,
    ) -> None:
        self.roster = tomllib.loads(roster_path.read_text(encoding="utf-8"))
        self.dry_run = dry_run
        self.t3_bin = t3_bin or os.environ.get("T3_BIN") or shutil.which("t3") or "t3"
        self.base_dir = base_dir or (Path(os.environ["T3CODE_HOME"]) if "T3CODE_HOME" in os.environ else None)
        self.project_target = project_target
        self.timeout_s = timeout_s
        self.dispatched_requests: list[dict] = []
        self._lock = threading.Lock()
        self._sim = FakeRuntimeAdapter(wave_delay_s=wave_delay_s)

    @property
    def head_sha(self) -> str:
        return self._sim.head_sha

    @property
    def wave_timings(self) -> list[list[tuple[str, float, float]]]:
        return self._sim.wave_timings

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_kind="t3code",
            liveness="heartbeat",
            supports_parallel_wave=True,
            runs_inside_project_vm=False,
        )

    def _seat_candidates(self, seat_name: str) -> list[dict]:
        seats = self.roster.get("seats", {})
        if seat_name not in seats:
            raise KeyError(f"seat {seat_name!r} not declared in roster.toml")
        seat = seats[seat_name]
        primary = {
            "provider": seat["provider"],
            "model": seat["model"],
            "options": list(seat.get("options", [])),
            "role": seat.get("role", "general"),
        }
        fallbacks = [
            {
                "provider": fb["provider"],
                "model": fb["model"],
                "options": list(fb.get("options", [])),
                "role": seat.get("role", "general"),
            }
            for fb in seat.get("fallbacks", [])
        ]
        return [primary, *fallbacks]

    def _build_prompt(self, task: AgentTask) -> str:
        skill_lines = []
        for sk in task.skills:
            sk_path = task.skill_files.get(sk)
            sk_digest = task.skill_digests.get(sk, "")
            if sk_path:
                skill_lines.append(f"- `{sk}` (pinned `{sk_digest}`): read `{sk_path}`")
            else:
                skill_lines.append(f"- `{sk}`")

        skills_block = ""
        if skill_lines:
            skills_block = (
                "## Project-owned skills (MANDATORY)\n"
                "Read each project-owned SKILL.md below first and follow it strictly.\n"
                "Do NOT load ambient host skills outside this project.\n"
                + "\n".join(skill_lines)
                + "\n\n"
            )

        return (
            f"[Factory Task={task.task_id or 'local'} | Activation={task.activation_id} | "
            f"State={task.state_name} | Seat={task.roster_entry}]\n\n"
            f"## Workspace paths (strict boundary)\n"
            f"- Git worktree (`FACTORY_WORKDIR`): `{task.repo_dir}`\n"
            f"- Task artifacts directory (`FACTORY_ARTIFACTS`): `{task.artifacts_dir}`\n"
            f"- Required output: `{task.required_output}`\n"
            f"Run all repository commands inside `{task.repo_dir}` and write artifacts only under `{task.artifacts_dir}`.\n\n"
            f"{skills_block}"
            f"## Assignment\n{task.prompt}\n"
        )

    def _build_cli_cmd(self, task: AgentTask, candidate: dict) -> list[str]:
        target = self.project_target or str(task.repo_dir)
        title = f"Factory {task.task_id or 'task'} | {task.state_name or task.activation_id} | {task.roster_entry}"
        cmd = [self.t3_bin, "thread", "start"]
        if self.base_dir:
            cmd += ["--base-dir", str(self.base_dir)]
        cmd += [
            "--title",
            title,
            "--provider",
            candidate["provider"],
            "--model",
            candidate["model"],
        ]
        for opt in candidate.get("options", []):
            cmd += ["--option", opt]
        cmd += ["--wait", "--json", target, "-"]
        return cmd

    def dispatch_wave(self, tasks: list[AgentTask]) -> list[AgentOutcome]:
        if self.dry_run:
            # Record every request and prove concurrent execution via ThreadPoolExecutor.
            with ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
                futures = [pool.submit(self.dispatch, t) for t in tasks]
                return [f.result() for f in futures]
        return super().dispatch_wave(tasks)

    def _extract_summary_from_artifact(self, task: AgentTask, fallback_reply: str) -> tuple[str, str, str]:
        """Validate required output artifact (fail-closed for JSON contracts). Returns (status, summary, artifact_path)."""
        req_out = task.required_output.strip()
        if not req_out or req_out == "diff":
            one_line = " ".join(fallback_reply.strip().splitlines())[:400]
            return "completed", one_line or "completed", ""

        art_path = task.artifacts_dir / req_out
        if not art_path.is_file():
            if req_out.endswith(".json"):
                return "incomplete", f"missing_required_artifact:{req_out}", ""
            one_line = " ".join(fallback_reply.strip().splitlines())[:400]
            return "completed", one_line or f"completed (artifact {req_out} not found)", ""

        text = art_path.read_text(encoding="utf-8", errors="replace").strip()
        if art_path.suffix == ".json":
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                return "incomplete", f"malformed_json_artifact:{req_out}:{exc.msg}", str(art_path)
            if not isinstance(parsed, dict):
                return "incomplete", f"invalid_json_object:{req_out}", str(art_path)

            if req_out == "triage-decision.json":
                criteria = parsed.get("acceptance_criteria")
                if not isinstance(criteria, list) or not [c for c in criteria if isinstance(c, str) and c.strip()]:
                    return "incomplete", "triage_missing_nonempty_acceptance_criteria", str(art_path)
                summary = str(parsed.get("summary", "triage complete")).strip()[:400]
                return "completed", summary, str(art_path)

            if req_out.startswith("review-"):
                raw_verdict = str(parsed.get("verdict", "")).strip().upper()
                findings = parsed.get("findings", [])
                if not isinstance(findings, list):
                    return "incomplete", f"invalid_review_findings:{req_out}", str(art_path)
                severities = {
                    str(f.get("severity", "")).strip().upper()
                    for f in findings
                    if isinstance(f, dict)
                }
                if raw_verdict == "BLOCKER" or "BLOCKER" in severities:
                    eff = "BLOCKER"
                elif raw_verdict == "SHOULD" or "SHOULD" in severities:
                    eff = "SHOULD"
                elif raw_verdict in ("PASS", "NIT", ""):
                    eff = "PASS"
                else:
                    return "incomplete", f"unknown_review_verdict:{raw_verdict}", str(art_path)
                summary = str(parsed.get("summary", "")).strip()
                return "completed", f"VERDICT={eff} | {summary}"[:400], str(art_path)

            summary = str(parsed.get("summary", "completed")).strip()[:400]
            return "completed", summary, str(art_path)

        first = " ".join(text.splitlines())[:400]
        return "completed", first or "completed", str(art_path)

    def dispatch(self, task: AgentTask) -> AgentOutcome:
        t0 = time.perf_counter()
        started_at = _iso_now()
        try:
            candidates = self._seat_candidates(task.roster_entry)
        except KeyError as exc:
            return AgentOutcome(
                status="refused",
                summary=str(exc),
                artifact_path="",
                transcript_ref="",
                resolved_model="none",
                adapter_kind="t3code",
                roster_entry=task.roster_entry,
                provider="t3code",
                duration_ms=int((time.perf_counter() - t0) * 1000),
                started_at=started_at,
                completed_at=_iso_now(),
            )

        prompt = self._build_prompt(task)
        primary = candidates[0]
        primary_cmd = self._build_cli_cmd(task, primary)

        req_record = {
            "seat": task.roster_entry,
            "skills": list(task.skills),
            "skill_digests": dict(task.skill_digests),
            "provider": primary["provider"],
            "model": primary["model"],
            "options": primary["options"],
            "cmd": primary_cmd,
            "dry_run": self.dry_run,
        }
        with self._lock:
            self.dispatched_requests.append(req_record)

        if self.dry_run:
            if self._sim.wave_delay_s > 0:
                time.sleep(self._sim.wave_delay_s)
            sim = self._sim.dispatch(task)
            return AgentOutcome(
                status=sim.status,
                summary=sim.summary,
                artifact_path=sim.artifact_path,
                transcript_ref=f"t3://dry-run/{task.activation_id}/{task.roster_entry}",
                resolved_model=primary["model"],
                adapter_kind="t3code",
                roster_entry=task.roster_entry,
                provider=primary["provider"],
                t3_thread_id="",
                t3_thread_link="",
                duration_ms=int((time.perf_counter() - t0) * 1000),
                started_at=started_at,
                completed_at=_iso_now(),
            )

        last_err = ""
        for idx, cand in enumerate(candidates):
            cmd = self._build_cli_cmd(task, cand)
            try:
                proc = subprocess.run(
                    cmd,
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    cwd=str(task.repo_dir),
                )
            except subprocess.TimeoutExpired:
                last_err = f"t3_timeout_{self.timeout_s}s"
                # Never launch a second mutating agent on the same worktree while the timed-out thread may still run.
                if cand.get("role") == "implementation":
                    break
                continue
            except OSError as exc:
                last_err = f"t3_exec_error:{exc}"
                break

            parsed: dict = {}
            stdout = proc.stdout.strip()
            if stdout:
                try:
                    parsed = json.loads(stdout)
                except json.JSONDecodeError:
                    # Sometimes CLI prints logs before final JSON object; scan last JSON line.
                    for line in reversed(stdout.splitlines()):
                        line = line.strip()
                        if line.startswith("{") and line.endswith("}"):
                            try:
                                parsed = json.loads(line)
                                break
                            except json.JSONDecodeError:
                                pass

            thread_id = str(parsed.get("threadId") or parsed.get("id") or "")
            link = str(parsed.get("link") or "")
            reply = str(parsed.get("reply") or parsed.get("text") or stdout)

            if proc.returncode == 0:
                status, summary, art_path = self._extract_summary_from_artifact(task, reply)
                return AgentOutcome(
                    status=status,
                    summary=summary,
                    artifact_path=art_path,
                    transcript_ref=link or (f"t3://thread/{thread_id}" if thread_id else "t3://unknown"),
                    resolved_model=cand["model"],
                    adapter_kind="t3code",
                    roster_entry=task.roster_entry,
                    provider=cand["provider"],
                    t3_thread_id=thread_id,
                    t3_thread_link=link,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    started_at=started_at,
                    completed_at=_iso_now(),
                )
            if proc.returncode == 2:
                # T3 CLI exit code 2: agent paused waiting for human input/question.
                return AgentOutcome(
                    status="blocked",
                    summary=f"t3_waiting_for_input: {reply[:300]}",
                    artifact_path="",
                    transcript_ref=link or f"t3://thread/{thread_id}",
                    resolved_model=cand["model"],
                    adapter_kind="t3code",
                    roster_entry=task.roster_entry,
                    provider=cand["provider"],
                    t3_thread_id=thread_id,
                    t3_thread_link=link,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    started_at=started_at,
                    completed_at=_iso_now(),
                )

            last_err = (proc.stderr.strip() or stdout or f"exit_{proc.returncode}")[:300]
            if idx + 1 < len(candidates):
                continue

        return AgentOutcome(
            status="crashed",
            summary=f"t3_dispatch_failed: {last_err}",
            artifact_path="",
            transcript_ref="",
            resolved_model=candidates[-1]["model"],
            adapter_kind="t3code",
            roster_entry=task.roster_entry,
            provider=candidates[-1]["provider"],
            duration_ms=int((time.perf_counter() - t0) * 1000),
            started_at=started_at,
            completed_at=_iso_now(),
        )
