"""Harness-independent RuntimeAdapter seam (ADR-0002) for the prototype."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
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


@dataclass(frozen=True)
class AgentOutcome:
    status: str  # completed | incomplete | stalled | crashed | exhausted | blocked | refused
    summary: str
    artifact_path: str
    transcript_ref: str
    resolved_model: str
    adapter_kind: str


class RuntimeAdapter(ABC):
    @abstractmethod
    def capabilities(self) -> AdapterCapabilities:
        raise NotImplementedError

    @abstractmethod
    def dispatch(self, task: AgentTask) -> AgentOutcome:
        raise NotImplementedError
