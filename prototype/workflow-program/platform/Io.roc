import Host

Io :: [].{
	read_stdin! : {} => Str
	read_stdin! = |{}| Host.stdin_read_all!({})

	stdout_line! : Str => {}
	stdout_line! = |line| Host.stdout_line!(line)

	stderr_line! : Str => {}
	stderr_line! = |line| Host.stderr_line!(line)

	env_var! : Str => Try(Str, [EnvErr(Str)])
	env_var! = |name|
		match Host.env_var!(name) {
			Ok(v) => Ok(v)
			Err(e) => Err(EnvErr(e))
		}
}
