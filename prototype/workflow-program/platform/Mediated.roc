import Host

## Mediated daemon surface (#13, #14, #33) over inherited fd 3 framed JSON-RPC 2.0.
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

	AgentRequest : {
		roster_entry : Str,
		skills : List(Str),
		prompt : Str,
		required_output : Str,
	}

	AgentReceipt : {
		roster_entry : Str,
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

	# 1. dispatchAgent (AtMostOncePerRetry; declares project-owned skills explicitly)
	dispatch_agent! : AgentRequest => Try(AgentReceipt, OpErr)
	dispatch_agent! = |req| {
		params = encode_agent_request(req)
		resp = call_rpc!("dispatchAgent", params)?
		Ok({
			roster_entry: req.roster_entry,
			status: parse_agent_status(extract_field(resp, "status")),
			summary: extract_field(resp, "summary"),
			artifact_path: extract_field(resp, "artifact_path"),
			transcript_ref: extract_field(resp, "transcript_ref"),
		})
	}

	# 1b. dispatchWave (AtMostOncePerRetry; runs multiple fresh-context agent seats in parallel)
	dispatch_wave! : List(AgentRequest) => Try(List(AgentReceipt), OpErr)
	dispatch_wave! = |reqs| {
		encoded = Str.join_with(List.map(reqs, encode_agent_request), ",")
		params = "{\"requests\":[${encoded}]}"
		resp = call_rpc!("dispatchWave", params)?
		match U64.from_str(extract_field(resp, "count")) {
			Ok(count) =>
				if count == 0 {
					Err(ProviderFailed("empty_wave_response"))
				} else {
					Ok(collect_wave_receipts(resp, 0, count, []))
				}
			Err(_) =>
				Err(ProviderFailed("invalid_wave_count"))
		}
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

encode_agent_request : Mediated.AgentRequest -> Str
encode_agent_request = |req| {
	skill_items = Str.join_with(List.map(req.skills, json_str), ",")
	"{\"roster_entry\":${json_str(req.roster_entry)},\"skills\":[${skill_items}],\"prompt\":${json_str(req.prompt)},\"required_output\":${json_str(req.required_output)}}"
}

parse_agent_status : Str -> Mediated.AgentStatus
parse_agent_status = |raw|
	match raw {
		"completed" => Completed
		"incomplete" => Incomplete
		"stalled" => Stalled
		"crashed" => Crashed
		"exhausted" => Exhausted
		"blocked" => Blocked
		_ => Refused
	}

collect_wave_receipts : Str, U64, U64, List(Mediated.AgentReceipt) -> List(Mediated.AgentReceipt)
collect_wave_receipts = |resp, idx, count, acc|
	if idx >= count {
		acc
	} else {
		p = "r${idx.to_str()}_"
		rec : Mediated.AgentReceipt
		rec = {
			roster_entry: extract_field(resp, "${p}roster_entry"),
			status: parse_agent_status(extract_field(resp, "${p}status")),
			summary: extract_field(resp, "${p}summary"),
			artifact_path: extract_field(resp, "${p}artifact_path"),
			transcript_ref: extract_field(resp, "${p}transcript_ref"),
		}
		collect_wave_receipts(resp, idx + 1, count, List.append(acc, rec))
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

## Extract and unescape a flat JSON string field `"key":"value"` or `"key": "value"`.
extract_field : Str, Str -> Str
extract_field = |json, key| {
	needle = "\"${key}\":"
	match Str.split_first(json, needle) {
		Err(_) => ""
		Ok({ before: _, after }) => {
			trimmed = Str.trim_start(after)
			match Str.split_first(trimmed, "\"") {
				Ok({ before: "", after: rest }) => unescape_json_str(take_json_string(rest))
				_ => ""
			}
		}
	}
}

take_json_string : Str -> Str
take_json_string = |s| {
	bytes = Str.to_utf8(s)
	go = |idx, escaped, acc|
		match List.get(bytes, idx) {
			Err(_) => acc
			Ok(b) =>
				if escaped {
					go(idx + 1, False, List.append(acc, b))
				} else if b == 92 {
					go(idx + 1, True, List.append(acc, b))
				} else if b == 34 {
					acc
				} else {
					go(idx + 1, False, List.append(acc, b))
				}
		}
	match Str.from_utf8(go(0, False, [])) {
		Ok(v) => v
		Err(_) => ""
	}
}

unescape_json_str : Str -> Str
unescape_json_str = |s| {
	bytes = Str.to_utf8(s)
	go = |idx, acc|
		match List.get(bytes, idx) {
			Err(_) => acc
			Ok(b) =>
				if b == 92 {
					match List.get(bytes, idx + 1) {
						Err(_) => List.append(acc, b)
						Ok(next) =>
							match next {
								110 => go(idx + 2, List.append(acc, 10))
								114 => go(idx + 2, List.append(acc, 13))
								116 => go(idx + 2, List.append(acc, 9))
								34 => go(idx + 2, List.append(acc, 34))
								92 => go(idx + 2, List.append(acc, 92))
								47 => go(idx + 2, List.append(acc, 47))
								_ => go(idx + 2, List.append(acc, next))
							}
					}
				} else {
					go(idx + 1, List.append(acc, b))
				}
		}
	match Str.from_utf8(go(0, [])) {
		Ok(v) => v
		Err(_) => s
	}
}
