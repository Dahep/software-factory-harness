"""Harness-independent RuntimeAdapter seam (ADR-0002) for the prototype."""

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class AdapterCapabilities:
    adapter_kind: str
    liveness: str  # "heartbeat" | "idle-timeout-only" | "none"
    supports_parallel_wave: bool
    runs_inside_project_vm: bool


@dataclass(frozen=True)
class AgentTask:
    activation_id: str
    roster_entry: str
    prompt: str
    required_output: str
    repo_dir: Path
    artifacts_dir: Path
    skills: tuple[str, ...] = ()
    skill_files: dict[str, Path] = field(default_factory=dict)
    skill_digests: dict[str, str] = field(default_factory=dict)
    state_name: str = ""
    task_id: str = ""


@dataclass(frozen=True)
class AgentOutcome:
    status: str  # completed | incomplete | stalled | crashed | exhausted | blocked | refused
    summary: str
    artifact_path: str
    transcript_ref: str
    resolved_model: str
    adapter_kind: str
    roster_entry: str = ""
    provider: str = ""
    t3_thread_id: str = ""
    t3_thread_link: str = ""
    duration_ms: int = 0
    started_at: str = ""
    completed_at: str = ""


class RuntimeAdapter(ABC):
    @abstractmethod
    def capabilities(self) -> AdapterCapabilities:
        raise NotImplementedError

    @abstractmethod
    def dispatch(self, task: AgentTask) -> AgentOutcome:
        raise NotImplementedError

    def dispatch_wave(self, tasks: list[AgentTask]) -> list[AgentOutcome]:
        """Run a wave of fresh-context agent tasks concurrently, preserving request order."""
        if not tasks:
            return []
        if len(tasks) == 1:
            return [self.dispatch(tasks[0])]
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futures = [pool.submit(self.dispatch, t) for t in tasks]
            return [f.result() for f in futures]
