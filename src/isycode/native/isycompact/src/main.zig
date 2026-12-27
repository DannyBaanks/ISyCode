//! CLI of isycompact. Reads a message array (JSON) on stdin, or with
//! `sesion` the Markdown file that the TUI keeps for a conversation.
//!
//!   isycompact texto                          full numbered text
//!   isycompact resumen   [opciones]           Markdown checkpoint
//!   isycompact sesion    [opciones]           Markdown checkpoint of a session file
//!   isycompact historial [opciones]           message array to send
//!   isycompact version
//!
//! Options: --max-chars N --texto RUTA --limite-chars N --reciente-chars N
//!          --herramienta-chars N
const std = @import("std");
const compact = @import("compact.zig");

pub const version = "isycompact 1.0.0 (isycompact/1)\n";

fn usage(w: *std.Io.Writer) !void {
    try w.writeAll("uso: isycompact texto|resumen|sesion|historial|version [--max-chars N] [--texto RUTA] [--limite-chars N] [--reciente-chars N] [--herramienta-chars N] < mensajes.json\n");
}

pub fn main(init: std.process.Init) !u8 {
    const io = init.io;
    const a = init.arena.allocator();
    const args = try init.minimal.args.toSlice(a);
    var out_buf: [16 * 1024]u8 = undefined;
    var out_w = std.Io.File.stdout().writerStreaming(io, &out_buf);
    const out = &out_w.interface;
    defer out.flush() catch {};
    var err_buf: [1024]u8 = undefined;
    var err_w = std.Io.File.stderr().writerStreaming(io, &err_buf);
    const err = &err_w.interface;
    defer err.flush() catch {};

    if (args.len < 2) {
        try usage(err);
        return 2;
    }
    const mode = args[1];
    if (std.mem.eql(u8, mode, "version")) {
        try out.writeAll(version);
        return 0;
    }
    var opt = compact.Options{};
    var i: usize = 2;
    while (i + 1 < args.len) : (i += 2) {
        const k = args[i];
        const v = args[i + 1];
        if (std.mem.eql(u8, k, "--texto")) {
            opt.texto = v;
            continue;
        }
        const n = std.fmt.parseInt(usize, v, 10) catch {
            try usage(err);
            return 2;
        };
        if (std.mem.eql(u8, k, "--max-chars")) {
            opt.max_chars = n;
        } else if (std.mem.eql(u8, k, "--limite-chars")) {
            opt.limite_chars = n;
        } else if (std.mem.eql(u8, k, "--reciente-chars")) {
            opt.reciente_chars = n;
        } else if (std.mem.eql(u8, k, "--herramienta-chars")) {
            opt.herramienta_chars = n;
        } else {
            try usage(err);
            return 2;
        }
    }

    var in: std.ArrayList(u8) = .empty;
    var chunk: [64 * 1024]u8 = undefined;
    const f = std.Io.File.stdin();
    while (true) {
        const n = f.readStreaming(io, &.{chunk[0..]}) catch |e| switch (e) {
            error.EndOfStream => break,
            else => return e,
        };
        if (n == 0) break;
        try in.appendSlice(a, chunk[0..n]);
    }
    if (std.mem.eql(u8, mode, "sesion")) {
        const evs = try compact.readSession(a, in.items);
        try out.writeAll(try compact.summarize(a, evs, @intCast(std.mem.count(u8, in.items, "\n")), opt));
        return 0;
    }
    const msgs = compact.parseMessages(a, in.items) catch {
        try err.writeAll("isycompact: la entrada no es un arreglo JSON de mensajes\n");
        return 1;
    };
    if (std.mem.eql(u8, mode, "historial")) {
        const h = try compact.history(a, msgs, opt);
        try out.writeAll(h.json);
        try out.writeAll("\n");
        try err.print("corte={d} antes={d} despues={d}\n", .{ h.cut, h.before, h.after });
        return 0;
    }
    const evs = try compact.readEvents(a, msgs);
    const text = try compact.renderText(a, evs);
    if (std.mem.eql(u8, mode, "texto")) {
        try out.writeAll(text);
    } else if (std.mem.eql(u8, mode, "resumen")) {
        try out.writeAll(try compact.summarize(a, evs, @intCast(std.mem.count(u8, text, "\n")), opt));
    } else {
        try usage(err);
        return 2;
    }
    return 0;
}
