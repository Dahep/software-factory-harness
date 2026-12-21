"""Deterministic offline FakeRuntimeAdapter for CI / no-VM / no-LLM workflow testing (#17, #18)."""

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .base import AdapterCapabilities, AgentOutcome, AgentTask, RuntimeAdapter


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class FakeRuntimeAdapter(RuntimeAdapter):
    def __init__(self, wave_delay_s: float = 0.0) -> None:
        self._lock = threading.Lock()
        self.rework_count = 0
        self.head_sha = "111aaaa"
        self.wave_delay_s = wave_delay_s
        self.wave_timings: list[list[tuple[str, float, float]]] = []

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_kind="fake",
            liveness="none",
            supports_parallel_wave=True,
            runs_inside_project_vm=False,
        )

    def dispatch_wave(self, tasks: list[AgentTask]) -> list[AgentOutcome]:
        records: list[tuple[str, float, float]] = []
        rec_lock = threading.Lock()

        def _run_one(task: AgentTask) -> AgentOutcome:
            t0 = time.perf_counter()
            if self.wave_delay_s > 0:
                time.sleep(self.wave_delay_s)
            out = self.dispatch(task)
            t1 = time.perf_counter()
            with rec_lock:
                records.append((task.roster_entry, t0, t1))
            return out

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
            futures = [pool.submit(_run_one, t) for t in tasks]
            outcomes = [f.result() for f in futures]
        with self._lock:
            self.wave_timings.append(records)
        return outcomes

    def dispatch(self, task: AgentTask) -> AgentOutcome:
        t0 = time.perf_counter()
        started_at = _iso_now()
        entry = task.roster_entry
        req_out = task.required_output
        prompt = task.prompt

        if entry == "triager":
            art = task.artifacts_dir / "triage-decision.json"
            art.write_text(
                json.dumps(
                    {
                        "issue": task.task_id or "101",
                        "summary": "Deterministic prototype triage",
                        "acceptance_criteria": ["unit tests pass", "no regressions"],
                        "scope_files": ["app.py"],
                        "risks": ["edge case on empty input"],
                        "ui_changes_expected": True,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return self._ok(task, "triage complete", str(art), "fake-triager", t0, started_at)

        if entry == "implementer" and "Phase 1" in prompt:
            # First pass intentionally triggers a Phase 2 gate failure in the demo repo.
            (task.repo_dir / "gate-pass.flag").write_text("fail\n", encoding="utf-8")
            (task.repo_dir / "diff-lines.txt").write_text("420\n", encoding="utf-8")
            return self._ok(task, "implemented v1 (tests failing)", "", "fake-implementer", t0, started_at)

        if entry == "implementer" and "Rework" in prompt:
            with self._lock:
                self.rework_count += 1
                rc = self.rework_count
                if rc == 1:
                    (task.repo_dir / "gate-pass.flag").write_text("pass\n", encoding="utf-8")
                    summary = "fixed failing gate"
                elif rc == 2:
                    (task.repo_dir / "review-clean.flag").write_text("clean\n", encoding="utf-8")
                    summary = "addressed review SHOULD finding"
                else:
                    self.head_sha = f"222bbb{rc}"
                    summary = f"addressed PR feedback at {self.head_sha}"
            return self._ok(task, summary, "", "fake-implementer", t0, started_at)

        if entry == "arch-refactorer":
            art = task.artifacts_dir / (req_out or "arch-report.txt")
            art.write_text("Extracted helper; behavior preserved; tests untouched.\n", encoding="utf-8")
            return self._ok(
                task,
                "clean_standards_refactor",
                str(art),
                "fake-arch-refactorer",
                t0,
                started_at,
            )

        if entry == "reviewer-security":
            clean = (task.repo_dir / "review-clean.flag").exists()
            verdict = "PASS" if clean else "SHOULD"
            summary = f"VERDICT={verdict} | " + ("no security or correctness defects" if clean else "validate nil input on parser")
            art = task.artifacts_dir / (req_out or "review-security.json")
            art.write_text(
                json.dumps(
                    {
                        "axis": "security_and_correctness",
                        "verdict": verdict,
                        "summary": summary,
                        "findings": [] if clean else [{"severity": "SHOULD", "file": "parser.py", "line": 12, "message": "validate nil input"}],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return self._ok(task, summary, str(art), "fake-reviewer-security", t0, started_at)

        if entry == "reviewer-spec":
            art = task.artifacts_dir / (req_out or "review-spec.json")
            art.write_text(
                json.dumps(
                    {
                        "axis": "spec_and_coverage",
                        "verdict": "PASS",
                        "summary": "VERDICT=PASS | matches spec; 1 minor NIT",
                        "findings": [],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return self._ok(task, "VERDICT=PASS | matches spec; 1 minor NIT", str(art), "fake-reviewer-spec", t0, started_at)

        if entry == "reviewer-structure":
            art = task.artifacts_dir / (req_out or "review-structure.json")
            art.write_text(
                json.dumps(
                    {
                        "axis": "structure_and_maintainability",
                        "verdict": "PASS",
                        "summary": "VERDICT=PASS | clean module boundaries",
                        "findings": [],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            return self._ok(task, "VERDICT=PASS | clean module boundaries", str(art), "fake-reviewer-structure", t0, started_at)

        return AgentOutcome(
            status="refused",
            summary=f"unknown roster_entry {entry}",
            artifact_path="",
            transcript_ref="",
            resolved_model="none",
            adapter_kind="fake",
            roster_entry=entry,
            provider="fake",
            duration_ms=int((time.perf_counter() - t0) * 1000),
            started_at=started_at,
            completed_at=_iso_now(),
        )

    def _ok(
        self,
        task: AgentTask,
        summary: str,
        artifact_path: str,
        model: str,
        t0: float,
        started_at: str,
    ) -> AgentOutcome:
        return AgentOutcome(
            status="completed",
            summary=summary,
            artifact_path=artifact_path,
            transcript_ref=f"fake://{task.activation_id}/{task.roster_entry}",
            resolved_model=model,
            adapter_kind="fake",
            roster_entry=task.roster_entry,
            provider="fake",
            duration_ms=int((time.perf_counter() - t0) * 1000),
            started_at=started_at,
            completed_at=_iso_now(),
        )
