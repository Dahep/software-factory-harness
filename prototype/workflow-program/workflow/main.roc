app [main!] { pf: platform "../platform/main.roc" }

import pf.Io
import pf.Workdir
import Generated
import Loop

## Generated exhaustive dispatch across every `work` state in `Generated.WorkState`.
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
				Prove(x) => Ok(Prove(x))
				Failed(x) => Ok(Failed(x))
			}
		Prove(p) =>
			match Loop.on_prove!(p, wd)? {
				ArchCycle(x) => Ok(ArchCycle(x))
				Rework(x) => Ok(Rework(x))
			}
		ArchCycle(p) =>
			match Loop.on_arch_cycle!(p, wd)? {
				ArchVerify(x) => Ok(ArchVerify(x))
				Rework(x) => Ok(Rework(x))
			}
		ArchVerify(p) =>
			match Loop.on_arch_verify!(p, wd)? {
				ReviewCycle(x) => Ok(ReviewCycle(x))
				Rework(x) => Ok(Rework(x))
			}
		ReviewCycle(p) =>
			match Loop.on_review_cycle!(p, wd)? {
				SyncAndOpenPr(x) => Ok(SyncAndOpenPr(x))
				Rework(x) => Ok(Rework(x))
				Failed(x) => Ok(Failed(x))
			}
		SyncAndOpenPr(p) =>
			match Loop.on_sync_and_open_pr!(p, wd)? {
				WaitPr(x) => Ok(WaitPr(x))
				Prove(x) => Ok(Prove(x))
				Rework(x) => Ok(Rework(x))
			}
		BabysitPr(p) =>
			match Loop.on_babysit_pr!(p, wd)? {
				WaitMerge(x) => Ok(WaitMerge(x))
				WaitPr(x) => Ok(WaitPr(x))
				Rework(x) => Ok(Rework(x))
			}
		Rework(p) =>
			match Loop.on_rework!(p, wd)? {
				Prove(x) => Ok(Prove(x))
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
