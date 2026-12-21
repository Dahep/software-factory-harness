## AUTHORED by the workflow owner: Deterministic `deliver` Default Loop in Roc.
##
## Turns the `deliver` skill's 6 phases and hard safety overrides into compiler-checked
## transitions, typed seats, typed project-owned skills, and deterministic code checks:
##   - Triage -> WaitTriage (Owner checkpoint before any tracker writes)
##   - Phase 1 (Implement): TDD Pass 1 only; cannot skip Phase 2 (`NextImplement` -> Prove | Failed)
##   - Phase 2 (Prove): deterministic tests/lint/typecheck/diff + visual proof artifact; cannot skip Phase 3
##   - Phase 3 (ArchCycle -> ArchVerify): separate fresh-context standards refactor + deterministic test-lock + re-gate
##   - Phase 4 (ReviewCycle): verbatim diff+spec assert, PARALLEL `dispatchWave` across cross-family seats, >300-line structure axis
##   - Phase 5 (SyncAndOpenPr): base sync, secret check, push, Summary/Evidence/Merge Danger PR (removes WIP/draft once clean)
##   - Phase 6 (WaitPr -> BabysitPr -> WaitMerge -> Merge): deterministic WIP+draft on human pushback; never auto-merges

import pf.Workdir
import pf.Mediated
import Generated

Loop :: [].{
	# --- 0. Triage: dispatch triager with pinned `triage` skill, validate artifact, park for Owner ---

	on_triage! : Generated.TriagePayload, Workdir => Try(Generated.NextTriage, _)
	on_triage! = |p, wd| {
		res = dispatch_seat!(
			Triager,
			[Triage],
			"Triage issue #${p.issue} and write triage-decision.json with acceptance_criteria.",
			"triage-decision.json",
		)?
		match res.status {
			Completed => {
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

	# --- Phase 1: Implement (TDD Pass 1 — make it work; standards refactor waits for Phase 3) ---

	on_implement! : Generated.ImplementPayload, Workdir => Try(Generated.NextImplement, _)
	on_implement! = |p, _wd| {
		res = dispatch_seat!(
			Implementer,
			[ImplementTdd],
			"Phase 1 (TDD): implement minimal fix for issue #${p.issue} on ${p.branch} using ${p.spec_artifact}. Named-file commits only; leave standards refactoring to Phase 3.",
			"diff",
		)?
		match res.status {
			Completed =>
				Ok(Prove({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					round: 1,
					pr_number: "",
					wip: False,
				}))
			_ =>
				Ok(Failed({ issue: p.issue, reason: "implementer_failed", followup_issue: "" }))
		}
	}

	# --- Phase 2: Prove it (deterministic test/lint/type/diff gates + visual proof artifact) ---

	on_prove! : Generated.ProvePayload, Workdir => Try(Generated.NextProve, _)
	on_prove! = |p, wd| {
		# Runs in worktree with fd 3 closed (FD_CLOEXEC in host.zig).
		gates = wd.run_gate!("run-gates.sh")?
		diff_check = wd.run_gate!("check-diff.sh")?
		log_name = "phase2-proof-round-${p.round.to_str()}.log"
		proof = wd.write_artifact!(
			log_name,
			"gates_exit=${gates.exit_code.to_str()}\ndiff_exit=${diff_check.exit_code.to_str()}\n${gates.stdout}${gates.stderr}${diff_check.stdout}${diff_check.stderr}",
		)?
		if gates.exit_code == 0 and diff_check.exit_code == 0 {
			# Visual proof capture when UI files changed: fail closed if screenshot capture fails.
			visual_res = wd.run_gate!("capture-visual-proof.sh")?
			if visual_res.exit_code != 0 {
				return Ok(Rework({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					feedback: "phase2_visual_proof_failed: ${visual_res.stderr}",
					round: p.round,
					pr_number: p.pr_number,
					wip: p.wip,
				}))
			}
			visual_name = Str.trim(visual_res.stdout)
			visual_artifact = if visual_name != "" {
				wd.write_artifact!("phase2-visual-round-${p.round.to_str()}.png", visual_name)?
			} else {
				""
			}
			Ok(ArchCycle({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				proof_artifact: proof,
				visual_artifact,
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		} else {
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "phase2_gates_failed: ${gates.stderr}${diff_check.stderr}",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}
	}

	# --- Phase 3a: Architecture & Standards Cycle (separate fresh-context refactorer) ---

	on_arch_cycle! : Generated.ArchCyclePayload, Workdir => Try(Generated.NextArchCycle, _)
	on_arch_cycle! = |p, wd| {
		# Snapshot test/snapshot hash deterministically BEFORE refactoring (test & snapshot lock).
		test_hash_res = wd.run_gate!("hash-tests.sh")?
		test_hash_before = Str.trim(test_hash_res.stdout)
		res = dispatch_seat!(
			ArchRefactorer,
			[ArchCycle],
			"Phase 3 (architecture-cycle, fresh context): refactor branch ${p.branch} diff to satisfy CONTEXT.md, CODING_STANDARDS.md, ADRs, and AI code-slop hygiene WITHOUT changing behavior or weakening tests. Proof log: ${p.proof_artifact}.",
			"arch-report.txt",
		)?
		match res.status {
			Completed =>
				Ok(ArchVerify({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					proof_artifact: p.proof_artifact,
					visual_artifact: p.visual_artifact,
					test_hash_before,
					arch_summary: res.summary,
					round: p.round,
					pr_number: p.pr_number,
					wip: p.wip,
				}))
			_ =>
				Ok(Rework({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					feedback: "arch_cycle_did_not_complete",
					round: p.round,
					pr_number: p.pr_number,
					wip: p.wip,
				}))
		}
	}

	# --- Phase 3b: Deterministic verification of Phase 3 (test & snapshot lock + gate re-run) ---

	on_arch_verify! : Generated.ArchVerifyPayload, Workdir => Try(Generated.NextArchVerify, _)
	on_arch_verify! = |p, wd| {
		test_hash_res = wd.run_gate!("hash-tests.sh")?
		test_hash_after = Str.trim(test_hash_res.stdout)
		gates = wd.run_gate!("run-gates.sh")?
		_ = wd.write_artifact!(
			"phase3-arch-verify-round-${p.round.to_str()}.log",
			"test_hash_before=${p.test_hash_before}\ntest_hash_after=${test_hash_after}\ngates_exit=${gates.exit_code.to_str()}\n",
		)?
		if test_hash_after != p.test_hash_before {
			# Deterministic test-lock violation: refactorer altered test expectations!
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "arch_verify_test_lock_violated: test hash changed during behavior-preserving refactor",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		} else if gates.exit_code != 0 {
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "arch_verify_gates_failed: ${gates.stderr}",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		} else {
			Ok(ReviewCycle({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				proof_artifact: p.proof_artifact,
				visual_artifact: p.visual_artifact,
				arch_summary: p.arch_summary,
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}
	}

	# --- Phase 4: Review Cycle (verbatim diff+spec assertion, PARALLEL dispatchWave, >300-line threshold) ---

	on_review_cycle! : Generated.ReviewCyclePayload, Workdir => Try(Generated.NextReviewCycle, _)
	on_review_cycle! = |p, wd| {
		# Deterministic package assertion (review-and-ship step 1): never dispatch placeholder diffs.
		diff_res = wd.run_gate!("check-diff.sh")?
		spec_raw = wd.read_artifact!("triage-decision.json")?
		if diff_res.exit_code != 0 or Str.trim(spec_raw) == "" {
			return Ok(Failed({ issue: p.issue, reason: "review_package_missing_diff_or_spec", followup_issue: "" }))
		}

		# Deterministic structure-axis threshold (> 300 added lines -> include ReviewerStructure in the parallel wave)
		lines_res = wd.run_gate!("diff-added-lines.sh")?
		added_lines = match U64.from_str(Str.trim(lines_res.stdout)) {
			Ok(n) => n
			Err(_) => 0
		}

		base_wave = [
			wave_req(
				ReviewerSecurity,
				[ReviewSecurity],
				"Phase 4 (Errors/Security): inspect verbatim diff and run repros/tests for issue #${p.issue}. Spec: ${spec_raw}",
				"review-security.json",
			),
			wave_req(
				ReviewerSpec,
				[ReviewSpec],
				"Phase 4 (Standards/Spec): verify fidelity to spec and test coverage for issue #${p.issue}. Spec: ${spec_raw}",
				"review-spec.json",
			),
		]
		wave = if added_lines > 300 {
			List.append(
				base_wave,
				wave_req(
					ReviewerStructure,
					[ReviewStructure],
					"Phase 4 (Structure axis, added=${added_lines.to_str()} lines): check maintainability, abstraction depth, net-line delta.",
					"review-structure.json",
				),
			)
		} else {
			base_wave
		}

		# Execute all review seats concurrently in parallel via mediated `dispatchWave` (#14).
		receipts = Mediated.dispatch_wave!(wave)?
		entries = List.map(receipts, |r| "${r.roster_entry}=${r.summary}")
		struct_note = if added_lines > 300 { "" } else { " | reviewer-structure=skipped(added=${added_lines.to_str()}<=300)" }
		ledger_text = "round=${p.round.to_str()} | ${Str.join_with(entries, " | ")}${struct_note}"
		ledger_artifact = wd.write_artifact!("phase4-review-ledger-round-${p.round.to_str()}.txt", ledger_text)?

		any_failed = List.len(receipts) != List.len(wave) or List.any(receipts, |r| match r.status {
			Completed => False
			_ => True
		})
		if any_failed {
			Ok(Failed({ issue: p.issue, reason: "review_wave_seat_failed: ${ledger_text}", followup_issue: "" }))
		} else if Str.contains(ledger_text, "VERDICT=BLOCKER") or Str.contains(ledger_text, "VERDICT=SHOULD") {
			# Deterministic ledger triage: structured VERDICT=BLOCKER or VERDICT=SHOULD routes to Rework; nits-only ships.
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "review_findings: ${ledger_text}",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		} else {
			Ok(SyncAndOpenPr({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				proof_artifact: p.proof_artifact,
				visual_artifact: p.visual_artifact,
				arch_summary: p.arch_summary,
				review_ledger: ledger_artifact,
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}
	}

	# --- Phase 5: Sync with base, secret check, push, open/update real PR (removes WIP+draft) ---

	on_sync_and_open_pr! : Generated.SyncAndOpenPrPayload, Workdir => Try(Generated.NextSyncAndOpenPr, _)
	on_sync_and_open_pr! = |p, wd| {
		# Sync with origin/<base>: exit 0 = clean unchanged, exit 10 = merged/rebased (re-prove!), exit 1 = conflict
		sync_res = wd.run_gate!("sync-base.sh")?
		if sync_res.exit_code == 10 {
			return Ok(Prove({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}
		if sync_res.exit_code != 0 {
			return Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "base_sync_conflict: ${sync_res.stderr}",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}

		# Deterministic secret scan on staged/committed diff before push
		sec_scan = wd.run_gate!("check-secrets.sh")?
		if sec_scan.exit_code != 0 {
			return Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "secret_scan_failed: ${sec_scan.stderr}",
				round: p.round,
				pr_number: p.pr_number,
				wip: p.wip,
			}))
		}

		pushed = Mediated.push!({})?
		# Real PR (draft=False, no WIP: prefix) following make-pr-easy-to-review template:
		# Summary / Evidence (including visual screenshot attachments) / Merge Danger & Blast Radius
		attachments = if p.visual_artifact != "" { [p.visual_artifact] } else { [] }
		pr = Mediated.open_or_update_pr!({
			title: "Fix issue #${p.issue}: verified implementation",
			body: "## Summary\nFixes #${p.issue} at ${pushed.head_sha}.\n\n## Evidence\n- Workflow digest: ${Generated.workflow_digest}\n- Proof: ${p.proof_artifact}\n- Visual proof: ${p.visual_artifact}\n- Architecture cycle: ${p.arch_summary}\n- Review ledger: ${p.review_ledger}\n\n## Merge Danger\n- Door: two-way\n- **Blast Radius:** scoped to issue #${p.issue} files; rollback via git revert.",
			draft: False,
			attachments,
		})?
		_ = Mediated.tracker_comment!({
			body: "PR #${pr.pr_number} ready for CI/review at ${pushed.head_sha}.",
			logical_key: "pr-ready-${p.issue}-${pushed.head_sha}",
		})?
		status = Mediated.get_pr_status!({ since_feedback_digest: "" })?
		Ok(WaitPr({
			issue: p.issue,
			branch: p.branch,
			spec_artifact: p.spec_artifact,
			proof_artifact: p.proof_artifact,
			visual_artifact: p.visual_artifact,
			arch_summary: p.arch_summary,
			review_ledger: p.review_ledger,
			pr_number: pr.pr_number,
			feedback_digest: status.feedback_digest,
			round: p.round,
		}))
	}

	# --- Phase 6: Babysit PR (WIP+draft immediately on pushback; ready -> WaitMerge, never auto-merge) ---

	on_babysit_pr! : Generated.BabysitPrPayload, Workdir => Try(Generated.NextBabysitPr, _)
	on_babysit_pr! = |p, _wd| {
		status = Mediated.get_pr_status!({ since_feedback_digest: p.feedback_digest })?
		if status.new_feedback != "" {
			# Hard safety override from `deliver`: IMMEDIATELY convert PR to draft + WIP: BEFORE reworking!
			_ = Mediated.open_or_update_pr!({
				title: "WIP: Fix issue #${p.issue}: addressing pushback",
				body: "Converted to WIP draft while resolving PR feedback: ${status.new_feedback}",
				draft: True,
				attachments: [],
			})?
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "pr_pushback: ${status.new_feedback}",
				round: p.round,
				pr_number: p.pr_number,
				wip: True,
			}))
		} else if status.has_conflicts {
			Ok(Rework({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				feedback: "merge_conflict_with_${status.base_sha}",
				round: p.round,
				pr_number: p.pr_number,
				wip: False,
			}))
		} else if !status.checks_green {
			Ok(WaitPr({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				proof_artifact: p.proof_artifact,
				visual_artifact: p.visual_artifact,
				arch_summary: p.arch_summary,
				review_ledger: p.review_ledger,
				pr_number: p.pr_number,
				feedback_digest: status.feedback_digest,
				round: p.round,
			}))
		} else {
			# Readiness gate passed -> park at Owner Merge Checkpoint (never merges automatically).
			Ok(WaitMerge({
				issue: p.issue,
				branch: p.branch,
				spec_artifact: p.spec_artifact,
				pr_number: p.pr_number,
				head_sha: status.head_sha,
				feedback_digest: status.feedback_digest,
			}))
		}
	}

	# --- Rework: fix feedback with implementer + pinned `rework` skill, always re-enters Phase 2 ---

	on_rework! : Generated.ReworkPayload, Workdir => Try(Generated.NextRework, _)
	on_rework! = |p, _wd| {
		res = dispatch_seat!(
			Implementer,
			[Rework],
			"Rework #${p.issue} (${p.branch}), named-file commits only. Address: ${p.feedback}",
			"diff",
		)?
		match res.status {
			Completed =>
				Ok(Prove({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					round: p.round + 1,
					pr_number: p.pr_number,
					wip: p.wip,
				}))
			_ => {
				followup = Mediated.tracker_create_issue!({
					title: "Follow-up: rework blocked on #${p.issue}",
					body: "Could not resolve: ${p.feedback}",
					logical_key: "followup-${p.issue}-${p.round.to_str()}",
				})?
				Ok(Failed({ issue: p.issue, reason: "rework_exhausted", followup_issue: followup }))
			}
		}
	}

	# --- Merge: woken ONLY by explicit Owner approval; host re-verifies head SHA + feedback digest ---

	on_merge! : Generated.MergePayload, Workdir => Try(Generated.NextMerge, _)
	on_merge! = |p, _wd| {
		match Mediated.request_merge!({}) {
			Ok(merged) => {
				_ = Mediated.tracker_transition!({ target_state: "closed", label: "merged" })?
				Ok(Merged({ issue: p.issue, pr_number: p.pr_number, merged_sha: merged.merged_sha }))
			}
			Err(StaleApproval(reason)) => {
				_ = Mediated.open_or_update_pr!({
					title: "WIP: Fix issue #${p.issue}: stale approval recovery",
					body: "Converted to WIP draft after stale approval: ${reason}",
					draft: True,
					attachments: [],
				})?
				Ok(Rework({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					feedback: "stale_approval: ${reason}",
					round: 1,
					pr_number: p.pr_number,
					wip: True,
				}))
			}
			Err(MergeConflict(reason)) =>
				Ok(Rework({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					feedback: "merge_conflict: ${reason}",
					round: 1,
					pr_number: p.pr_number,
					wip: False,
				}))
			Err(ChecksNotGreen(_)) =>
				Ok(WaitMerge({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					pr_number: p.pr_number,
					head_sha: p.head_sha,
					feedback_digest: p.feedback_digest,
				}))
			Err(other) =>
				Ok(Rework({
					issue: p.issue,
					branch: p.branch,
					spec_artifact: p.spec_artifact,
					feedback: "merge_refused: ${Str.inspect(other)}",
					round: 1,
					pr_number: p.pr_number,
					wip: False,
				}))
		}
	}
}

wave_req : Generated.SeatId, List(Generated.SkillId), Str, Str -> Mediated.AgentRequest
wave_req = |seat, skills, prompt, required_output| {
	roster_entry: Generated.seat_id_to_str(seat),
	skills: List.map(skills, Generated.skill_id_to_str),
	prompt,
	required_output,
}

dispatch_seat! : Generated.SeatId, List(Generated.SkillId), Str, Str => Try(Mediated.AgentReceipt, Mediated.OpErr)
dispatch_seat! = |seat, skills, prompt, required_output|
	Mediated.dispatch_agent!(wave_req(seat, skills, prompt, required_output))
