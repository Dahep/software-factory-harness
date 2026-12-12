## GENERATED from workflow.toml (illustrative prototype output for #17).
## Encodes the `deliver` skill's 6 phases + Triage + Merge as compiler-checked states.
## Returning any undeclared target state (e.g. Implement skipping Prove, Prove skipping ArchCycle,
## or BabysitPr jumping straight to Merge) is a hard compile error in Roc.

Generated :: [].{
	# --- Per-state immutable references-only payloads (#12) ---

	TriagePayload : { issue : Str, attempt : U64 }
	WaitTriagePayload : { issue : Str, decision_artifact : Str }
	ImplementPayload : { issue : Str, branch : Str, spec_artifact : Str }
	ProvePayload : { issue : Str, branch : Str, spec_artifact : Str, round : U64, pr_number : Str, wip : Bool }
	ArchCyclePayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, round : U64, pr_number : Str, wip : Bool }
	ArchVerifyPayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, test_hash_before : Str, arch_summary : Str, round : U64, pr_number : Str, wip : Bool }
	ReviewCyclePayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, arch_summary : Str, round : U64, pr_number : Str, wip : Bool }
	SyncAndOpenPrPayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, arch_summary : Str, review_ledger : Str, round : U64, pr_number : Str, wip : Bool }
	WaitPrPayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, arch_summary : Str, review_ledger : Str, pr_number : Str, feedback_digest : Str, round : U64 }
	BabysitPrPayload : { issue : Str, branch : Str, spec_artifact : Str, proof_artifact : Str, visual_artifact : Str, arch_summary : Str, review_ledger : Str, pr_number : Str, feedback_digest : Str, round : U64 }
	ReworkPayload : { issue : Str, branch : Str, spec_artifact : Str, feedback : Str, round : U64, pr_number : Str, wip : Bool }
	WaitMergePayload : { issue : Str, branch : Str, spec_artifact : Str, pr_number : Str, head_sha : Str, feedback_digest : Str }
	MergePayload : { issue : Str, branch : Str, spec_artifact : Str, pr_number : Str, head_sha : Str, feedback_digest : Str }
	MergedPayload : { issue : Str, pr_number : Str, merged_sha : Str }
	AbandonedPayload : { issue : Str, reason : Str }
	FailedPayload : { issue : Str, reason : Str, followup_issue : Str }

	# --- Only `work` states enter handlers (`wait` and `terminal` have no handler) ---

	WorkState : [
		Triage(TriagePayload),
		Implement(ImplementPayload),
		Prove(ProvePayload),
		ArchCycle(ArchCyclePayload),
		ArchVerify(ArchVerifyPayload),
		ReviewCycle(ReviewCyclePayload),
		SyncAndOpenPr(SyncAndOpenPrPayload),
		BabysitPr(BabysitPrPayload),
		Rework(ReworkPayload),
		Merge(MergePayload),
	]

	# --- Per-state allowed next states (`allowed : State -> [State]`, enforced by Roc compiler) ---

	NextTriage : [WaitTriage(WaitTriagePayload), Failed(FailedPayload)]
	NextImplement : [Prove(ProvePayload), Failed(FailedPayload)]
	NextProve : [ArchCycle(ArchCyclePayload), Rework(ReworkPayload)]
	NextArchCycle : [ArchVerify(ArchVerifyPayload), Rework(ReworkPayload)]
	NextArchVerify : [ReviewCycle(ReviewCyclePayload), Rework(ReworkPayload)]
	NextReviewCycle : [SyncAndOpenPr(SyncAndOpenPrPayload), Rework(ReworkPayload), Failed(FailedPayload)]
	NextSyncAndOpenPr : [WaitPr(WaitPrPayload), Prove(ProvePayload), Rework(ReworkPayload)]
	NextBabysitPr : [WaitMerge(WaitMergePayload), WaitPr(WaitPrPayload), Rework(ReworkPayload)]
	NextRework : [Prove(ProvePayload), Failed(FailedPayload)]
	NextMerge : [Merged(MergedPayload), Rework(ReworkPayload), WaitMerge(WaitMergePayload)]

	AnyState : [
		Triage(TriagePayload),
		WaitTriage(WaitTriagePayload),
		Implement(ImplementPayload),
		Prove(ProvePayload),
		ArchCycle(ArchCyclePayload),
		ArchVerify(ArchVerifyPayload),
		ReviewCycle(ReviewCyclePayload),
		SyncAndOpenPr(SyncAndOpenPrPayload),
		WaitPr(WaitPrPayload),
		BabysitPr(BabysitPrPayload),
		Rework(ReworkPayload),
		WaitMerge(WaitMergePayload),
		Merge(MergePayload),
		Merged(MergedPayload),
		Abandoned(AbandonedPayload),
		Failed(FailedPayload),
	]

	Activation : {
		activation_id : Str,
		cause : Str,
		state : WorkState,
	}

	decode_activation : Str -> Try(Activation, [BadActivation(Str)])
	decode_activation = |raw| {
		activation_id = field(raw, "activation_id")
		cause = field(raw, "cause")
		kind = field(raw, "state")
		issue = field(raw, "issue")
		branch = field(raw, "branch")
		spec_artifact = field(raw, "spec_artifact")
		proof_artifact = field(raw, "proof_artifact")
		visual_artifact = field(raw, "visual_artifact")
		arch_summary = field(raw, "arch_summary")
		review_ledger = field(raw, "review_ledger")
		pr_number = field(raw, "pr_number")
		feedback_digest = field(raw, "feedback_digest")
		round = parse_u64(field(raw, "round"))
		wip = field(raw, "wip") == "true"
		state = match kind {
			"triage" =>
				Ok(Triage({ issue, attempt: parse_u64(field(raw, "attempt")) }))
			"implement" =>
				Ok(Implement({ issue, branch, spec_artifact }))
			"prove" =>
				Ok(Prove({ issue, branch, spec_artifact, round, pr_number, wip }))
			"arch_cycle" =>
				Ok(ArchCycle({ issue, branch, spec_artifact, proof_artifact, visual_artifact, round, pr_number, wip }))
			"arch_verify" =>
				Ok(ArchVerify({
					issue,
					branch,
					spec_artifact,
					proof_artifact,
					visual_artifact,
					test_hash_before: field(raw, "test_hash_before"),
					arch_summary,
					round,
					pr_number,
					wip,
				}))
			"review_cycle" =>
				Ok(ReviewCycle({ issue, branch, spec_artifact, proof_artifact, visual_artifact, arch_summary, round, pr_number, wip }))
			"sync_and_open_pr" =>
				Ok(SyncAndOpenPr({ issue, branch, spec_artifact, proof_artifact, visual_artifact, arch_summary, review_ledger, round, pr_number, wip }))
			"babysit_pr" =>
				Ok(BabysitPr({ issue, branch, spec_artifact, proof_artifact, visual_artifact, arch_summary, review_ledger, pr_number, feedback_digest, round }))
			"rework" =>
				Ok(Rework({ issue, branch, spec_artifact, feedback: field(raw, "feedback"), round, pr_number, wip }))
			"merge" =>
				Ok(Merge({ issue, branch, spec_artifact, pr_number, head_sha: field(raw, "head_sha"), feedback_digest }))
			_ =>
				Err(BadActivation("unknown_or_non_work_state:${kind}"))
		}
		match state {
			Ok(s) => Ok({ activation_id, cause, state: s })
			Err(e) => Err(e)
		}
	}

	encode_state : AnyState -> Str
	encode_state = |s|
		match s {
			Triage(p) =>
				"{\"state\":\"triage\",\"issue\":${js(p.issue)},\"attempt\":\"${p.attempt.to_str()}\"}"
			WaitTriage(p) =>
				"{\"state\":\"wait_triage\",\"issue\":${js(p.issue)},\"decision_artifact\":${js(p.decision_artifact)}}"
			Implement(p) =>
				"{\"state\":\"implement\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)}}"
			Prove(p) =>
				"{\"state\":\"prove\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			ArchCycle(p) =>
				"{\"state\":\"arch_cycle\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			ArchVerify(p) =>
				"{\"state\":\"arch_verify\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"test_hash_before\":${js(p.test_hash_before)},\"arch_summary\":${js(p.arch_summary)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			ReviewCycle(p) =>
				"{\"state\":\"review_cycle\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"arch_summary\":${js(p.arch_summary)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			SyncAndOpenPr(p) =>
				"{\"state\":\"sync_and_open_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"arch_summary\":${js(p.arch_summary)},\"review_ledger\":${js(p.review_ledger)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			WaitPr(p) =>
				"{\"state\":\"wait_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"arch_summary\":${js(p.arch_summary)},\"review_ledger\":${js(p.review_ledger)},\"pr_number\":${js(p.pr_number)},\"feedback_digest\":${js(p.feedback_digest)},\"round\":\"${p.round.to_str()}\"}"
			BabysitPr(p) =>
				"{\"state\":\"babysit_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"proof_artifact\":${js(p.proof_artifact)},\"visual_artifact\":${js(p.visual_artifact)},\"arch_summary\":${js(p.arch_summary)},\"review_ledger\":${js(p.review_ledger)},\"pr_number\":${js(p.pr_number)},\"feedback_digest\":${js(p.feedback_digest)},\"round\":\"${p.round.to_str()}\"}"
			Rework(p) =>
				"{\"state\":\"rework\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"feedback\":${js(p.feedback)},\"round\":\"${p.round.to_str()}\",\"pr_number\":${js(p.pr_number)},\"wip\":${jb(p.wip)}}"
			WaitMerge(p) =>
				"{\"state\":\"wait_merge\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"pr_number\":${js(p.pr_number)},\"head_sha\":${js(p.head_sha)},\"feedback_digest\":${js(p.feedback_digest)}}"
			Merge(p) =>
				"{\"state\":\"merge\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"spec_artifact\":${js(p.spec_artifact)},\"pr_number\":${js(p.pr_number)},\"head_sha\":${js(p.head_sha)},\"feedback_digest\":${js(p.feedback_digest)}}"
			Merged(p) =>
				"{\"state\":\"merged\",\"issue\":${js(p.issue)},\"pr_number\":${js(p.pr_number)},\"merged_sha\":${js(p.merged_sha)}}"
			Abandoned(p) =>
				"{\"state\":\"abandoned\",\"issue\":${js(p.issue)},\"reason\":${js(p.reason)}}"
			Failed(p) =>
				"{\"state\":\"failed\",\"issue\":${js(p.issue)},\"reason\":${js(p.reason)},\"followup_issue\":${js(p.followup_issue)}}"
		}
}

js : Str -> Str
js = |s| {
	s1 = Str.replace_each(s, "\\", "\\\\")
	s2 = Str.replace_each(s1, "\"", "\\\"")
	s3 = Str.replace_each(s2, "\n", "\\n")
	s4 = Str.replace_each(s3, "\r", "\\r")
	s5 = Str.replace_each(s4, "\t", "\\t")
	"\"${s5}\""
}

jb : Bool -> Str
jb = |b| if b { "\"true\"" } else { "\"false\"" }

field : Str, Str -> Str
field = |json, key| {
	needle = "\"${key}\":\""
	match Str.split_first(json, needle) {
		Err(_) => ""
		Ok({ before: _, after }) =>
			match Str.split_first(after, "\"") {
				Ok({ before, after: _ }) => before
				Err(_) => ""
			}
	}
}

parse_u64 : Str -> U64
parse_u64 = |s|
	match U64.from_str(s) {
		Ok(n) => n
		Err(_) => 0
	}
