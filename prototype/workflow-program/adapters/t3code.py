"""
T3 Code RuntimeAdapter prototype (ADR-0002 seam, ADR-0004 VM containment).

Translates harness-independent Factory roster seats (`workflow/roster.toml`) into
T3 Code `delegate_task` payloads targeting a headless/linked T3 Code environment running
inside the Project VM (`t3 --no-browser --host 127.0.0.1 --port <port>` reached over
host->VM SSH port forward).

In `--dry-run` mode (default in offline demos), resolves each seat from `roster.toml`,
validates the T3 dispatch envelope, records the exact JSON-RPC `delegate_task` request
that would cross the SSH tunnel to the VM's T3 Code server, and simulates the VM outcome.
With `T3_VM_ENDPOINT` set and `dry_run=False`, posts JSON-RPC `tools/call` (`delegate_task`)
to that VM-forwarded T3 Code endpoint.
"""

import json
import os
import tomllib
import urllib.request
from pathlib import Path

from .base import AdapterCapabilities, AgentOutcome, AgentTask, RuntimeAdapter
from .fake import FakeRuntimeAdapter


class T3CodeRuntimeAdapter(RuntimeAdapter):
    def __init__(self, roster_path: Path, dry_run: bool = True) -> None:
        self.roster = tomllib.loads(roster_path.read_text())
        self.dry_run = dry_run
        self.endpoint = os.environ.get("T3_VM_ENDPOINT", "http://127.0.0.1:3773/mcp")
        self.environment_id = os.environ.get("T3_VM_ENVIRONMENT_ID", "vm-linked-env-local")
        self.dispatched_requests: list[dict] = []
        self._sim = FakeRuntimeAdapter()

    @property
    def head_sha(self) -> str:
        return self._sim.head_sha

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_kind="t3code",
            liveness="heartbeat",
            supports_parallel_wave=True,
            runs_inside_project_vm=True,
        )

    def _build_t3_delegate_request(self, task: AgentTask) -> tuple[dict, str]:
        seats = self.roster.get("seats", {})
        if task.roster_entry not in seats:
            raise KeyError(f"seat {task.roster_entry!r} not declared in roster.toml")
        seat = seats[task.roster_entry]
        models = seat.get("models", [])
        primary_model = models[0] if models else "unspecified"
        req = {
            "tool": "delegate_task",
            "arguments": {
                "title": f"{task.activation_id}:{task.roster_entry}",
                "role": seat.get("role", "general"),
                "mode": "wait",
                "isolation": "shared",
                "target": {
                    "environmentId": self.environment_id,
                    "model": primary_model,
                },
                "task": (
                    f"[Factory activation {task.activation_id} | seat={task.roster_entry}]\n"
                    f"Workdir: {task.repo_dir}\n"
                    f"Artifacts: {task.artifacts_dir}\n"
                    f"Required output: {task.required_output}\n\n"
                    f"{task.prompt}"
                ),
            },
            "fallback_models": models[1:],
        }
        return req, primary_model

    def dispatch(self, task: AgentTask) -> AgentOutcome:
        try:
            t3_req, primary_model = self._build_t3_delegate_request(task)
        except KeyError as exc:
            return AgentOutcome("refused", str(exc), "", "", "none", "t3code")

        self.dispatched_requests.append(t3_req)

        if self.dry_run:
            sim = self._sim.dispatch(task)
            return AgentOutcome(
                status=sim.status,
                summary=sim.summary,
                artifact_path=sim.artifact_path,
                transcript_ref=f"t3://{self.environment_id}/{task.activation_id}/{task.roster_entry}",
                resolved_model=primary_model,
                adapter_kind="t3code",
            )

        # Live call to a Project-VM-scoped headless T3 Code endpoint (forwarded over SSH)
        token = os.environ.get("T3_VM_AUTH_TOKEN", "")
        rpc_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": task.activation_id,
                "method": "tools/call",
                "params": {"name": t3_req["tool"], "arguments": t3_req["arguments"]},
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        http_req = urllib.request.Request(self.endpoint, data=rpc_body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(http_req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return AgentOutcome("crashed", f"t3code_rpc_error:{exc}", "", "", primary_model, "t3code")

        summary = str(data.get("result", {}).get("summary", "completed"))
        return AgentOutcome(
            status="completed",
            summary=summary,
            artifact_path=str(task.artifacts_dir / task.required_output),
            transcript_ref=f"t3://{self.environment_id}/{data.get('result', {}).get('childThreadId', task.activation_id)}",
            resolved_model=primary_model,
            adapter_kind="t3code",
        )
