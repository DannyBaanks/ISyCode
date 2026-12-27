// isyctx: conteo y compactacion de contexto para ISyCode IDE.
// Paridad exacta con ide/core/mincmd.py y token_usage.py:
//   tokens       -> (caracteres + 3) / 4
//   tokens_floor -> max(1, caracteres / 4)
//   compact N    -> cabeza+cola con marca y sha256, como compact_text
// Caracteres = puntos de codigo Unicode (len() de Python), no bytes.
const std = @import("std");

fn countCodepoints(text: []const u8) usize {
    var count: usize = 0;
    var i: usize = 0;
    while (i < text.len) {
        const len = std.unicode.utf8ByteSequenceLength(text[i]) catch 1;
        if (i + len > text.len) { count += 1; break; }
        _ = std.unicode.utf8Decode(text[i .. i + len]) catch {
            count += 1; i += 1; continue;
        };
        count += 1;
        i += len;
    }
    return count;
}

fn byteIndexOfCodepoint(text: []const u8, target: usize) usize {
    var count: usize = 0;
    var i: usize = 0;
    while (i < text.len and count < target) {
        const len = std.unicode.utf8ByteSequenceLength(text[i]) catch 1;
        if (i + len > text.len) break;
        _ = std.unicode.utf8Decode(text[i .. i + len]) catch {
            count += 1; i += 1; continue;
        };
        count += 1;
        i += len;
    }
    return i;
}

pub fn main(init: std.process.Init) !void {
    const io = init.io;
    const alloc = init.arena.allocator();
    const args = try init.minimal.args.toSlice(alloc);
    if (args.len < 2) return error.Usage;
    var buf: std.ArrayList(u8) = .empty;
    var chunk: [64 * 1024]u8 = undefined;
    const f = std.Io.File.stdin();
    while (true) {
        const n = f.readStreaming(io, &.{chunk[0..]}) catch break;
        if (n == 0) break;
        try buf.appendSlice(alloc, chunk[0..n]);
    }
    const text = buf.items;
    var out_buf: [8192]u8 = undefined;
    var out_w = std.Io.File.stdout().writerStreaming(io, &out_buf);
    const stdout = &out_w.interface;
    defer stdout.flush() catch {};
    const chars = countCodepoints(text);
    if (std.mem.eql(u8, args[1], "tokens")) {
        try stdout.print("{d}\n", .{(chars + 3) / 4});
    } else if (std.mem.eql(u8, args[1], "tokens_floor")) {
        try stdout.print("{d}\n", .{@max(1, chars / 4)});
    } else if (std.mem.eql(u8, args[1], "compact")) {
        if (args.len < 3) return error.Usage;
        const limit = try std.fmt.parseInt(usize, args[2], 10);
        if (chars <= limit) { try stdout.writeAll(text); return; }
        const head = limit * 2 / 3;
        const tail = limit - head;
        const omitted = chars - head - tail;
        var digest: [32]u8 = undefined;
        std.crypto.hash.sha2.Sha256.hash(text, &digest, .{});
        const hex = std.fmt.bytesToHex(digest, .lower);
        try stdout.writeAll(text[0..byteIndexOfCodepoint(text, head)]);
        try stdout.print("\n\u{2026}[compactado: {d} caracteres omitidos de {d}, sha256:{s}; repite acotando path/pattern/rango para ver el resto]\u{2026}\n", .{ omitted, chars, hex[0..16] });
        try stdout.writeAll(text[byteIndexOfCodepoint(text, chars - tail)..]);
    } else if (std.mem.eql(u8, args[1], "version")) {
        try stdout.writeAll("isyctx 1.0.0\n");
    } else return error.Usage;
}
