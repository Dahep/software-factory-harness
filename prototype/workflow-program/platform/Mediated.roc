import Host

## Closed 8-operation mediated daemon surface (#13) over inherited fd 3 framed JSON-RPC 2.0.
## Idempotency keys `(activation_id, op, call_seq)` are auto-generated in host.zig.
Mediated :: [].{
	OpErr : [
		StaleApproval(Str),
		ChecksNotGreen(Str),
		MergeConflict(Str),
		NotApproved(Str),
		RateLimited(Str),
		ProviderFailed(Str),
		Interrupted(Str),
	]

	AgentStatus : [Completed, Incomplete, Stalled, Crashed, Exhausted, Blocked, Refused]

	AgentReceipt : {
		status : AgentStatus,
		summary : Str,
		artifact_path : Str,
		transcript_ref : Str,
	}

	PushReceipt : {
		branch : Str,
		head_sha : Str,
	}

	PrReceipt : {
		pr_number : Str,
		pr_url : Str,
		head_sha : Str,
	}

	PrStatus : {
		state : Str,
		head_sha : Str,
		base_sha : Str,
		checks_green : Bool,
		has_conflicts : Bool,
		feedback_digest : Str,
		new_feedback : Str,
	}

	MergeReceipt : {
		merged_sha : Str,
	}

	# 1. dispatchAgent (AtMostOncePerRetry)
	dispatch_agent! : { roster_entry : Str, prompt : Str, required_output : Str } => Try(AgentReceipt, OpErr)
	dispatch_agent! = |req| {
		params = "{\"roster_entry\":${json_str(req.roster_entry)},\"prompt\":${json_str(req.prompt)},\"required_output\":${json_str(req.required_output)}}"
		resp = call_rpc!("dispatchAgent", params)?
		status = match extract_field(resp, "status") {
			"completed" => Completed
			"incomplete" => Incomplete
			"stalled" => Stalled
			"crashed" => Crashed
			"exhausted" => Exhausted
			"blocked" => Blocked
			_ => Refused
		}
		Ok({
			status,
			summary: extract_field(resp, "summary"),
			artifact_path: extract_field(resp, "artifact_path"),
			transcript_ref: extract_field(resp, "transcript_ref"),
		})
	}

	# 2. push (AtLeastOncePerRetry)
	push! : {} => Try(PushReceipt, OpErr)
	push! = |{}| {
		resp = call_rpc!("push", "{}")?
		Ok({
			branch: extract_field(resp, "branch"),
			head_sha: extract_field(resp, "head_sha"),
		})
	}

	# 3. openOrUpdatePR (AtLeastOncePerRetry; draft=true supports WIP-on-pushback, attachments uploads Task visual-proof artifacts host-side)
	open_or_update_pr! : { title : Str, body : Str, draft : Bool, attachments : List(Str) } => Try(PrReceipt, OpErr)
	open_or_update_pr! = |req| {
		draft_s = if req.draft { "true" } else { "false" }
		att_items = Str.join_with(List.map(req.attachments, json_str), ",")
		params = "{\"title\":${json_str(req.title)},\"body\":${json_str(req.body)},\"draft\":${draft_s},\"attachments\":[${att_items}]}"
		resp = call_rpc!("openOrUpdatePR", params)?
		Ok({
			pr_number: extract_field(resp, "pr_number"),
			pr_url: extract_field(resp, "pr_url"),
			head_sha: extract_field(resp, "head_sha"),
		})
	}

	# 4. getPRStatus (AtLeastOncePerRetry, read-only, works on tier none)
	get_pr_status! : { since_feedback_digest : Str } => Try(PrStatus, OpErr)
	get_pr_status! = |req| {
		params = "{\"since_feedback_digest\":${json_str(req.since_feedback_digest)}}"
		resp = call_rpc!("getPRStatus", params)?
		Ok({
			state: extract_field(resp, "state"),
			head_sha: extract_field(resp, "head_sha"),
			base_sha: extract_field(resp, "base_sha"),
			checks_green: extract_field(resp, "checks_green") == "true",
			has_conflicts: extract_field(resp, "has_conflicts") == "true",
			feedback_digest: extract_field(resp, "feedback_digest"),
			new_feedback: extract_field(resp, "new_feedback"),
		})
	}

	# 5. requestMerge (AtLeastOncePerRetry, host-side re-verified against live approval)
	request_merge! : {} => Try(MergeReceipt, OpErr)
	request_merge! = |{}| {
		resp = call_rpc!("requestMerge", "{}")?
		Ok({
			merged_sha: extract_field(resp, "merged_sha"),
		})
	}

	# 6. trackerTransition (AtLeastOncePerRetry)
	tracker_transition! : { target_state : Str, label : Str } => Try(Str, OpErr)
	tracker_transition! = |req| {
		params = "{\"target_state\":${json_str(req.target_state)},\"label\":${json_str(req.label)}}"
		resp = call_rpc!("trackerTransition", params)?
		Ok(extract_field(resp, "applied"))
	}

	# 7. trackerComment (AtMostOncePerRetry)
	tracker_comment! : { body : Str, logical_key : Str } => Try(Str, OpErr)
	tracker_comment! = |req| {
		params = "{\"body\":${json_str(req.body)},\"logical_key\":${json_str(req.logical_key)}}"
		resp = call_rpc!("trackerComment", params)?
		Ok(extract_field(resp, "comment_id"))
	}

	# 8. trackerCreateIssue (AtMostOncePerRetry, capped at 1 per activation)
	tracker_create_issue! : { title : Str, body : Str, logical_key : Str } => Try(Str, OpErr)
	tracker_create_issue! = |req| {
		params = "{\"title\":${json_str(req.title)},\"body\":${json_str(req.body)},\"logical_key\":${json_str(req.logical_key)}}"
		resp = call_rpc!("trackerCreateIssue", params)?
		Ok(extract_field(resp, "issue_number"))
	}
}

call_rpc! : Str, Str => Try(Str, Mediated.OpErr)
call_rpc! = |method, params|
	match Host.rpc_call!(method, params) {
		Err(e) => Err(Interrupted(e))
		Ok(resp) =>
			if Str.contains(resp, "\"error\":") {
				code = extract_field(resp, "code")
				msg = extract_field(resp, "message")
				match code {
					"stale_approval" => Err(StaleApproval(msg))
					"checks_not_green" => Err(ChecksNotGreen(msg))
					"merge_conflict" => Err(MergeConflict(msg))
					"not_approved" => Err(NotApproved(msg))
					"rate_limited" => Err(RateLimited(msg))
					"interrupted" => Err(Interrupted(msg))
					_ => Err(ProviderFailed(msg))
				}
			} else {
				Ok(resp)
			}
	}

json_str : Str -> Str
json_str = |s| {
	s1 = Str.replace_each(s, "\\", "\\\\")
	s2 = Str.replace_each(s1, "\"", "\\\"")
	s3 = Str.replace_each(s2, "\n", "\\n")
	s4 = Str.replace_each(s3, "\r", "\\r")
	s5 = Str.replace_each(s4, "\t", "\\t")
	"\"${s5}\""
}

## Throwaway prototype field extractor for flat JSON string fields: `"key":"value"`.
extract_field : Str, Str -> Str
extract_field = |json, key| {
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
