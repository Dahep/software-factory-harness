## GENERATED from workflow.toml (illustrative prototype output for #17).
## Defines:
## - Immutable references-only per-state payload records (#12)
## - `WorkState` (only `work` states have handlers)
## - Per-state structural tag union `Next*` return types (undeclared targets fail compile)
## - Activation envelope + stdin/stdout wire codec

Generated :: [].{
	# --- Per-state payloads (identifiers, digests, artifact paths, feedback only) ---

	TriagePayload : { issue : Str, attempt : U64 }
	WaitTriagePayload : { issue : Str, decision_artifact : Str }
	ImplementPayload : { issue : Str, branch : Str, plan_artifact : Str }
	GatePayload : { issue : Str, branch : Str, round : U64 }
	ReviewPayload : { issue : Str, branch : Str, gate_artifact : Str, round : U64 }
	OpenPrPayload : { issue : Str, branch : Str, review_artifact : Str, round : U64 }
	WaitPrPayload : { issue : Str, branch : Str, pr_number : Str, feedback_digest : Str, round : U64 }
	CheckPrPayload : { issue : Str, branch : Str, pr_number : Str, feedback_digest : Str, round : U64 }
	ReworkPayload : { issue : Str, branch : Str, feedback : Str, round : U64 }
	WaitMergePayload : { issue : Str, branch : Str, pr_number : Str, head_sha : Str, feedback_digest : Str }
	MergePayload : { issue : Str, branch : Str, pr_number : Str, head_sha : Str, feedback_digest : Str }
	MergedPayload : { issue : Str, pr_number : Str, merged_sha : Str }
	AbandonedPayload : { issue : Str, reason : Str }
	FailedPayload : { issue : Str, reason : Str, followup_issue : Str }

	# --- Only `work` states are dispatched to handlers (`wait` & `terminal` have no handler) ---

	WorkState : [
		Triage(TriagePayload),
		Implement(ImplementPayload),
		Gate(GatePayload),
		Review(ReviewPayload),
		OpenPr(OpenPrPayload),
		CheckPr(CheckPrPayload),
		Rework(ReworkPayload),
		Merge(MergePayload),
	]

	# --- Per-state allowed next states (`allowed : State -> [State]`, enforced by Roc compiler) ---

	NextTriage : [WaitTriage(WaitTriagePayload), Failed(FailedPayload)]
	NextImplement : [Gate(GatePayload), Failed(FailedPayload)]
	NextGate : [Review(ReviewPayload), Rework(ReworkPayload)]
	NextReview : [OpenPr(OpenPrPayload), Rework(ReworkPayload)]
	NextOpenPr : [WaitPr(WaitPrPayload), Rework(ReworkPayload)]
	NextCheckPr : [WaitMerge(WaitMergePayload), WaitPr(WaitPrPayload), Rework(ReworkPayload)]
	NextRework : [Gate(GatePayload), Failed(FailedPayload)]
	NextMerge : [Merged(MergedPayload), Rework(ReworkPayload), WaitMerge(WaitMergePayload)]

	AnyState : [
		Triage(TriagePayload),
		WaitTriage(WaitTriagePayload),
		Implement(ImplementPayload),
		Gate(GatePayload),
		Review(ReviewPayload),
		OpenPr(OpenPrPayload),
		WaitPr(WaitPrPayload),
		CheckPr(CheckPrPayload),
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
		round = parse_u64(field(raw, "round"))
		state = match kind {
			"triage" => Ok(Triage({ issue, attempt: parse_u64(field(raw, "attempt")) }))
			"implement" => Ok(Implement({ issue, branch, plan_artifact: field(raw, "plan_artifact") }))
			"gate" => Ok(Gate({ issue, branch, round }))
			"review" => Ok(Review({ issue, branch, gate_artifact: field(raw, "gate_artifact"), round }))
			"open_pr" => Ok(OpenPr({ issue, branch, review_artifact: field(raw, "review_artifact"), round }))
			"check_pr" => Ok(CheckPr({ issue, branch, pr_number: field(raw, "pr_number"), feedback_digest: field(raw, "feedback_digest"), round }))
			"rework" => Ok(Rework({ issue, branch, feedback: field(raw, "feedback"), round }))
			"merge" => Ok(Merge({ issue, branch, pr_number: field(raw, "pr_number"), head_sha: field(raw, "head_sha"), feedback_digest: field(raw, "feedback_digest") }))
			_ => Err(BadActivation("unknown_or_non_work_state:${kind}"))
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
				"{\"state\":\"implement\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"plan_artifact\":${js(p.plan_artifact)}}"
			Gate(p) =>
				"{\"state\":\"gate\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"round\":\"${p.round.to_str()}\"}"
			Review(p) =>
				"{\"state\":\"review\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"gate_artifact\":${js(p.gate_artifact)},\"round\":\"${p.round.to_str()}\"}"
			OpenPr(p) =>
				"{\"state\":\"open_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"review_artifact\":${js(p.review_artifact)},\"round\":\"${p.round.to_str()}\"}"
			WaitPr(p) =>
				"{\"state\":\"wait_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"pr_number\":${js(p.pr_number)},\"feedback_digest\":${js(p.feedback_digest)},\"round\":\"${p.round.to_str()}\"}"
			CheckPr(p) =>
				"{\"state\":\"check_pr\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"pr_number\":${js(p.pr_number)},\"feedback_digest\":${js(p.feedback_digest)},\"round\":\"${p.round.to_str()}\"}"
			Rework(p) =>
				"{\"state\":\"rework\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"feedback\":${js(p.feedback)},\"round\":\"${p.round.to_str()}\"}"
			WaitMerge(p) =>
				"{\"state\":\"wait_merge\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"pr_number\":${js(p.pr_number)},\"head_sha\":${js(p.head_sha)},\"feedback_digest\":${js(p.feedback_digest)}}"
			Merge(p) =>
				"{\"state\":\"merge\",\"issue\":${js(p.issue)},\"branch\":${js(p.branch)},\"pr_number\":${js(p.pr_number)},\"head_sha\":${js(p.head_sha)},\"feedback_digest\":${js(p.feedback_digest)}}"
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
