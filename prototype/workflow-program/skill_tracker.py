#!/usr/bin/env python3
"""
Deterministic skill invocation & mechanical friction tracker (#33).

Replaces LLM self-reported `skill-log add` calls with two deterministic sources:
  1. Dispatch-time declarations: every `dispatchAgent` / `dispatchWave` call declares its
     typed project-owned `SkillId`s and pinned SHA-256 digests directly from the Roc program.
  2. Read-only T3 Code `statev2.sqlite` telemetry extraction: after a T3 thread finishes,
     inspects `orchestration_v2_projection_turn_items` and `orchestration_v2_projection_provider_turns`
     for that exact `thread_id` to extract:
       - Token usage (input, cached input, output, reasoning)
       - Actual `SKILL.md` reads and `skill` tool calls (verifying project-owned vs ambient drift)
       - Mechanical friction: non-zero command exits, failed tools, error items, repeated SKILL.md reads.
  3. Workflow-level outcomes: gate failures, Phase 3b test-lock violations, review blockers,
     and Owner PR pushback attached automatically onto the responsible skill invocation rows.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_SQL = """
PRAGMA user_version = 1;
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS skill_invocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    activation_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    seat TEXT NOT NULL DEFAULT '',
    skill TEXT NOT NULL,
    skill_digest TEXT NOT NULL DEFAULT '',
    capture_source TEXT NOT NULL,
    adapter TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    t3_thread_id TEXT NOT NULL DEFAULT '',
    t3_thread_link TEXT NOT NULL DEFAULT '',
    repo TEXT NOT NULL DEFAULT '',
    worktree TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER NOT NULL DEFAULT 0,
    outcome_status TEXT NOT NULL DEFAULT '',
    fix_commit TEXT NOT NULL DEFAULT '',
    resolved_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS skill_friction (
    invocation_id INTEGER NOT NULL REFERENCES skill_invocations(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    exit_code INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (invocation_id, ordinal)
);

CREATE INDEX IF NOT EXISTS idx_invocations_skill ON skill_invocations(skill);
CREATE INDEX IF NOT EXISTS idx_invocations_task ON skill_invocations(task_id);
CREATE INDEX IF NOT EXISTS idx_invocations_thread ON skill_invocations(t3_thread_id);
"""


def default_t3_db_path() -> Path:
    return Path.home() / ".t3" / "userdata" / "statev2.sqlite"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def extract_t3_thread_telemetry(
    t3_db_path: Path,
    thread_id: str,
    project_skills_dir: Path | None = None,
) -> dict:
    """Read-only extraction of skill loads, tokens, and mechanical friction for one T3 thread."""
    result = {
        "found": False,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "project_skill_reads": [],
        "ambient_skill_reads": [],
        "skill_tool_calls": [],
        "reread_skills": [],
        "friction": [],  # list of (kind, detail, exit_code)
    }
    if not thread_id or not t3_db_path.is_file():
        return result

    uri = f"file:{t3_db_path}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        return result

    try:
        cur = con.cursor()
        # 1. Token usage across all provider turns in this thread
        turn_rows = cur.execute(
            "SELECT payload_json FROM orchestration_v2_projection_provider_turns WHERE thread_id = ?",
            (thread_id,),
        ).fetchall()
        if turn_rows:
            result["found"] = True
        for (pj,) in turn_rows:
            try:
                p = json.loads(pj)
            except json.JSONDecodeError:
                continue
            usage = p.get("turnTokenUsage") or p.get("tokenUsage") or {}
            if isinstance(usage, dict):
                result["input_tokens"] += int(usage.get("inputTokens") or 0)
                result["cached_input_tokens"] += int(usage.get("cachedInputTokens") or 0)
                result["output_tokens"] += int(usage.get("outputTokens") or 0)
                result["reasoning_tokens"] += int(usage.get("reasoningOutputTokens") or 0)

        # 2. Deterministic skill reads & mechanical friction in turn_items
        item_rows = cur.execute(
            "SELECT type, status, payload_json FROM orchestration_v2_projection_turn_items WHERE thread_id = ? ORDER BY ordinal",
            (thread_id,),
        ).fetchall()
        if item_rows:
            result["found"] = True

        proj_dir_str = str(project_skills_dir.resolve()) if project_skills_dir else ""
        read_counter: Counter[str] = Counter()

        for itype, status, pj in item_rows:
            try:
                p = json.loads(pj)
            except json.JSONDecodeError:
                continue

            if itype == "dynamic_tool":
                tname = str(p.get("toolName") or "")
                inp = p.get("input")
                if tname == "skill":
                    sid = inp.get("id") if isinstance(inp, dict) else str(inp)
                    if sid:
                        result["skill_tool_calls"].append(sid)
                        read_counter[sid] += 1
                elif tname.lower() == "read":
                    path = ""
                    if isinstance(inp, dict):
                        path = str(inp.get("Path") or inp.get("path") or inp.get("filePath") or "")
                    elif isinstance(inp, str):
                        m = re.search(r"['\"]([^'\"]*SKILL\.md)['\"]", inp)
                        if m:
                            path = m.group(1)
                    if path.endswith("/SKILL.md"):
                        sk_name = path.split("/")[-2]
                        read_counter[sk_name] += 1
                        if proj_dir_str and path.startswith(proj_dir_str):
                            result["project_skill_reads"].append(sk_name)
                        elif "/config/skills/" in path or "/builtin/skills/" in path or "/.config/opencode/skills/" in path:
                            result["ambient_skill_reads"].append(sk_name)
                            result["friction"].append(("ambient_skill_drift", f"loaded ambient skill {sk_name} ({path})", 0))
                if status == "failed":
                    result["friction"].append(("tool_failed", f"{tname}: {str(p.get('error') or 'failed')[:160]}", 1))

            elif itype == "command_execution":
                exit_code = p.get("exitCode")
                if status == "failed" or (isinstance(exit_code, int) and exit_code != 0):
                    cmd = str(p.get("input") or p.get("command") or "")[:140]
                    result["friction"].append(("nonzero_exit", cmd, int(exit_code or 1)))

            elif itype == "error":
                msg = str(p.get("message") or p.get("error") or "agent error")[:160]
                result["friction"].append(("agent_error", msg, 1))

            elif itype in ("file_change", "file_search", "web_search") and status == "failed":
                result["friction"].append(("tool_failed", f"{itype} failed", 1))

        for sk_name, cnt in read_counter.items():
            if cnt > 1:
                result["reread_skills"].append(sk_name)
                result["friction"].append(("skill_reread", f"{sk_name} read {cnt} times in one thread", 0))
    except sqlite3.Error:
        return result
    finally:
        con.close()

    return result


def audit_t3_database(t3_db_path: Path, since_iso: str = "2026-12-01") -> dict:
    """Read-only audit comparing deterministic skill loads against LLM skill-log add calls."""
    if not t3_db_path.is_file():
        return {"error": f"T3 DB not found: {t3_db_path}"}
    con = sqlite3.connect(f"file:{t3_db_path}?mode=ro", uri=True, timeout=5.0)
    try:
        cur = con.cursor()
        det_loads: set[tuple[str, str]] = set()
        self_logged: set[tuple[str, str]] = set()
        by_skill: Counter[str] = Counter()

        for tid, itype, pj in cur.execute(
            """
            SELECT i.thread_id, i.type, i.payload_json
            FROM orchestration_v2_projection_turn_items i
            JOIN orchestration_v2_projection_runs r ON r.run_id = i.run_id
            WHERE r.requested_at >= ?
              AND i.type IN ('dynamic_tool', 'command_execution')
              AND (i.payload_json LIKE '%SKILL.md%' OR i.payload_json LIKE '%"toolName":"skill"%' OR i.payload_json LIKE '%skill-log%')
            """,
            (since_iso,),
        ):
            try:
                p = json.loads(pj)
            except json.JSONDecodeError:
                continue
            if itype == "dynamic_tool":
                tname = str(p.get("toolName") or "")
                inp = p.get("input")
                if tname == "skill":
                    sid = inp.get("id") if isinstance(inp, dict) else str(inp)
                    if sid:
                        det_loads.add((tid, sid))
                        by_skill[sid] += 1
                elif tname.lower() == "read":
                    path = ""
                    if isinstance(inp, dict):
                        path = str(inp.get("Path") or inp.get("path") or inp.get("filePath") or "")
                    elif isinstance(inp, str):
                        m = re.search(r"['\"]([^'\"]*SKILL\.md)['\"]", inp)
                        if m:
                            path = m.group(1)
                    if path.endswith("/SKILL.md") and (
                        "/skills/" in path
                    ):
                        sk = path.split("/")[-2]
                        det_loads.add((tid, sk))
                        by_skill[sk] += 1
            elif itype == "command_execution":
                cmd = str(p.get("input") or p.get("command") or "")
                for m in re.finditer(r"skill-log[\"']?\s+add\b[^\n;]*--skill\s+([A-Za-z0-9_.-]+)", cmd):
                    self_logged.add((tid, m.group(1)))

        return {
            "t3_db": str(t3_db_path),
            "since": since_iso,
            "deterministic_loads": len(det_loads),
            "llm_self_logged": len(self_logged),
            "missed_by_llm": len(det_loads - self_logged),
            "top_skills": by_skill.most_common(12),
        }
    finally:
        con.close()


class SkillTracker:
    def __init__(
        self,
        db_path: Path,
        t3_db_path: Path | None = None,
        project_skills_dir: Path | None = None,
    ) -> None:
        self.db_path = db_path
        self.t3_db_path = t3_db_path or default_t3_db_path()
        self.project_skills_dir = project_skills_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as con:
            con.executescript(SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path), timeout=10.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON;")
        return con

    def record_dispatch(
        self,
        *,
        task_id: str,
        activation_id: str,
        state: str,
        seat: str,
        skills: list[str],
        skill_digests: dict[str, str],
        adapter: str,
        provider: str,
        model: str,
        t3_thread_id: str,
        t3_thread_link: str,
        repo: str,
        worktree: str,
        duration_ms: int,
        outcome_status: str,
    ) -> list[int]:
        ts = _iso_now()
        t3_tel = extract_t3_thread_telemetry(self.t3_db_path, t3_thread_id, self.project_skills_dir)

        declared = list(skills) if skills else ["<undeclared>"]
        inv_ids: list[int] = []

        with self._connect() as con:
            cur = con.cursor()
            # 1. Record every declared project-owned skill deterministically at dispatch time.
            for sk in declared:
                cur.execute(
                    """
                    INSERT INTO skill_invocations (
                        ts, task_id, activation_id, state, seat, skill, skill_digest,
                        capture_source, adapter, provider, model, t3_thread_id, t3_thread_link,
                        repo, worktree, duration_ms, input_tokens, cached_input_tokens,
                        output_tokens, reasoning_tokens, outcome_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        task_id,
                        activation_id,
                        state,
                        seat,
                        sk,
                        skill_digests.get(sk, ""),
                        "declared_dispatch",
                        adapter,
                        provider,
                        model,
                        t3_thread_id,
                        t3_thread_link,
                        repo,
                        worktree,
                        duration_ms,
                        t3_tel["input_tokens"],
                        t3_tel["cached_input_tokens"],
                        t3_tel["output_tokens"],
                        t3_tel["reasoning_tokens"],
                        outcome_status,
                    ),
                )
                inv_id = int(cur.lastrowid)
                inv_ids.append(inv_id)

                # Attach mechanical friction extracted deterministically from T3 DB + outcome status
                frictions = list(t3_tel["friction"])
                if outcome_status not in ("completed",):
                    frictions.append(("agent_error", f"outcome_status={outcome_status}", 1))
                for ordinal, (fkind, fdetail, fexit) in enumerate(frictions, start=1):
                    cur.execute(
                        "INSERT INTO skill_friction (invocation_id, ordinal, kind, detail, exit_code) VALUES (?, ?, ?, ?, ?)",
                        (inv_id, ordinal, fkind, fdetail, fexit),
                    )

            # 2. Record any undeclared ambient skill reads caught in T3 DB (zero-judgment drift alert)
            for amb in sorted(set(t3_tel["ambient_skill_reads"]) - set(declared)):
                cur.execute(
                    """
                    INSERT INTO skill_invocations (
                        ts, task_id, activation_id, state, seat, skill, skill_digest,
                        capture_source, adapter, provider, model, t3_thread_id, t3_thread_link,
                        repo, worktree, duration_ms, outcome_status
                    ) VALUES (?, ?, ?, ?, ?, ?, '', 't3_ambient_skill_read', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        task_id,
                        activation_id,
                        state,
                        seat,
                        amb,
                        adapter,
                        provider,
                        model,
                        t3_thread_id,
                        t3_thread_link,
                        repo,
                        worktree,
                        duration_ms,
                        outcome_status,
                    ),
                )
            con.commit()
        return inv_ids

    def record_workflow_friction(self, task_id: str, kind: str, detail: str) -> int | None:
        """Attach workflow-level friction (gate failure, review blocker, pushback) to latest skill invocation for task."""
        with self._connect() as con:
            row = con.execute(
                "SELECT id FROM skill_invocations WHERE task_id = ? AND capture_source = 'declared_dispatch' ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if not row:
                return None
            inv_id = int(row["id"])
            max_ord = con.execute(
                "SELECT COALESCE(MAX(ordinal), 0) FROM skill_friction WHERE invocation_id = ?",
                (inv_id,),
            ).fetchone()[0]
            con.execute(
                "INSERT INTO skill_friction (invocation_id, ordinal, kind, detail, exit_code) VALUES (?, ?, ?, ?, 0)",
                (inv_id, int(max_ord) + 1, kind, detail[:240]),
            )
            con.commit()
            return inv_id

    def resolve(self, invocation_id: int, commit_sha: str) -> bool:
        with self._connect() as con:
            cur = con.execute(
                "UPDATE skill_invocations SET fix_commit = ?, resolved_at = ? WHERE id = ?",
                (commit_sha, _iso_now(), invocation_id),
            )
            con.commit()
            return cur.rowcount > 0

    def stats(self) -> list[dict]:
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT
                    i.skill,
                    i.skill_digest,
                    COUNT(i.id) AS invocations,
                    COALESCE(SUM(fc.cnt), 0) AS friction_events,
                    SUM(CASE WHEN i.fix_commit != '' THEN 1 ELSE 0 END) AS resolved,
                    ROUND(AVG(i.duration_ms), 1) AS avg_ms,
                    SUM(i.input_tokens) AS input_tokens,
                    SUM(i.output_tokens) AS output_tokens
                FROM skill_invocations i
                LEFT JOIN (
                    SELECT invocation_id, COUNT(*) AS cnt
                    FROM skill_friction
                    GROUP BY invocation_id
                ) fc ON fc.invocation_id = i.id
                GROUP BY i.skill, i.skill_digest
                ORDER BY invocations DESC, i.skill ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def show(self, limit: int = 25, skill: str | None = None, unresolved_only: bool = False) -> list[dict]:
        clauses = []
        params: list = []
        if skill:
            clauses.append("i.skill = ?")
            params.append(skill)
        if unresolved_only:
            clauses.append("i.fix_commit = '' AND EXISTS (SELECT 1 FROM skill_friction f WHERE f.invocation_id = i.id)")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as con:
            rows = con.execute(
                f"""
                SELECT i.* FROM skill_invocations i
                {where}
                ORDER BY i.id DESC LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                fr = con.execute(
                    "SELECT ordinal, kind, detail, exit_code FROM skill_friction WHERE invocation_id = ? ORDER BY ordinal",
                    (r["id"],),
                ).fetchall()
                d["friction"] = [dict(x) for x in fr]
                out.append(d)
            return out
