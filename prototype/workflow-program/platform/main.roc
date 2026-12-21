## Minimal custom Factory Roc 0.1.0-RC2 platform (throwaway prototype for #17).
## Owns the process entrypoint, FD_CLOEXEC on inherited fd 3, framed JSON-RPC 2.0,
## Workdir subprocess execution, and the closed 8-operation mediated daemon surface (#13).
platform ""
	requires {} {
		main! : Workdir => Try({}, [Exit(I32), ..])
	}
	exposes [Io, Workdir, Mediated]
	packages {}
	provides { "roc_main": main_for_host! }
	hosted {
		"factory_stdin_read_all": Host.stdin_read_all!,
		"factory_stdout_line": Host.stdout_line!,
		"factory_stderr_line": Host.stderr_line!,
		"factory_env_var": Host.env_var!,
		"factory_fs_read": Host.fs_read!,
		"factory_fs_write": Host.fs_write!,
		"factory_cmd_run": Host.cmd_run!,
		"factory_rpc_call": Host.rpc_call!,
	}
	targets: {
		inputs_dir: "targets/",
		x64musl: { inputs: ["rcrt1.o", "libhost.a", app, "libc.a", "libzigc.a", "libcompiler_rt.a"] },
	}

import Host
import Io
import Workdir
import Mediated

main_for_host! : {} => I32
main_for_host! = |{}|
	match Workdir.from_env!({}) {
		Err(e) => {
			Io.stderr_line!("workdir init error: ${Str.inspect(e)}")
			2
		}
		Ok(wd) =>
			match main!(wd) {
				Ok({}) => 0
				Err(Exit(code)) => code
				Err(other) => {
					Io.stderr_line!("unhandled workflow error: ${Str.inspect(other)}")
					1
				}
			}
	}
