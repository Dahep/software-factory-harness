## AUTHORED by the workflow owner: Factory's default issue-driven Loop in Roc.
## Every `work` state has one handler returning its compiler-checked `Next*` union.
## `wait` states (WaitTriage, WaitPr, WaitMerge) and `terminal` states have no handler;
## returning a wait state parks the Task and drops the SSH/fd 3 activation channel.

import pf.Workdir
import pf.Mediated
import Generated

Loop :: [].{
	# --- 1. Triage: dispatch triager, validate artifact shape, park for Owner approval ---

	on_triage! : Generated.TriagePayload, Workdir => Try(Generated.NextTriage, _)
	on_triage! = |p, wd| {
		res = Mediated.dispatch_agent!({
			roster_entry: "triager",
			prompt: "Triage issue #${p.issue} and write triage-decision.json with acceptance_criteria.",
			required_output: "triage-decision.json",
		})?
		match res.status {
			Completed => {
				# Artifact gate in plain code: verify required field before asking the Owner.
				raw = wd.read_artifact!("triage-decision.json")?
				if Str.contains(raw, "\"acceptance_criteria\"") {
					Ok(WaitTriage({ issue: p.issue, decision_artifact: res.artifact_path }))
				} else {
					Ok(Failed({ issue: p.issue, reason: "triage_missing_acceptance_criteria", followup_issue: "" }))
				}
			}
			_ =>
				Ok(Failed({ issue: p.issue, reason: "triager_did_not_complete", followup_issue: "" }))
		}
	}

	# --- 2. Implement: run implementer seat in Task worktree, advance to Gate ---

	on_implement! : Generated.ImplementPayload, Workdir => Try(Generated.NextImplement, _)
	on_implement! = |p, _wd| {
		res = Mediated.dispatch_agent!({
			roster_entry: "implementer",
			prompt: "Implement issue #${p.issue} on branch ${p.branch} following ${p.plan_artifact}.",
			required_output: "diff",
		})?
		match res.status {
			Completed => Ok(Gate({ issue: p.issue, branch: p.branch, round: 1 }))
			_ => Ok(Failed({ issue: p.issue, reason: "implementer_failed", followup_issue: "" }))
		}
	}

	# --- 3. Gate: run real project tests + diff check in Workdir (no recordGateVerdict RPC) ---

	on_gate! : Generated.GatePayload, Workdir => Try(Generated.NextGate, _)
	on_gate! = |p, wd| {
		# Subprocess runs inside worktree with fd 3 closed (FD_CLOEXEC in host.zig).
		tests = wd.run!("./run-tests.sh")?
		log_name = "gate-tests-round-${p.round.to_str()}.log"
		artifact = wd.write_artifact!(log_name, "exit=${tests.exit_code.to_str()}\n${tests.stdout}${tests.stderr}")?
		if tests.exit_code == 0 {
			Ok(Review({ issue: p.issue, branch: p.branch, gate_artifact: artifact, round: p.round }))
		} else {
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				feedback: "tests_failed: ${tests.stderr}",
				round: p.round,
			}))
		}
	}

	# --- 4. Review: spec-fidelity + adversarial reviewers, route findings to Rework or OpenPr ---

	on_review! : Generated.ReviewPayload, Workdir => Try(Generated.NextReview, _)
	on_review! = |p, wd| {
		spec_rev = Mediated.dispatch_agent!({
			roster_entry: "reviewer-spec-fidelity",
			prompt: "Review branch ${p.branch} for issue #${p.issue} against acceptance criteria.",
			required_output: "review-spec.json",
		})?
		adv_rev = Mediated.dispatch_agent!({
			roster_entry: "reviewer-adversarial",
			prompt: "Adversarially review branch ${p.branch} for issue #${p.issue}.",
			required_output: "review-adversarial.json",
		})?
		summary = "spec=${spec_rev.summary}; adversarial=${adv_rev.summary}"
		artifact = wd.write_artifact!("review-round-${p.round.to_str()}.txt", summary)?
		if Str.contains(summary, "BLOCKING") {
			Ok(Rework({ issue: p.issue, branch: p.branch, feedback: summary, round: p.round }))
		} else {
			Ok(OpenPr({ issue: p.issue, branch: p.branch, review_artifact: artifact, round: p.round }))
		}
	}

	# --- 5. OpenPr: host-side push + open/update PR + summary comment, then park at WaitPr ---

	on_open_pr! : Generated.OpenPrPayload, Workdir => Try(Generated.NextOpenPr, _)
	on_open_pr! = |p, _wd| {
		pushed = Mediated.push!({})?
		pr = Mediated.open_or_update_pr!({
			title: "Issue #${p.issue}: implement changes",
			body: "Automated PR for #${p.issue} (head ${pushed.head_sha}, review ${p.review_artifact}).",
		})?
		_ = Mediated.tracker_comment!({
			body: "Opened/updated PR #${pr.pr_number} at ${pushed.head_sha}.",
			logical_key: "pr-opened-${p.issue}-round-${p.round.to_str()}",
		})?
		status = Mediated.get_pr_status!({ since_feedback_digest: "" })?
		Ok(WaitPr({
			issue: p.issue,
			branch: p.branch,
			pr_number: pr.pr_number,
			feedback_digest: status.feedback_digest,
			round: p.round,
		}))
	}

	# --- 6. CheckPr: woken from WaitPr; inspect normalized PR comments, checks, and conflicts ---

	on_check_pr! : Generated.CheckPrPayload, Workdir => Try(Generated.NextCheckPr, _)
	on_check_pr! = |p, _wd| {
		status = Mediated.get_pr_status!({ since_feedback_digest: p.feedback_digest })?
		if status.has_conflicts {
			Ok(Rework({ issue: p.issue, branch: p.branch, feedback: "merge_conflict_with_${status.base_sha}", round: p.round }))
		} else if status.new_feedback != "" {
			Ok(Rework({ issue: p.issue, branch: p.branch, feedback: "pr_feedback: ${status.new_feedback}", round: p.round }))
		} else if !status.checks_green {
			Ok(WaitPr({
				issue: p.issue,
				branch: p.branch,
				pr_number: p.pr_number,
				feedback_digest: status.feedback_digest,
				round: p.round,
			}))
		} else {
			# Ready for human sign-off: park at WaitMerge (releases SSH/fd 3 channel).
			Ok(WaitMerge({
				issue: p.issue,
				branch: p.branch,
				pr_number: p.pr_number,
				head_sha: status.head_sha,
				feedback_digest: status.feedback_digest,
			}))
		}
	}

	# --- 7. Rework: pass typed feedback back to implementer, re-enter Gate ---

	on_rework! : Generated.ReworkPayload, Workdir => Try(Generated.NextRework, _)
	on_rework! = |p, _wd| {
		res = Mediated.dispatch_agent!({
			roster_entry: "implementer",
			prompt: "Address feedback on #${p.issue} (${p.branch}): ${p.feedback}",
			required_output: "diff",
		})?
		match res.status {
			Completed => Ok(Gate({ issue: p.issue, branch: p.branch, round: p.round + 1 }))
			_ => {
				followup = Mediated.tracker_create_issue!({
					title: "Follow-up: rework blocked on #${p.issue}",
					body: "Implementer could not resolve: ${p.feedback}",
					logical_key: "followup-${p.issue}-${p.round.to_str()}",
				})?
				Ok(Failed({ issue: p.issue, reason: "rework_exhausted", followup_issue: followup }))
			}
		}
	}

	# --- 8. Merge: woken after Owner approval; host re-verifies head SHA + feedback digest ---

	on_merge! : Generated.MergePayload, Workdir => Try(Generated.NextMerge, _)
	on_merge! = |p, _wd| {
		match Mediated.request_merge!({}) {
			Ok(merged) => {
				_ = Mediated.tracker_transition!({ target_state: "closed", label: "merged" })?
				Ok(Merged({ issue: p.issue, pr_number: p.pr_number, merged_sha: merged.merged_sha }))
			}
			Err(StaleApproval(reason)) =>
				Ok(Rework({ issue: p.issue, branch: p.branch, feedback: "stale_approval: ${reason}", round: 1 }))
			Err(MergeConflict(reason)) =>
				Ok(Rework({ issue: p.issue, branch: p.branch, feedback: "merge_conflict: ${reason}", round: 1 }))
			Err(ChecksNotGreen(_)) =>
				Ok(WaitMerge({
					issue: p.issue,
					branch: p.branch,
					pr_number: p.pr_number,
					head_sha: p.head_sha,
					feedback_digest: p.feedback_digest,
				}))
			Err(other) =>
				Ok(Rework({ issue: p.issue, branch: p.branch, feedback: "merge_refused: ${Str.inspect(other)}", round: 1 }))
		}
	}
}
