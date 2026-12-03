app [main!] { pf: platform "../platform/main.roc" }

import pf.Io
import pf.Workdir
import Generated
import Loop

## Exhaustive dispatch across every `work` state in `Generated.WorkState`.
## Deleting any branch here is a hard compile error in Roc (`non exhaustive match`).
dispatch! : Generated.WorkState, Workdir => Try(Generated.AnyState, _)
dispatch! = |state, wd|
	match state {
		Triage(p) =>
			match Loop.on_triage!(p, wd)? {
				WaitTriage(x) => Ok(WaitTriage(x))
				Failed(x) => Ok(Failed(x))
			}
		Implement(p) =>
			match Loop.on_implement!(p, wd)? {
				Gate(x) => Ok(Gate(x))
				Failed(x) => Ok(Failed(x))
			}
		Gate(p) =>
			match Loop.on_gate!(p, wd)? {
				Review(x) => Ok(Review(x))
				Rework(x) => Ok(Rework(x))
			}
		Review(p) =>
			match Loop.on_review!(p, wd)? {
				OpenPr(x) => Ok(OpenPr(x))
				Rework(x) => Ok(Rework(x))
			}
		OpenPr(p) =>
			match Loop.on_open_pr!(p, wd)? {
				WaitPr(x) => Ok(WaitPr(x))
				Rework(x) => Ok(Rework(x))
			}
		CheckPr(p) =>
			match Loop.on_check_pr!(p, wd)? {
				WaitMerge(x) => Ok(WaitMerge(x))
				WaitPr(x) => Ok(WaitPr(x))
				Rework(x) => Ok(Rework(x))
			}
		Rework(p) =>
			match Loop.on_rework!(p, wd)? {
				Gate(x) => Ok(Gate(x))
				Failed(x) => Ok(Failed(x))
			}
		Merge(p) =>
			match Loop.on_merge!(p, wd)? {
				Merged(x) => Ok(Merged(x))
				Rework(x) => Ok(Rework(x))
				WaitMerge(x) => Ok(WaitMerge(x))
			}
	}

main! = |wd| {
	raw = Io.read_stdin!({})
	act = match Generated.decode_activation(raw) {
		Ok(a) => a
		Err(e) => {
			Io.stderr_line!("decode error: ${Str.inspect(e)}")
			return Err(Exit(2))
		}
	}
	next = match dispatch!(act.state, wd) {
		Ok(n) => n
		Err(e) => {
			Io.stderr_line!("handler error: ${Str.inspect(e)}")
			return Err(Exit(1))
		}
	}
	Io.stdout_line!(Generated.encode_state(next))
	Ok({})
}
