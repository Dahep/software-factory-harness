import Host

## Explicit Task workdir capability: separates the git working tree from the
## Task artifact directory so triage/review/gate artifacts never pollute PR diffs.
Workdir :: {
	repo_path : Str,
	artifacts_path : Str,
	gates_dir : Str,
}.{
	CmdOutput : {
		exit_code : I64,
		stdout : Str,
		stderr : Str,
	}

	## Platform-internal constructor from daemon environment; opaque Workdir (`::`)
	## prevents workflow code in Loop.roc from forging a Workdir for arbitrary paths.
	from_env! : {} => Try(Workdir, [EnvErr(Str)])
	from_env! = |{}|
		match Host.env_var!("FACTORY_WORKDIR") {
			Err(e) => Err(EnvErr(e))
			Ok(repo_path) =>
				match Host.env_var!("FACTORY_ARTIFACTS") {
					Err(e) => Err(EnvErr(e))
					Ok(artifacts_path) => {
						gates_dir = match Host.env_var!("FACTORY_GATES_DIR") {
							Ok(g) => g
							Err(_) => ""
						}
						Ok(Workdir.{ repo_path, artifacts_path, gates_dir })
					}
				}
		}

	## Run a shell command inside the git working tree.
	## Inherited fd 3 is FD_CLOEXEC, so child commands cannot reach the daemon RPC channel.
	run! : Workdir, Str => Try(CmdOutput, [CmdFailed(Str)])
	run! = |wd, cmd|
		match Host.cmd_run!(wd.repo_path, cmd) {
			Err(e) => Err(CmdFailed(e))
			Ok(raw) => parse_cmd_output(raw)
		}

	## Run a daemon-owned gate script under FACTORY_GATES_DIR inside the worktree.
	## Never prefers `./<script_name>` from the agent-writable worktree when FACTORY_GATES_DIR is set,
	## preventing an implementing agent from replacing gates or secret scans.
	run_gate! : Workdir, Str => Try(CmdOutput, [CmdFailed(Str)])
	run_gate! = |wd, script_name| {
		cmd = if wd.gates_dir != "" {
			"\"${wd.gates_dir}/${script_name}\""
		} else {
			"\"./${script_name}\""
		}
		wd.run!(cmd)
	}

	read_file! : Workdir, Str => Try(Str, [FsErr(Str)])
	read_file! = |wd, rel_path|
		match Host.fs_read!("${wd.repo_path}/${rel_path}") {
			Ok(v) => Ok(v)
			Err(e) => Err(FsErr(e))
		}

	write_artifact! : Workdir, Str, Str => Try(Str, [FsErr(Str)])
	write_artifact! = |wd, name, content| {
		full = "${wd.artifacts_path}/${name}"
		match Host.fs_write!(full, content) {
			Ok(_) => Ok(full)
			Err(e) => Err(FsErr(e))
		}
	}

	read_artifact! : Workdir, Str => Try(Str, [FsErr(Str)])
	read_artifact! = |wd, name|
		match Host.fs_read!("${wd.artifacts_path}/${name}") {
			Ok(v) => Ok(v)
			Err(e) => Err(FsErr(e))
		}
}

parse_cmd_output : Str -> Try(Workdir.CmdOutput, [CmdFailed(Str)])
parse_cmd_output = |raw| {
	match Str.split_first(raw, "|") {
		Err(_) => Err(CmdFailed("malformed_cmd_output"))
		Ok({ before: code_s, after: rest1 }) =>
			match Str.split_first(rest1, "|") {
				Err(_) => Err(CmdFailed("malformed_cmd_output"))
				Ok({ before: len_s, after: payload }) => {
					code = match I64.from_str(code_s) {
						Ok(n) => n
						Err(_) => 1
					}
					out_len = match U64.from_str(len_s) {
						Ok(n) => n
						Err(_) => 0
					}
					bytes = Str.to_utf8(payload)
					out_bytes = List.sublist(bytes, { start: 0, len: out_len })
					err_bytes = List.sublist(bytes, { start: out_len, len: List.len(bytes) - out_len })
					stdout = match Str.from_utf8(out_bytes) {
						Ok(s) => s
						Err(_) => ""
					}
					stderr = match Str.from_utf8(err_bytes) {
						Ok(s) => s
						Err(_) => ""
					}
					Ok({ exit_code: code, stdout, stderr })
				}
			}
	}
}
