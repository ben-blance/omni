//! Our own, pinned zlib for omni/unpack.py: deflate with every setting exposed, so that the bytes rebuilt on restore are
//! the same on every machine. This file is only the thin layer that omni calls (through ctypes); the deflate code
//! itself is the unchanged zlib 1.3.1 C source, compiled into the same library by build_zlib.py.

/// zlib's header as Zig declarations (made from zlib.h of the same zlib sources by `zig translate-c` in build_zlib.py)
const c = @import("c");

export fn omz_version() [*:0]const u8 {
    return c.zlibVersion();
}

export fn omz_new(level: c_int, window_bits: c_int, memory_level: c_int, strategy: c_int) ?*c.z_stream {
    const raw = c.calloc(1, @sizeOf(c.z_stream)) orelse return null;
    const stream: *c.z_stream = @ptrCast(@alignCast(raw));
    if (c.deflateInit2_(stream, level, c.Z_DEFLATED, window_bits, memory_level, strategy, c.ZLIB_VERSION, @sizeOf(c.z_stream)) != c.Z_OK) {
        c.free(raw);
        return null;
    }
    return stream;
}

/// Feeds `n` bytes; `finish != 0` ends the stream. Returns the number of bytes written to `out`, or -1.
export fn omz_feed(handle: ?*c.z_stream, input: ?[*]const u8, n: usize, out: [*]u8, room: usize, finish: c_int) i64 {
    const stream = handle orelse return -1;
    if (n > 0x40000000 or room > 0xffffffff) return -1;
    stream.next_in = @constCast(input);
    stream.avail_in = @intCast(n);
    stream.next_out = out;
    stream.avail_out = @intCast(room);
    const r = c.deflate(stream, if (finish != 0) c.Z_FINISH else c.Z_NO_FLUSH);
    const ended = if (finish != 0) r == c.Z_STREAM_END else (r == c.Z_OK or r == c.Z_BUF_ERROR);
    if (stream.avail_in != 0 or !ended) return -1;
    return @intCast(room - stream.avail_out);
}

export fn omz_free(handle: ?*c.z_stream) void {
    if (handle) |stream| {
        _ = c.deflateEnd(stream);
        c.free(stream);
    }
}
