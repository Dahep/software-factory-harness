//! Throwaway Factory Roc 0.1.0-RC2 platform host (prototype for issue #17).
//!
//! Provides:
//! - Standard Roc 0.1.0-RC2 symbol-ABI allocator & crash hooks
//! - Inherited fd 3 framed JSON-RPC 2.0 client (4-byte big-endian length prefix, 1 MiB cap)
//! - FD_CLOEXEC enforced on fd 3 before Roc code runs so handler subprocesses never inherit it
//! - Subprocess execution in Workdir capturing exit code, stdout, and stderr
//! - Minimal Workdir/artifact file read/write and stdin/stdout/env helpers

const std = @import("std");

// Direct C / POSIX externs against musl libc (avoids @cImport removed in Zig 0.17)
const c = struct {
    const EINTR: c_int = 4;
    const F_GETFD: c_int = 1;
    const F_SETFD: c_int = 2;
    const FD_CLOEXEC: c_int = 1;
    const O_RDONLY: c_int = 0;
    const O_WRONLY: c_int = 1;
    const O_CREAT: c_int = 0o100;
    const O_TRUNC: c_int = 0o1000;
    const O_CLOEXEC: c_int = 0o2000000;

    extern "c" fn malloc(size: usize) ?*anyopaque;
    extern "c" fn realloc(ptr: ?*anyopaque, size: usize) ?*anyopaque;
    extern "c" fn free(ptr: ?*anyopaque) void;
    extern "c" fn posix_memalign(memptr: *?*anyopaque, alignment: usize, size: usize) c_int;
    extern "c" fn _exit(status: c_int) noreturn;
    extern "c" fn getenv(name: [*:0]const u8) ?[*:0]u8;
    extern "c" fn open(path: [*:0]const u8, flags: c_int, ...) c_int;
    extern "c" fn close(fd: c_int) c_int;
    extern "c" fn read(fd: c_int, buf: [*]u8, count: usize) isize;
    extern "c" fn write(fd: c_int, buf: [*]const u8, count: usize) isize;
    extern "c" fn fcntl(fd: c_int, cmd: c_int, ...) c_int;
    extern "c" fn pipe(fds: *[2]c_int) c_int;
    extern "c" fn dup2(oldfd: c_int, newfd: c_int) c_int;
    extern "c" fn fork() c_int;
    extern "c" fn chdir(path: [*:0]const u8) c_int;
    extern "c" fn execv(path: [*:0]const u8, argv: [*:null]const ?[*:0]u8) c_int;
    extern "c" fn waitpid(pid: c_int, status: *c_int, options: c_int) c_int;
    const PollFd = extern struct {
        fd: c_int,
        events: i16,
        revents: i16,
    };
    extern "c" fn poll(fds: [*]PollFd, nfds: c_ulong, timeout: c_int) c_int;
    const POLLIN: i16 = 0x0001;
    const POLLHUP: i16 = 0x0010;
    const POLLERR: i16 = 0x0008;
    extern "c" fn __errno_location() *c_int;
};

const MAX_FRAME_BYTES: usize = 1024 * 1024; // 1 MiB cap per #11/#13
const CONTROL_FD: c_int = 3;

// --- Roc 0.1.0-RC2 Str ABI (x86_64 little-endian) ---

const RocStr = extern struct {
    bytes: ?[*]u8,
    capacity_or_alloc_ptr: usize,
    length: usize,

    const small_str_size: usize = @sizeOf(RocStr); // 24 bytes
    const small_str_flag: u8 = 0b1000_0000;
    const small_str_len_mask: u8 = 0b0111_1111;

    fn empty() RocStr {
        var r = RocStr{ .bytes = null, .capacity_or_alloc_ptr = 0, .length = 0 };
        const raw: [*]u8 = @ptrCast(&r);
        raw[small_str_size - 1] = small_str_flag;
        return r;
    }

    fn isSmall(self: *const RocStr) bool {
        const raw: [*]const u8 = @ptrCast(self);
        return (raw[small_str_size - 1] & small_str_flag) != 0;
    }

    fn len(self: *const RocStr) usize {
        if (self.isSmall()) {
            const raw: [*]const u8 = @ptrCast(self);
            return @as(usize, raw[small_str_size - 1] & small_str_len_mask);
        }
        return self.length;
    }

    fn asSlice(self: *const RocStr) []const u8 {
        if (self.isSmall()) {
            const raw: [*]const u8 = @ptrCast(self);
            return raw[0..self.len()];
        }
        if (self.bytes) |ptr| {
            return ptr[0..self.length];
        }
        return &.{};
    }

    fn fromSlice(slice: []const u8) RocStr {
        if (slice.len < small_str_size) {
            var r = RocStr.empty();
            const raw: [*]u8 = @ptrCast(&r);
            if (slice.len > 0) @memcpy(raw[0..slice.len], slice);
            raw[small_str_size - 1] = small_str_flag | @as(u8, @intCast(slice.len));
            return r;
        }
        // Big string: [refcount: usize (= 1)] followed by data bytes
        const alloc_len = @sizeOf(usize) + slice.len;
        const base: [*]u8 = @ptrCast(@alignCast(rocAlloc(alloc_len, @alignOf(usize))));
        const rc_ptr: *usize = @ptrCast(@alignCast(base));
        rc_ptr.* = 1;
        const data_ptr = base + @sizeOf(usize);
        @memcpy(data_ptr[0..slice.len], slice);
        return RocStr{
            .bytes = data_ptr,
            .capacity_or_alloc_ptr = slice.len << 1, // shifted left by 1 (low bit 0 = not slice)
            .length = slice.len,
        };
    }

    fn decref(self: *RocStr) void {
        if (self.isSmall()) return;
        if (self.capacity_or_alloc_ptr == 0) return; // static literal in .rodata
        const ptr = self.bytes orelse return;
        // Handle seamless slice (low bit of capacity_or_alloc_ptr == 1) vs owned big str
        const data_start: [*]u8 = if ((self.capacity_or_alloc_ptr & 1) != 0)
            @ptrFromInt(self.capacity_or_alloc_ptr & ~@as(usize, 1))
        else
            ptr;
        const rc_ptr: *isize = @ptrCast(@alignCast(data_start - @sizeOf(usize)));
        if (rc_ptr.* <= 0) return; // REFCOUNT_STATIC_DATA (0) or REFCOUNT_FRAME (< 0)
        const rc = @atomicRmw(isize, rc_ptr, .Sub, 1, .acq_rel);
        if (rc == 1) {
            rocDealloc(@ptrCast(rc_ptr), @alignOf(usize));
        }
    }
};

// Matches Roc `Try(Str, Str)` — alphabetical tag order: Err = 0, Ok = 1
const TryStrTag = enum(u8) {
    err = 0,
    ok = 1,
};

const TryStr = extern struct {
    payload: extern union {
        err: RocStr,
        ok: RocStr,
    },
    tag: TryStrTag,

    fn ok(slice: []const u8) TryStr {
        return .{ .payload = .{ .ok = RocStr.fromSlice(slice) }, .tag = .ok };
    }

    fn err(slice: []const u8) TryStr {
        return .{ .payload = .{ .err = RocStr.fromSlice(slice) }, .tag = .err };
    }
};

// --- Fixed Roc symbol-ABI runtime exports ---

fn rocAlloc(length: usize, alignment: usize) callconv(.c) *anyopaque {
    const size = if (length == 0) 1 else length;
    if (alignment <= 16) {
        return c.malloc(size) orelse {
            writeAllFd(2, "factory-host: out of memory\n");
            c._exit(137);
        };
    }
    var out: ?*anyopaque = null;
    if (c.posix_memalign(&out, alignment, size) != 0 or out == null) {
        writeAllFd(2, "factory-host: aligned alloc failed\n");
        c._exit(137);
    }
    return out.?;
}

fn rocDealloc(ptr: *anyopaque, alignment: usize) callconv(.c) void {
    _ = alignment;
    c.free(ptr);
}

fn rocRealloc(ptr: *anyopaque, new_length: usize, alignment: usize) callconv(.c) *anyopaque {
    _ = alignment;
    const size = if (new_length == 0) 1 else new_length;
    return c.realloc(ptr, size) orelse {
        writeAllFd(2, "factory-host: realloc failed\n");
        c._exit(137);
    };
}

fn rocDbg(bytes: [*]const u8, len: usize) callconv(.c) void {
    writeAllFd(2, "[roc dbg] ");
    writeAllFd(2, bytes[0..len]);
    writeAllFd(2, "\n");
}

fn rocExpectFailed(bytes: [*]const u8, len: usize) callconv(.c) void {
    writeAllFd(2, "[roc expect failed] ");
    writeAllFd(2, bytes[0..len]);
    writeAllFd(2, "\n");
}

fn rocCrashed(bytes: [*]const u8, len: usize) callconv(.c) void {
    writeAllFd(2, "[roc crashed] ");
    writeAllFd(2, bytes[0..len]);
    writeAllFd(2, "\n");
    c._exit(1);
}

// --- Low-level fd helpers ---

fn writeAllFd(fd: c_int, data: []const u8) void {
    var off: usize = 0;
    while (off < data.len) {
        const n = c.write(fd, data.ptr + off, data.len - off);
        if (n <= 0) return;
        off += @intCast(n);
    }
}

fn writeAllFdErr(fd: c_int, data: []const u8) bool {
    var off: usize = 0;
    while (off < data.len) {
        const n = c.write(fd, data.ptr + off, data.len - off);
        if (n < 0) {
            if (std.c._errno().* == c.EINTR) continue;
            return false;
        }
        if (n == 0) return false;
        off += @intCast(n);
    }
    return true;
}

fn readExactFd(fd: c_int, buf: []u8) bool {
    var off: usize = 0;
    while (off < buf.len) {
        const n = c.read(fd, buf.ptr + off, buf.len - off);
        if (n < 0) {
            if (std.c._errno().* == c.EINTR) continue;
            return false;
        }
        if (n == 0) return false;
        off += @intCast(n);
    }
    return true;
}

fn readAllFd(fd: c_int, max_bytes: usize) ?[]u8 {
    var cap: usize = 4096;
    var used: usize = 0;
    var ptr: [*]u8 = @ptrCast(c.malloc(cap) orelse return null);
    while (true) {
        if (used == cap) {
            if (cap >= max_bytes) break;
            const next_cap = @min(cap * 2, max_bytes);
            ptr = @ptrCast(c.realloc(ptr, next_cap) orelse {
                c.free(ptr);
                return null;
            });
            cap = next_cap;
        }
        const n = c.read(fd, ptr + used, cap - used);
        if (n < 0) {
            if (std.c._errno().* == c.EINTR) continue;
            c.free(ptr);
            return null;
        }
        if (n == 0) break;
        used += @intCast(n);
    }
    return ptr[0..used];
}

// --- Hosted functions exposed to Roc ---

var g_rpc_seq: u64 = 0;
var g_activation_id_buf: [128]u8 = undefined;
var g_activation_id_len: usize = 0;

fn getActivationId() []const u8 {
    if (g_activation_id_len > 0) return g_activation_id_buf[0..g_activation_id_len];
    if (c.getenv("FACTORY_ACTIVATION_ID")) |val| {
        const s = std.mem.span(val);
        const n = @min(s.len, g_activation_id_buf.len);
        @memcpy(g_activation_id_buf[0..n], s[0..n]);
        g_activation_id_len = n;
        return g_activation_id_buf[0..n];
    }
    return "act-local";
}

fn factoryStdinReadAll() callconv(.c) RocStr {
    const buf = readAllFd(0, MAX_FRAME_BYTES) orelse return RocStr.empty();
    defer c.free(buf.ptr);
    return RocStr.fromSlice(buf);
}

fn factoryStdoutLine(str: RocStr) callconv(.c) void {
    var owned = str;
    defer owned.decref();
    writeAllFd(1, owned.asSlice());
    writeAllFd(1, "\n");
}

fn factoryStderrLine(str: RocStr) callconv(.c) void {
    var owned = str;
    defer owned.decref();
    writeAllFd(2, owned.asSlice());
    writeAllFd(2, "\n");
}

fn factoryEnvVar(name: RocStr) callconv(.c) TryStr {
    var owned = name;
    defer owned.decref();
    const slice = owned.asSlice();
    var zbuf: [256]u8 = undefined;
    if (slice.len >= zbuf.len) return TryStr.err("env_name_too_long");
    @memcpy(zbuf[0..slice.len], slice);
    zbuf[slice.len] = 0;
    const val = c.getenv(@ptrCast(&zbuf)) orelse return TryStr.err("env_not_set");
    return TryStr.ok(std.mem.span(val));
}

fn factoryFsRead(path: RocStr) callconv(.c) TryStr {
    var owned = path;
    defer owned.decref();
    const slice = owned.asSlice();
    var zbuf: [4096]u8 = undefined;
    if (slice.len >= zbuf.len) return TryStr.err("path_too_long");
    @memcpy(zbuf[0..slice.len], slice);
    zbuf[slice.len] = 0;
    const fd = c.open(@ptrCast(&zbuf), c.O_RDONLY | c.O_CLOEXEC);
    if (fd < 0) return TryStr.err("open_failed");
    defer _ = c.close(fd);
    const data = readAllFd(fd, MAX_FRAME_BYTES) orelse return TryStr.err("read_failed");
    defer c.free(data.ptr);
    return TryStr.ok(data);
}

fn factoryFsWrite(path: RocStr, content: RocStr) callconv(.c) TryStr {
    var owned_path = path;
    var owned_content = content;
    defer owned_path.decref();
    defer owned_content.decref();
    const pslice = owned_path.asSlice();
    var zbuf: [4096]u8 = undefined;
    if (pslice.len >= zbuf.len) return TryStr.err("path_too_long");
    @memcpy(zbuf[0..pslice.len], pslice);
    zbuf[pslice.len] = 0;
    const fd = c.open(@ptrCast(&zbuf), c.O_WRONLY | c.O_CREAT | c.O_TRUNC | c.O_CLOEXEC, @as(c_uint, 0o644));
    if (fd < 0) return TryStr.err("open_failed");
    defer _ = c.close(fd);
    if (!writeAllFdErr(fd, owned_content.asSlice())) return TryStr.err("write_failed");
    return TryStr.ok("ok");
}

/// Runs `/bin/sh -c <cmd>` inside `workdir`.
/// Inherited fd 3 already has FD_CLOEXEC set in main(), so child processes never see it.
/// Returns `Ok("<exit_code>|<stdout_len>|<stdout><stderr>")`.
fn factoryCmdRun(workdir: RocStr, cmd: RocStr) callconv(.c) TryStr {
    var owned_wd = workdir;
    var owned_cmd = cmd;
    defer owned_wd.decref();
    defer owned_cmd.decref();

    var wd_z: [4096]u8 = undefined;
    const wd_s = owned_wd.asSlice();
    if (wd_s.len >= wd_z.len) return TryStr.err("workdir_too_long");
    @memcpy(wd_z[0..wd_s.len], wd_s);
    wd_z[wd_s.len] = 0;

    var cmd_z: [16384]u8 = undefined;
    const cmd_s = owned_cmd.asSlice();
    if (cmd_s.len >= cmd_z.len) return TryStr.err("cmd_too_long");
    @memcpy(cmd_z[0..cmd_s.len], cmd_s);
    cmd_z[cmd_s.len] = 0;

    var out_pipe: [2]c_int = undefined;
    var err_pipe: [2]c_int = undefined;
    if (c.pipe(&out_pipe) != 0) return TryStr.err("pipe_failed");
    if (c.pipe(&err_pipe) != 0) {
        _ = c.close(out_pipe[0]);
        _ = c.close(out_pipe[1]);
        return TryStr.err("pipe_failed");
    }

    const pid = c.fork();
    if (pid < 0) {
        _ = c.close(out_pipe[0]);
        _ = c.close(out_pipe[1]);
        _ = c.close(err_pipe[0]);
        _ = c.close(err_pipe[1]);
        return TryStr.err("fork_failed");
    }

    if (pid == 0) {
        // Child: wire stdout/stderr pipes, chdir into workdir, exec /bin/sh -c
        // fd 3 has FD_CLOEXEC set so execve closes it automatically.
        _ = c.dup2(out_pipe[1], 1);
        _ = c.dup2(err_pipe[1], 2);
        _ = c.close(out_pipe[0]);
        _ = c.close(out_pipe[1]);
        _ = c.close(err_pipe[0]);
        _ = c.close(err_pipe[1]);
        if (c.chdir(@ptrCast(&wd_z)) != 0) c._exit(126);
        var argv = [_:null]?[*:0]u8{
            @constCast("/bin/sh"),
            @constCast("-c"),
            @ptrCast(&cmd_z),
            null,
        };
        _ = c.execv("/bin/sh", @ptrCast(&argv));
        c._exit(127);
    }

    _ = c.close(out_pipe[1]);
    _ = c.close(err_pipe[1]);

    // Drain stdout and stderr concurrently with poll() to avoid 64 KiB pipe deadlocks.
    var out_cap: usize = 4096;
    var out_len: usize = 0;
    var out_ptr: [*]u8 = @ptrCast(c.malloc(out_cap) orelse {
        _ = c.close(out_pipe[0]);
        _ = c.close(err_pipe[0]);
        var st: c_int = 0;
        while (c.waitpid(pid, &st, 0) < 0 and c.__errno_location().* == c.EINTR) {}
        return TryStr.err("oom");
    });
    defer c.free(out_ptr);

    var err_cap: usize = 4096;
    var err_len: usize = 0;
    var err_ptr: [*]u8 = @ptrCast(c.malloc(err_cap) orelse {
        _ = c.close(out_pipe[0]);
        _ = c.close(err_pipe[0]);
        var st: c_int = 0;
        while (c.waitpid(pid, &st, 0) < 0 and c.__errno_location().* == c.EINTR) {}
        return TryStr.err("oom");
    });
    defer c.free(err_ptr);

    var out_open = true;
    var err_open = true;
    var chunk: [4096]u8 = undefined;
    while (out_open or err_open) {
        var pfds: [2]c.PollFd = .{
            .{ .fd = if (out_open) out_pipe[0] else -1, .events = c.POLLIN, .revents = 0 },
            .{ .fd = if (err_open) err_pipe[0] else -1, .events = c.POLLIN, .revents = 0 },
        };
        const pr = c.poll(&pfds, 2, -1);
        if (pr < 0) {
            if (c.__errno_location().* == c.EINTR) continue;
            break;
        }
        if (out_open and (pfds[0].revents & (c.POLLIN | c.POLLHUP | c.POLLERR)) != 0) {
            const n = c.read(out_pipe[0], &chunk, chunk.len);
            if (n <= 0) {
                out_open = false;
            } else {
                const nu: usize = @intCast(n);
                const avail = if (out_len < MAX_FRAME_BYTES) @min(nu, MAX_FRAME_BYTES - out_len) else 0;
                if (avail > 0) {
                    if (out_len + avail > out_cap) {
                        var ncap = out_cap * 2;
                        while (ncap < out_len + avail) ncap *= 2;
                        if (c.realloc(out_ptr, ncap)) |p| {
                            out_ptr = @ptrCast(p);
                            out_cap = ncap;
                        } else {
                            out_open = false;
                            continue;
                        }
                    }
                    @memcpy(out_ptr[out_len .. out_len + avail], chunk[0..avail]);
                    out_len += avail;
                }
            }
        }
        if (err_open and (pfds[1].revents & (c.POLLIN | c.POLLHUP | c.POLLERR)) != 0) {
            const n = c.read(err_pipe[0], &chunk, chunk.len);
            if (n <= 0) {
                err_open = false;
            } else {
                const nu: usize = @intCast(n);
                const avail = if (err_len < MAX_FRAME_BYTES) @min(nu, MAX_FRAME_BYTES - err_len) else 0;
                if (avail > 0) {
                    if (err_len + avail > err_cap) {
                        var ncap = err_cap * 2;
                        while (ncap < err_len + avail) ncap *= 2;
                        if (c.realloc(err_ptr, ncap)) |p| {
                            err_ptr = @ptrCast(p);
                            err_cap = ncap;
                        } else {
                            err_open = false;
                            continue;
                        }
                    }
                    @memcpy(err_ptr[err_len .. err_len + avail], chunk[0..avail]);
                    err_len += avail;
                }
            }
        }
    }
    _ = c.close(out_pipe[0]);
    _ = c.close(err_pipe[0]);

    var status: c_int = 0;
    while (c.waitpid(pid, &status, 0) < 0 and c.__errno_location().* == c.EINTR) {}
    const exit_code: i32 = if ((status & 0x7f) == 0) (status >> 8) & 0xff else 128 + (status & 0x7f);

    var header_buf: [64]u8 = undefined;
    const header = std.fmt.bufPrint(&header_buf, "{d}|{d}|", .{ exit_code, out_len }) catch return TryStr.err("fmt_failed");

    const total = header.len + out_len + err_len;
    const combined: [*]u8 = @ptrCast(c.malloc(total) orelse return TryStr.err("oom"));
    defer c.free(combined);
    @memcpy(combined[0..header.len], header);
    @memcpy(combined[header.len .. header.len + out_len], out_ptr[0..out_len]);
    @memcpy(combined[header.len + out_len .. total], err_ptr[0..err_len]);

    return TryStr.ok(combined[0..total]);
}

/// Sends a 4-byte big-endian length-prefixed JSON-RPC 2.0 frame over inherited fd 3,
/// auto-generating the idempotency key `(activation_id, op, call_seq)` per #13.
fn factoryRpcCall(method: RocStr, params_json: RocStr) callconv(.c) TryStr {
    var owned_method = method;
    var owned_params = params_json;
    defer owned_method.decref();
    defer owned_params.decref();

    g_rpc_seq += 1;
    const seq = g_rpc_seq;
    const act_id = getActivationId();
    const m = owned_method.asSlice();
    const p = owned_params.asSlice();

    // Build JSON-RPC 2.0 request with auto-generated idempotency_key
    const req_cap = m.len + p.len + act_id.len + 160;
    if (req_cap > MAX_FRAME_BYTES) return TryStr.err("frame_too_large");
    const req_buf: [*]u8 = @ptrCast(c.malloc(req_cap) orelse return TryStr.err("oom"));
    defer c.free(req_buf);

    const req = std.fmt.bufPrint(
        req_buf[0..req_cap],
        "{{\"jsonrpc\":\"2.0\",\"id\":{d},\"method\":\"{s}\",\"idempotency_key\":\"{s}:{s}:{d}\",\"params\":{s}}}",
        .{ seq, m, act_id, m, seq, p },
    ) catch return TryStr.err("frame_fmt_failed");

    if (req.len > MAX_FRAME_BYTES) return TryStr.err("frame_too_large");

    var len_be: [4]u8 = undefined;
    std.mem.writeInt(u32, &len_be, @intCast(req.len), .big);

    if (!writeAllFdErr(CONTROL_FD, &len_be)) return TryStr.err("interrupted");
    if (!writeAllFdErr(CONTROL_FD, req)) return TryStr.err("interrupted");

    var resp_len_be: [4]u8 = undefined;
    if (!readExactFd(CONTROL_FD, &resp_len_be)) return TryStr.err("interrupted");
    const resp_len: usize = @intCast(std.mem.readInt(u32, &resp_len_be, .big));
    if (resp_len == 0 or resp_len > MAX_FRAME_BYTES) return TryStr.err("invalid_frame_len");

    const resp_buf: [*]u8 = @ptrCast(c.malloc(resp_len) orelse return TryStr.err("oom"));
    defer c.free(resp_buf);
    if (!readExactFd(CONTROL_FD, resp_buf[0..resp_len])) return TryStr.err("interrupted");

    return TryStr.ok(resp_buf[0..resp_len]);
}

// --- Entrypoint & symbol exports ---

extern fn roc_main() callconv(.c) i32;

fn main(_: c_int, _: [*][*:0]u8) callconv(.c) c_int {
    // Enforce FD_CLOEXEC on inherited fd 3 immediately so child processes never inherit it (#11, #13).
    const flags = c.fcntl(CONTROL_FD, c.F_GETFD);
    if (flags >= 0) {
        _ = c.fcntl(CONTROL_FD, c.F_SETFD, flags | c.FD_CLOEXEC);
    }
    return roc_main();
}

comptime {
    @export(&main, .{ .name = "main" });

    // Fixed Roc 0.1.0-RC2 runtime symbols
    @export(&rocAlloc, .{ .name = "roc_alloc", .visibility = .hidden });
    @export(&rocDealloc, .{ .name = "roc_dealloc", .visibility = .hidden });
    @export(&rocRealloc, .{ .name = "roc_realloc", .visibility = .hidden });
    @export(&rocDbg, .{ .name = "roc_dbg", .visibility = .hidden });
    @export(&rocExpectFailed, .{ .name = "roc_expect_failed", .visibility = .hidden });
    @export(&rocCrashed, .{ .name = "roc_crashed", .visibility = .hidden });

    // Custom Factory platform hosted symbols
    @export(&factoryStdinReadAll, .{ .name = "factory_stdin_read_all", .visibility = .hidden });
    @export(&factoryStdoutLine, .{ .name = "factory_stdout_line", .visibility = .hidden });
    @export(&factoryStderrLine, .{ .name = "factory_stderr_line", .visibility = .hidden });
    @export(&factoryEnvVar, .{ .name = "factory_env_var", .visibility = .hidden });
    @export(&factoryFsRead, .{ .name = "factory_fs_read", .visibility = .hidden });
    @export(&factoryFsWrite, .{ .name = "factory_fs_write", .visibility = .hidden });
    @export(&factoryCmdRun, .{ .name = "factory_cmd_run", .visibility = .hidden });
    @export(&factoryRpcCall, .{ .name = "factory_rpc_call", .visibility = .hidden });
}
