"""Offline deterministic FakeRuntimeAdapter proving the RuntimeAdapter seam."""

from .base import AdapterCapabilities, AgentOutcome, AgentTask, RuntimeAdapter


class FakeRuntimeAdapter(RuntimeAdapter):
    def __init__(self) -> None:
        self.review_round = 0
        self.head_sha = "111aaaa"

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            adapter_kind="fake",
            liveness="heartbeat",
            supports_parallel_wave=True,
            runs_inside_project_vm=True,
        )

    def dispatch(self, task: AgentTask) -> AgentOutcome:
        seat = task.roster_entry
        if seat == "triager":
            p = task.artifacts_dir / "triage-decision.json"
            p.write_text('{"acceptance_criteria":["tests pass","fd 3 cloexec holds","no auto-merge"]}\n')
            return AgentOutcome("completed", "triaged", str(p), "fake://tx-triage", "fake-model", "fake")
        if seat == "implementer":
            if "Rework #" in task.prompt:
                (task.repo_dir / "tests_pass.flag").write_text("fixed\n")
                self.head_sha = f"sha-{task.activation_id}"
                return AgentOutcome("completed", "reworked", "", f"fake://tx-rework-{task.activation_id}", "fake-model", "fake")
            return AgentOutcome("completed", "phase1 tdd impl", "", "fake://tx-impl", "fake-model", "fake")
        if seat == "arch-refactorer":
            return AgentOutcome("completed", "refactored(+12/-28,aligned-glossary)", "", f"fake://tx-arch-{task.activation_id}", "fake-model", "fake")
        if seat == "reviewer-security":
            self.review_round += 1
            if self.review_round == 1:
                return AgentOutcome("completed", "SHOULD(R1:check-nil-guard)", "", "fake://tx-sec-1", "fake-model", "fake")
            return AgentOutcome("completed", "OK(0-blockers,0-shoulds,1-nit)", "", f"fake://tx-sec-{self.review_round}", "fake-model", "fake")
        if seat == "reviewer-spec":
            return AgentOutcome("completed", "OK(spec-faithful)", "", f"fake://tx-spec-{self.review_round}", "fake-model", "fake")
        if seat == "reviewer-structure":
            return AgentOutcome("completed", "OK(net=-16-lines)", "", f"fake://tx-struct-{self.review_round}", "fake-model", "fake")
        return AgentOutcome("refused", f"unknown seat: {seat}", "", "", "none", "fake")
