Host := [].{
	stdin_read_all! : {} => Str
	stdout_line! : Str => {}
	stderr_line! : Str => {}
	env_var! : Str => Try(Str, Str)
	fs_read! : Str => Try(Str, Str)
	fs_write! : Str, Str => Try(Str, Str)
	cmd_run! : Str, Str => Try(Str, Str)
	rpc_call! : Str, Str => Try(Str, Str)
}
