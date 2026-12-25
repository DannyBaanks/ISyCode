//! isycompact: deterministic conversation compaction. No model, no clock, no
//! randomness, no floats: the same messages and options give the same bytes.
//!
//! Three outputs from one pass over an OpenAI/Anthropic-style message array:
//!
//!   texto      the whole conversation as numbered plain text, never clipped.
//!              Nothing is lost by compacting: the summary cites lines (L123)
//!              of this file and ZiGrep finds the rest.
//!   resumen    a Markdown checkpoint with ISyCode's seven compaction headings.
//!   historial  the message array to send: system, checkpoint, recent messages.
//!
//! How a line earns its place in `resumen` (REGLAS.md has the evidence): the
//! person's requests, the open errors and the files are listed by rule. The
//! rest of the budget is a greedy weighted cover: a candidate line is worth the
//! identifiers it carries that nothing above already said, plus a cue bonus
//! (outcomes up, narration down). Cues are matched by ZiGrep's regex engine.
const std = @import("std");
const zigrep = @import("zigrep");
const pesos = @import("pesos.zig");

const Allocator = std.mem.Allocator;
const Value = std.json.Value;
const List = std.ArrayList;

pub const Error = error{ BadJson, OutOfMemory, BadRegex };

pub const Options = struct {
    /// Budget of the checkpoint, in characters (code points).
    max_chars: usize = 12_000,
    /// Path of the full text, cited in the checkpoint. Empty: not cited.
    texto: []const u8 = "",
    /// `historial`: compact once the messages weigh more than this.
    limite_chars: usize = 96_000,
    /// `historial`: characters of recent messages kept after a cut.
    reciente_chars: usize = 32_000,
    /// `historial`: longest tool result kept in the recent part.
    herramienta_chars: usize = 6_000,
};

pub const Kind = enum { usuario, aviso, agente, llamada, resultado, previo };

pub const Event = struct {
    msg: u32,
    kind: Kind,
    text: []const u8,
    name: []const u8 = "",
    call_id: []const u8 = "",
    /// Index of the call that a result answers.
    call: ?u32 = null,
    failed: bool = false,
    /// 1-based line of the event's heading in the full text.
    line: u32 = 0,
    /// What a call acts on: a path or a command.
    target: []const u8 = "",
    is_edit: bool = false,
    is_read: bool = false,
    is_command: bool = false,
    note: []const u8 = "",
    /// A call that rewrites the task list carries the list itself.
    tasks: []const Value = &.{},
};

// ── small text helpers ────────────────────────────────────────────────────

fn isSpace(c: u8) bool {
    return c == ' ' or c == '\t' or c == '\n' or c == '\r';
}

fn trim(s: []const u8) []const u8 {
    return std.mem.trim(u8, s, " \t\r\n");
}

fn trimRight(s: []const u8) []const u8 {
    return std.mem.trimEnd(u8, s, " \t\r\n");
}

/// Code points in `s`.
pub fn chars(s: []const u8) usize {
    var n: usize = 0;
    for (s) |c| n += @intFromBool((c & 0xC0) != 0x80);
    return n;
}

/// Longest prefix of at most `limit` code points, cut at a space when one is near.
fn prefix(s: []const u8, limit: usize) []const u8 {
    var n: usize = 0;
    var i: usize = 0;
    while (i < s.len) : (i += 1) {
        if ((s[i] & 0xC0) != 0x80) {
            if (n == limit) break;
            n += 1;
        }
    }
    if (i >= s.len) return s;
    var j = i;
    const floor = i - @min(i, 24);
    while (j > floor) : (j -= 1) {
        if (isSpace(s[j - 1])) return trimRight(s[0 .. j - 1]);
    }
    return s[0..i];
}

fn suffix(s: []const u8, limit: usize) []const u8 {
    var n: usize = 0;
    var i: usize = s.len;
    while (i > 0 and n < limit) {
        i -= 1;
        if ((s[i] & 0xC0) != 0x80) n += 1;
    }
    return s[i..];
}

/// One line: runs of white space become one space.
fn oneLine(a: Allocator, s: []const u8) Allocator.Error![]const u8 {
    var out: List(u8) = .empty;
    var gap = false;
    for (s) |c| {
        if (isSpace(c)) {
            gap = out.items.len > 0;
            continue;
        }
        if (c < 0x20 or c == 0x7f) continue;
        if (gap) try out.append(a, ' ');
        gap = false;
        try out.append(a, c);
    }
    return out.items;
}

/// Head and tail of a one-line text, with the cut marked.
fn clip(a: Allocator, s: []const u8, limit: usize) Allocator.Error![]const u8 {
    if (chars(s) <= limit) return s;
    if (limit < 80) return std.mem.concat(a, u8, &.{ prefix(s, limit -| 1), "…" });
    const tail = limit / 4;
    return std.mem.concat(a, u8, &.{ prefix(s, limit - tail - 3), " … ", trim(suffix(s, tail)) });
}

fn startsWithAny(s: []const u8, list: []const []const u8) bool {
    for (list) |p| if (std.mem.startsWith(u8, s, p)) return true;
    return false;
}

/// Terminal colour codes carry nothing for a model.
fn stripAnsi(a: Allocator, s: []const u8) Allocator.Error![]const u8 {
    if (std.mem.indexOfScalar(u8, s, 0x1b) == null) return s;
    var out: List(u8) = .empty;
    var i: usize = 0;
    while (i < s.len) {
        if (s[i] == 0x1b and i + 1 < s.len and s[i + 1] == '[') {
            i += 2;
            while (i < s.len and !(s[i] >= 0x40 and s[i] <= 0x7e)) i += 1;
            i += 1;
            continue;
        }
        try out.append(a, s[i]);
        i += 1;
    }
    return out.items;
}

// ── reading the messages ──────────────────────────────────────────────────

fn str(v: ?Value) []const u8 {
    if (v) |x| if (x == .string) return x.string;
    return "";
}

fn field(v: Value, key: []const u8) ?Value {
    return if (v == .object) v.object.get(key) else null;
}

fn flag(v: ?Value) ?bool {
    if (v) |x| if (x == .bool) return x.bool;
    return null;
}

fn jsonText(a: Allocator, v: Value) Allocator.Error![]u8 {
    return std.json.Stringify.valueAlloc(a, v, .{}) catch return error.OutOfMemory;
}

/// Text of a `content`: a string, or the text blocks of a list.
fn contentText(a: Allocator, v: ?Value) Allocator.Error![]const u8 {
    const c = v orelse return "";
    switch (c) {
        .string => |s| return s,
        .array => |arr| {
            var out: List(u8) = .empty;
            for (arr.items) |b| {
                const t = str(field(b, "type"));
                const piece = if (b == .string)
                    b.string
                else if (field(b, "text")) |x|
                    str(x)
                else if (std.mem.startsWith(u8, t, "image"))
                    "[imagen]"
                else
                    "";
                if (piece.len == 0) continue;
                if (out.items.len > 0) try out.append(a, '\n');
                try out.appendSlice(a, piece);
            }
            return out.items;
        },
        else => return "",
    }
}

/// The value of `"key": "…"` in JSON that was clipped and no longer parses.
fn looseString(a: Allocator, s: []const u8, key: []const u8) Allocator.Error![]const u8 {
    const mark = try std.fmt.allocPrint(a, "\"{s}\": \"", .{key});
    const k = std.mem.indexOf(u8, s, mark) orelse return "";
    const from = k + mark.len;
    var i = from;
    while (i < s.len and s[i] != '"') : (i += 1) {
        if (s[i] == '\\') i += 1;
    }
    const body = s[from..@min(i, s.len)];
    const quoted = try std.mem.concat(a, u8, &.{ "\"", body, "\"" });
    const v = std.json.parseFromSliceLeaky(Value, a, quoted, .{}) catch return body;
    return if (v == .string) v.string else body;
}

fn hasKeyOtherThan(s: []const u8, key: []const u8, zero: []const u8) bool {
    const k = std.mem.indexOf(u8, s, key) orelse return false;
    return !std.mem.startsWith(u8, std.mem.trimStart(u8, s[k + key.len ..], " "), zero);
}

/// ISyCode wraps tool results as {"success":…,"stdout":…,"stderr":…} or
/// {"exit_code":…,"output":…}: the wrapper is noise, its text and its verdict
/// are not.
fn unwrapResult(a: Allocator, raw: []const u8, failed: *bool) Allocator.Error![]const u8 {
    const s = trim(raw);
    if (s.len < 2 or s[0] != '{') return raw;
    const v = std.json.parseFromSliceLeaky(Value, a, s, .{}) catch {
        // The session file clips long results: read what is there.
        if (hasKeyOtherThan(s, "\"exit_code\":", "0") or std.mem.startsWith(u8, s, "{\"error\": \"")) failed.* = true;
        const out = try looseString(a, s, "output");
        return if (out.len > 0) out else raw;
    };
    if (v != .object) return raw;
    if (field(v, "exit_code")) |x| {
        if (x == .integer and x.integer != 0) failed.* = true;
    }
    if (flag(field(v, "is_error")) orelse false) failed.* = true;
    if (flag(field(v, "success"))) |ok| {
        if (!ok) failed.* = true;
    }
    if (field(v, "error")) |e| {
        const empty = e == .null or (e == .bool and !e.bool) or (e == .string and e.string.len == 0);
        if (!empty) failed.* = true;
    }
    if (field(v, "output")) |x| if (x == .string) return x.string;
    if (field(v, "stdout") == null and field(v, "stderr") == null) return raw;
    var b: List(u8) = .empty;
    for ([_][]const u8{ "stdout", "stderr", "error_code", "hint" }) |k| {
        const x = str(field(v, k));
        if (x.len == 0) continue;
        if (b.items.len > 0) try b.append(a, '\n');
        if (k[0] != 's') try b.print(a, "{s}: ", .{k});
        try b.appendSlice(a, x);
    }
    return b.items;
}

const path_keys = [_][]const u8{ "file_path", "path", "Path", "TargetFile", "AbsolutePath", "notebook_path", "filePath", "dst", "src" };
const command_keys = [_][]const u8{ "command", "CommandLine", "cmd", "argv" };
const note_keys = [_][]const u8{ "description", "toolSummary" };
const other_keys = [_][]const u8{ "pattern", "query", "url", "tool", "server", "target", "prompt", "text" };
const edit_names = [_][]const u8{ "write", "edit", "multiedit", "notebookedit", "write_file", "edit_file", "write_to_file", "replace_file_content", "apply_patch", "create_file", "str_replace", "isycode_move_file", "isycode_delete_file", "workspace_write", "workspace_edit", "editar" };
const read_names = [_][]const u8{ "read", "read_file", "view_file", "workspace_read", "leer", "view_image", "isycode_see_image" };

fn inList(name: []const u8, list: []const []const u8) bool {
    for (list) |x| if (std.ascii.eqlIgnoreCase(name, x)) return true;
    return false;
}

fn firstArg(a: Allocator, args: Value, keys: []const []const u8) Allocator.Error![]const u8 {
    for (keys) |k| {
        const v = field(args, k) orelse continue;
        switch (v) {
            .string => |s| if (trim(s).len > 0) return s,
            .array => |arr| {
                var out: List(u8) = .empty;
                for (arr.items) |x| if (x == .string) {
                    if (out.items.len > 0) try out.append(a, ' ');
                    try out.appendSlice(a, x.string);
                };
                if (out.items.len > 0) return out.items;
            },
            else => {},
        }
    }
    return "";
}

fn writeArgs(a: Allocator, out: *List(u8), v: Value, depth: usize) Allocator.Error!void {
    if (v != .object or depth > 3) {
        try out.appendSlice(a, if (v == .string) v.string else try jsonText(a, v));
        return;
    }
    var it = v.object.iterator();
    var first = true;
    while (it.next()) |e| {
        if (!first) try out.append(a, '\n');
        first = false;
        try out.print(a, "{s}: ", .{e.key_ptr.*});
        if (e.value_ptr.* == .object) try out.append(a, '\n');
        try writeArgs(a, out, e.value_ptr.*, depth + 1);
    }
}

const task_keys = [_][]const u8{ "todos", "tasks", "steps" };

/// `bash -c "…"` runs what the last argument says.
fn unwrapShell(args: Value) ?[]const u8 {
    const v = field(args, "argv") orelse return null;
    if (v != .array or v.array.items.len != 3) return null;
    const x = v.array.items;
    const c = str(x[1]);
    if (!std.mem.endsWith(u8, basename(str(x[0])), "sh") or c.len < 2 or c[0] != '-' or c[c.len - 1] != 'c') return null;
    return if (x[2] == .string) x[2].string else null;
}

fn addCall(a: Allocator, evs: *List(Event), msg: u32, name: []const u8, id: []const u8, raw: ?Value) Allocator.Error!void {
    var args: Value = raw orelse .null;
    if (args == .string) args = std.json.parseFromSliceLeaky(Value, a, args.string, .{}) catch args;
    var text: List(u8) = .empty;
    if (args != .null) try writeArgs(a, &text, args, 0);
    var ev = Event{ .msg = msg, .kind = .llamada, .text = text.items, .name = name, .call_id = id };
    // The IDE's root tools nest the real arguments: {"accion":…,"args":{…}}.
    const accion = str(field(args, "accion"));
    var inner = args;
    for ([_][]const u8{ "args", "arguments" }) |k| {
        if (field(args, k)) |x| if (x == .object) {
            inner = x;
            break;
        };
    }
    var cmd = unwrapShell(inner) orelse try firstArg(a, inner, &command_keys);
    var path = try firstArg(a, inner, &path_keys);
    if (args == .string) {
        path = try looseString(a, args.string, "path");
        if (std.mem.indexOf(u8, args.string, "\"argv\": [")) |k| cmd = std.mem.trim(u8, args.string[k + 9 ..], "[]{}\" ");
    }
    for (task_keys) |k| {
        if (field(inner, k)) |x| if (x == .array) {
            ev.tasks = x.array.items;
        };
    }
    ev.note = try oneLine(a, try firstArg(a, inner, &note_keys));
    ev.is_edit = path.len > 0 and inList(name, &edit_names);
    ev.is_read = path.len > 0 and inList(name, &read_names);
    ev.is_command = cmd.len > 0;
    ev.target = if (cmd.len > 0) cmd else if (path.len > 0) path else try firstArg(a, inner, &other_keys);
    if (accion.len > 0) ev.name = try std.mem.concat(a, u8, &.{ name, ".", accion });
    try evs.append(a, ev);
}

const checkpoint_marks = [_][]const u8{ "[resumen anterior]", "<conversation-checkpoint>", "[earlier summary]" };
const notice_marks = [_][]const u8{ "<task-notification", "<system-reminder", "<bash-", "<local-command", "<command-", "[Request interrupted", "[host]" };

fn addText(a: Allocator, evs: *List(Event), msg: u32, role: []const u8, text: []const u8) Allocator.Error!void {
    const t = trim(text);
    if (t.len == 0) return;
    var kind: Kind = .agente;
    if (std.mem.eql(u8, role, "user")) {
        kind = if (startsWithAny(t, &checkpoint_marks)) .previo else if (startsWithAny(t, &notice_marks)) .aviso else .usuario;
    }
    try evs.append(a, .{ .msg = msg, .kind = kind, .text = text });
}

fn addResult(a: Allocator, evs: *List(Event), msg: u32, id: []const u8, v: Value) Allocator.Error!void {
    var failed = flag(field(v, "is_error")) orelse false;
    const text = try unwrapResult(a, try contentText(a, field(v, "content")), &failed);
    try evs.append(a, .{ .msg = msg, .kind = .resultado, .text = try stripAnsi(a, text), .call_id = id, .failed = failed });
}

fn isRole(m: Value, names: []const []const u8) bool {
    const r = str(field(m, "role"));
    for (names) |n| if (std.mem.eql(u8, r, n)) return true;
    return false;
}

pub fn readEvents(a: Allocator, messages: []const Value) Allocator.Error![]Event {
    var evs: List(Event) = .empty;
    for (messages, 0..) |m, i| {
        const msg: u32 = @intCast(i);
        if (isRole(m, &.{ "system", "developer" })) continue;
        if (isRole(m, &.{ "tool", "function" })) {
            try addResult(a, &evs, msg, str(field(m, "tool_call_id")), m);
            continue;
        }
        const content = field(m, "content");
        try addText(a, &evs, msg, str(field(m, "role")), try contentText(a, content));
        if (content) |c| if (c == .array) {
            for (c.array.items) |b| {
                const t = str(field(b, "type"));
                if (std.mem.eql(u8, t, "tool_use")) {
                    try addCall(a, &evs, msg, str(field(b, "name")), str(field(b, "id")), field(b, "input"));
                } else if (std.mem.eql(u8, t, "tool_result")) {
                    try addResult(a, &evs, msg, str(field(b, "tool_use_id")), b);
                }
            }
        };
        if (field(m, "tool_calls")) |calls| if (calls == .array) {
            for (calls.array.items) |c| {
                const f = field(c, "function") orelse c;
                try addCall(a, &evs, msg, str(field(f, "name")), str(field(c, "id")), field(f, "arguments") orelse field(f, "input"));
            }
        };
    }
    // Pair each result with its call.
    var by_id: std.StringHashMapUnmanaged(u32) = .empty;
    for (evs.items, 0..) |*e, i| {
        if (e.call_id.len == 0) continue;
        if (e.kind == .llamada) {
            try by_id.put(a, e.call_id, @intCast(i));
        } else if (by_id.get(e.call_id)) |k| {
            e.call = k;
            e.name = evs.items[k].name;
        }
    }
    return evs.items;
}

// ── ISyCode's own session file ────────────────────────────────────────────

const HeadKind = enum { usuario, agente, llamada, aviso };

/// The headings that `session_context.py` writes. Each carries a timestamp, so
/// the same words inside a message are not taken for one.
fn sessionHead(l: []const u8) ?HeadKind {
    if (l.len < 8 or (l[0] != '#' and l[0] != '>')) return null;
    if (std.mem.eql(u8, l, "### History [user]")) return .usuario;
    if (std.mem.eql(u8, l, "### History [assistant]")) return .agente;
    if (std.mem.startsWith(u8, l, "> **[Model switched]**")) return .aviso;
    if (std.mem.startsWith(u8, l, "## Turn — 2") and std.mem.indexOf(u8, l, " [user]") != null) return .usuario;
    if (std.mem.startsWith(u8, l, "### Assistant (2") or std.mem.startsWith(u8, l, "### Interrupted (2")) return .agente;
    if (std.mem.startsWith(u8, l, "### Tool `") and std.mem.indexOf(u8, l, "` (2") != null) return .llamada;
    return null;
}

/// Events of the Markdown file that the TUI keeps per conversation. Their
/// `line` is the line of that file, which already is the full text: it lives
/// through interruptions, model switches and earlier compactions.
pub fn readSession(a: Allocator, md: []const u8) Allocator.Error![]Event {
    var evs: List(Event) = .empty;
    var line: u32 = 0;
    var at: usize = 0;
    var head: ?struct { kind: HeadKind, line: u32, text: []const u8, body: usize } = null;
    while (at <= md.len) {
        const end = std.mem.indexOfScalarPos(u8, md, at, '\n') orelse md.len;
        const l = md[at..end];
        line += 1;
        const kind = if (at < md.len) sessionHead(l) else null;
        if (kind != null or at >= md.len or end == md.len) {
            if (head) |h| try sessionBlock(a, &evs, h.kind, h.line, h.text, trim(md[h.body..if (kind != null) at else md.len]));
            head = if (kind) |k| .{ .kind = k, .line = line, .text = l, .body = @min(end + 1, md.len) } else null;
        }
        if (end == md.len) break;
        at = end + 1;
    }
    return evs.items;
}

fn sessionBlock(a: Allocator, evs: *List(Event), kind: HeadKind, line: u32, head: []const u8, body: []const u8) Allocator.Error!void {
    const n: u32 = @intCast(evs.items.len);
    switch (kind) {
        .aviso => {},
        .usuario => try addText(a, evs, n, "user", body),
        .agente => {
            const mark = "Partial answer:\n";
            const text = if (std.mem.indexOf(u8, body, mark)) |k| body[k + mark.len ..] else body;
            try addText(a, evs, n, "assistant", text);
        },
        .llamada => {
            const from = "### Tool `".len;
            const name = head[from .. std.mem.indexOfScalarPos(u8, head, from, '`') orelse head.len];
            const r_mark = "- result:\n```text\n";
            const r = std.mem.indexOf(u8, body, r_mark);
            const args = trim(body[0 .. r orelse body.len]);
            const a_mark = "- args: `";
            const raw: ?Value = if (std.mem.startsWith(u8, args, a_mark)) .{ .string = std.mem.trimEnd(u8, args[a_mark.len..], "`") } else null;
            try addCall(a, evs, n, name, "", raw);
            if (r) |k| {
                const fence = std.mem.lastIndexOf(u8, body, "\n```") orelse body.len;
                const text = body[k + r_mark.len .. @max(fence, k + r_mark.len)];
                var failed = false;
                const inner = try stripAnsi(a, try unwrapResult(a, text, &failed));
                try evs.append(a, .{ .msg = n, .kind = .resultado, .text = inner, .name = evs.items[n].name, .call = n, .failed = failed, .line = line });
            }
        },
    }
    if (evs.items.len > n) evs.items[n].line = line;
}

// ── the full text ─────────────────────────────────────────────────────────

const text_header = "# Conversación completa (isycompact/1)\n\n";

/// Numbered plain text of every event, unclipped. Text of a longer
/// conversation starts with the text of its prefix, so the file only grows.
pub fn renderText(a: Allocator, evs: []Event) Allocator.Error![]u8 {
    var out: List(u8) = .empty;
    try out.appendSlice(a, text_header);
    var line: u32 = 3;
    for (evs) |*e| {
        e.line = line;
        const start = out.items.len;
        const label = switch (e.kind) {
            .usuario => "usuario",
            .aviso => "aviso",
            .agente => "agente",
            .llamada => "llamada",
            .resultado => "resultado",
            .previo => "resumen anterior",
        };
        try out.print(a, "## {d} {s}", .{ e.msg + 1, label });
        if (e.name.len > 0) try out.print(a, " {s}", .{e.name});
        if (e.failed) try out.appendSlice(a, " [error]");
        try out.append(a, '\n');
        try out.appendSlice(a, trimRight(e.text));
        try out.appendSlice(a, "\n\n");
        line += @intCast(std.mem.count(u8, out.items[start..], "\n"));
    }
    return out.items;
}

// ── identifiers ───────────────────────────────────────────────────────────

pub const IdKind = enum(u8) { ruta, url, hash, simbolo, numero };

pub const Ident = struct {
    kind: IdKind,
    /// The spelling to show: the longest path seen, or the token.
    show: []const u8,
    count: u32 = 0,
    last: u32 = 0,
    in_user: bool = false,
    in_args: bool = false,
    in_agent: bool = false,
    in_error: bool = false,
    edits: u32 = 0,
    reads: u32 = 0,
    weight: u32 = 0,
    covered: bool = false,
};

const exts = [_][]const u8{ "py", "zig", "js", "mjs", "ts", "tsx", "jsx", "swift", "md", "json", "jsonl", "toml", "yml", "yaml", "sh", "html", "css", "sql", "txt", "c", "h", "cc", "cpp", "hpp", "rs", "go", "kt", "java", "lock", "svg", "png", "jpg", "gguf", "gus", "zon", "log", "cfg", "ini", "conf", "service", "plist", "db", "sqlite3", "wasm", "so", "ipa", "gz", "zip", "mb", "ps1", "rb", "lua", "vue", "xml", "csv", "glb", "blend", "patch" };

fn tokenByte(c: u8) bool {
    return std.ascii.isAlphanumeric(c) or switch (c) {
        '_', '.', '/', '-', '~', '@', '+', '#', ':', '$' => true,
        else => c >= 0x80,
    };
}

fn hasExt(name: []const u8) bool {
    const dot = std.mem.lastIndexOfScalar(u8, name, '.') orelse return false;
    if (dot == 0) return false;
    for (exts) |x| if (std.ascii.eqlIgnoreCase(x, name[dot + 1 ..])) return true;
    return false;
}

fn basename(p: []const u8) []const u8 {
    const t = std.mem.trimEnd(u8, p, "/");
    const k = std.mem.lastIndexOfScalar(u8, t, '/') orelse return t;
    return t[k + 1 ..];
}

const Token = struct { kind: IdKind, key: []const u8, show: []const u8 };

fn classify(raw: []const u8) ?Token {
    var t = std.mem.trimEnd(u8, raw, ".,:;-+@");
    t = std.mem.trimStart(u8, t, ",:;-+@");
    if (std.mem.indexOf(u8, t, "://")) |k| {
        if (k < 2 or t.len < k + 6) return null;
        return .{ .kind = .url, .key = t, .show = t };
    }
    // `file.py:123` names the file.
    if (std.mem.indexOfScalar(u8, t, ':')) |k| t = t[0..k];
    if (t.len < 3) return null;
    if (std.mem.indexOfScalar(u8, t, '/') != null or hasExt(t)) {
        const b = basename(t);
        if (b.len < 3 or std.mem.eql(u8, t, "/dev/null")) return null;
        const alpha = for (b) |c| {
            if (std.ascii.isAlphabetic(c)) break true;
        } else false;
        if (!alpha) return null;
        // `/status` is a closing tag or a slash command, not a file.
        if (!hasExt(b) and std.mem.count(u8, t, "/") < 2) return null;
        return .{ .kind = .ruta, .key = b, .show = std.mem.trimEnd(u8, t, "/") };
    }
    if (t[0] == '#') {
        if (t.len > 7) return null;
        for (t[1..]) |c| if (!std.ascii.isDigit(c)) return null;
        return .{ .kind = .numero, .key = t, .show = t };
    }
    var digits: usize = 0;
    var hex: usize = 0;
    var other = false;
    var under = false;
    var camel = false;
    var upper = false;
    for (t, 0..) |c, i| {
        if (c >= 0x80 or c == '@' or c == '+' or c == '#' or c == '~' or c == '$') return null;
        if (std.ascii.isDigit(c)) digits += 1 else if (c >= 'a' and c <= 'f') hex += 1 else other = true;
        if (c == '_') under = true;
        if (std.ascii.isUpper(c)) {
            upper = true;
            if (i > 0 and std.ascii.isLower(t[i - 1])) camel = true;
        }
    }
    if (!other and digits > 0 and hex > 0 and t.len >= 7 and t.len <= 40)
        return .{ .kind = .hash, .key = t[0..7], .show = t[0..@min(t.len, 12)] };
    if (digits == t.len)
        return if (t.len >= 4 and t.len <= 6) .{ .kind = .numero, .key = t, .show = t } else null;
    const option = std.mem.startsWith(u8, raw, "--") and std.ascii.isAlphabetic(t[0]);
    if (t.len <= 60 and (option or under or camel or (upper and digits > 0)))
        return .{ .kind = .simbolo, .key = t, .show = t };
    return null;
}

const Tokens = struct {
    s: []const u8,
    i: usize = 0,

    fn next(self: *Tokens) ?Token {
        while (self.i < self.s.len) {
            while (self.i < self.s.len and !tokenByte(self.s[self.i])) self.i += 1;
            const from = self.i;
            while (self.i < self.s.len and tokenByte(self.s[self.i])) self.i += 1;
            if (self.i - from < 3 or self.i - from > 300) continue;
            if (classify(self.s[from..self.i])) |t| return t;
        }
        return null;
    }
};

const Ids = std.StringArrayHashMapUnmanaged(Ident);

/// Files that a shell command writes: `> f`, `tee f`, `sed -i … f`.
fn shellWrites(a: Allocator, cmd: []const u8, out: *List([]const u8)) Allocator.Error!void {
    var i: usize = 0;
    while (i < cmd.len) : (i += 1) {
        if (cmd[i] != '>') continue;
        const before = if (i > 0) cmd[i - 1] else ' ';
        while (i < cmd.len and cmd[i] == '>') i += 1;
        if (std.ascii.isDigit(before) or before == '&' or before == '-' or before == '=') continue;
        while (i < cmd.len and (cmd[i] == ' ' or cmd[i] == '"' or cmd[i] == '\'')) i += 1;
        const from = i;
        while (i < cmd.len and (tokenByte(cmd[i]) or cmd[i] == '{' or cmd[i] == '}')) i += 1;
        if (hasExt(cmd[from..i])) try out.append(a, cmd[from..i]);
    }
    for ([_][]const u8{ "sed -i", "tee " }) |v| {
        var p: usize = 0;
        while (std.mem.indexOfPos(u8, cmd, p, v)) |k| {
            p = k + v.len;
            const end = std.mem.indexOfAnyPos(u8, cmd, p, "\n|;&") orelse cmd.len;
            var it = std.mem.tokenizeAny(u8, cmd[p..end], " \"'");
            var last: []const u8 = "";
            while (it.next()) |w| {
                if (hasExt(w)) last = w;
            }
            if (last.len > 0) try out.append(a, last);
        }
    }
}

fn touch(a: Allocator, ids: *Ids, t: Token, ev: u32) Allocator.Error!*Ident {
    const g = try ids.getOrPut(a, t.key);
    if (!g.found_existing) g.value_ptr.* = .{ .kind = t.kind, .show = t.show };
    const x = g.value_ptr;
    if (t.kind == .ruta and x.kind == .ruta and t.show.len > x.show.len and t.show.len < 160) x.show = t.show;
    x.count += 1;
    x.last = ev;
    return x;
}

fn scanIds(a: Allocator, evs: []const Event) Allocator.Error!Ids {
    var ids: Ids = .empty;
    for (evs, 0..) |e, n| {
        const ev: u32 = @intCast(n);
        if (e.kind == .aviso) continue;
        var it = Tokens{ .s = e.text };
        while (it.next()) |t| {
            const x = try touch(a, &ids, t, ev);
            switch (e.kind) {
                .usuario => x.in_user = true,
                .agente, .previo => x.in_agent = true,
                .llamada => x.in_args = true,
                .resultado => x.in_error = x.in_error or e.failed,
                .aviso => {},
            }
        }
        if (e.kind != .llamada) continue;
        if (e.is_edit or e.is_read) {
            const b = basename(trim(e.target));
            if (b.len > 0) {
                const x = try touch(a, &ids, .{ .kind = .ruta, .key = b, .show = trim(e.target) }, ev);
                x.in_args = true;
                if (e.is_edit) x.edits += 1 else x.reads += 1;
            }
        }
        if (e.is_command) {
            var w: List([]const u8) = .empty;
            try shellWrites(a, e.target, &w);
            for (w.items) |p| {
                const x = try touch(a, &ids, .{ .kind = .ruta, .key = basename(p), .show = p }, ev);
                x.in_args = true;
                x.edits += 1;
            }
        }
    }
    const total: u32 = @intCast(@max(1, evs.len));
    for (ids.values()) |*x| x.weight = pesos.ident(x.*, total);
    return ids;
}

// ── cues, matched by ZiGrep ───────────────────────────────────────────────

const Cues = struct {
    resultado: zigrep.Searcher,
    pendiente: zigrep.Searcher,
    decision: zigrep.Searcher,
    narra: zigrep.Searcher,
    fallo: zigrep.Searcher,
    salida: zigrep.Searcher,
    prueba: zigrep.Searcher,

    fn init(a: Allocator) Error!Cues {
        return .{
            .resultado = try zigrep.build(a, &pesos.cue_resultado, .{ .icase = true }),
            .pendiente = try zigrep.build(a, &pesos.cue_pendiente, .{ .icase = true }),
            .decision = try zigrep.build(a, &pesos.cue_decision, .{ .icase = true }),
            .narra = try zigrep.build(a, &pesos.cue_narra, .{ .icase = true }),
            .fallo = try zigrep.build(a, &pesos.cue_fallo, .{ .icase = true }),
            .salida = try zigrep.build(a, &pesos.cue_salida, .{}),
            .prueba = try zigrep.build(a, &pesos.cue_prueba, .{}),
        };
    }

    fn hit(s: *const zigrep.Searcher, line: []const u8) bool {
        return s.find(line, 0) != null;
    }

    /// Which lines match. One pass per cue: ZiGrep keeps one DFA per thread, so
    /// switching patterns on every line would rebuild it every time.
    fn pass(a: Allocator, s: *const zigrep.Searcher, lines: []const Raw) Allocator.Error![]bool {
        const out = try a.alloc(bool, lines.len);
        for (lines, out) |l, *o| o.* = hit(s, l.text);
        return out;
    }
};

/// A sentence of the agent or a line of a result, before its cues are known.
const Raw = struct { ev: u32, sub: u32, text: []const u8 };

// ── the checkpoint ────────────────────────────────────────────────────────

const Section = enum { previo, requisitos, decisiones, hecho, activo, bloqueado, siguiente, contexto };

const Candidate = struct {
    order: u32,
    section: Section,
    base: u32,
    text: []const u8,
    ref: u32,
    ids: []const u32,
    words: []const u64,
    len: usize,
};

/// Queue entry of the greedy cover; ties go to the newer line.
const Entry = struct {
    gain: u64,
    cost: u64,
    order: u32,
    id: u32,

    fn first(_: void, x: Entry, y: Entry) std.math.Order {
        const l = x.gain * y.cost;
        const r = y.gain * x.cost;
        if (l != r) return std.math.order(r, l);
        if (x.order != y.order) return std.math.order(y.order, x.order);
        return std.math.order(x.id, y.id);
    }
};

const Line = struct {
    order: u64,
    text: []const u8,
    /// Cited after the text, once per run of lines from the same event.
    ref: u32 = 0,
};

const Builder = struct {
    a: Allocator,
    evs: []const Event,
    ids: *Ids,
    cues: *const Cues,
    left: usize,
    seen: std.AutoHashMapUnmanaged(u64, void) = .empty,

    /// Mark what a printed line already says, so nothing below repeats it.
    fn cover(self: *Builder, text: []const u8) Allocator.Error!void {
        var it = Tokens{ .s = text };
        while (it.next()) |t| if (self.ids.getPtr(t.key)) |x| {
            x.covered = true;
        };
        var w = Words{ .s = text };
        while (w.next()) |h| try self.seen.put(self.a, h, {});
    }

    fn emit(self: *Builder, list: *List(Line), order: u64, text: []const u8) Allocator.Error!bool {
        return self.emitRef(list, order, text, 0);
    }

    fn emitRef(self: *Builder, list: *List(Line), order: u64, text: []const u8, ref: u32) Allocator.Error!bool {
        const n = chars(text) + 1 + refChars(ref);
        if (n > self.left) return false;
        self.left -= n;
        try list.append(self.a, .{ .order = order, .text = text, .ref = ref });
        try self.cover(text);
        return true;
    }
};

/// Characters of ` (L123)`.
fn refChars(ref: u32) usize {
    if (ref == 0) return 0;
    var n: usize = 4;
    var x = ref;
    while (x > 0) : (x /= 10) n += 1;
    return n;
}

const Words = struct {
    s: []const u8,
    i: usize = 0,

    /// Hash of the next word of four or more bytes, ASCII case folded.
    fn next(self: *Words) ?u64 {
        while (self.i < self.s.len) {
            while (self.i < self.s.len and !wordByte(self.s[self.i])) self.i += 1;
            const from = self.i;
            var h: u64 = 0xcbf29ce484222325;
            while (self.i < self.s.len and wordByte(self.s[self.i])) : (self.i += 1) {
                h = (h ^ std.ascii.toLower(self.s[self.i])) *% 0x100000001b3;
            }
            if (self.i - from >= 4) return h;
        }
        return null;
    }

    fn wordByte(c: u8) bool {
        return std.ascii.isAlphanumeric(c) or c >= 0x80 or c == '_';
    }
};

fn byOrder(_: void, x: Line, y: Line) bool {
    return x.order < y.order;
}

fn ackOnly(s: []const u8) bool {
    var w = Words{ .s = s };
    var n: usize = 0;
    while (w.next()) |_| n += 1;
    return n < 3;
}

/// What the person typed counts more than what they pasted: a pasted block
/// keeps only its start.
fn withoutPaste(a: Allocator, s: []const u8) Allocator.Error![]const u8 {
    const open = "<pasted_content";
    const close = "</pasted_content";
    if (std.mem.indexOf(u8, s, open) == null) return s;
    var out: List(u8) = .empty;
    var at: usize = 0;
    while (std.mem.indexOfPos(u8, s, at, open)) |k| {
        try out.appendSlice(a, s[at..k]);
        const body = (std.mem.indexOfScalarPos(u8, s, k, '>') orelse s.len -| 1) + 1;
        const end = std.mem.indexOfPos(u8, s, body, close) orelse s.len;
        try out.print(a, "[pegó: {s}]", .{try clip(a, try oneLine(a, s[@min(body, end)..end]), 160)});
        at = if (std.mem.indexOfScalarPos(u8, s, end, '>')) |x| x + 1 else s.len;
    }
    try out.appendSlice(a, s[at..]);
    return out.items;
}

/// Text of a request without the wrapper that claude-dash adds.
fn requestText(s: []const u8) []const u8 {
    const mark = "Sigue trabajando:";
    if (std.mem.startsWith(u8, s, "[claude-dash")) {
        if (std.mem.indexOf(u8, s, mark)) |k| return trim(s[k + mark.len ..]);
    }
    return trim(s);
}

const heading_chars = 420;

/// The Markdown checkpoint for `evs` (already numbered by `renderText`).
pub fn summarize(a: Allocator, evs: []const Event, total_lines: u32, opt: Options) Error![]u8 {
    var ids = try scanIds(a, evs);
    const cues = try Cues.init(a);
    var b = Builder{ .a = a, .evs = evs, .ids = &ids, .cues = &cues, .left = opt.max_chars -| heading_chars -| 2 * chars(opt.texto) };
    const budget = b.left;
    var objetivo: List(Line) = .empty;
    var archivos: List(Line) = .empty;
    var lists: std.EnumArray(Section, List(Line)) = .initFill(.empty);

    try tasks(&b, lists.getPtr(.siguiente), lists.getPtr(.hecho), budget * pesos.parte_tareas / 100);
    try requests(&b, &objetivo, lists.getPtr(.requisitos), budget * pesos.parte_pedidos / 100);
    try openErrors(&b, lists.getPtr(.bloqueado), budget * pesos.parte_errores / 100);
    try checks(&b, lists.getPtr(.activo), budget * pesos.parte_pruebas / 100);
    try files(&b, &archivos, budget * pesos.parte_archivos / 100);

    // Greedy cover: the best gain per character goes first. A line's gain only
    // goes down as others are printed, so a queue of old gains is an upper
    // bound: a line whose fresh gain still leads is the one a full scan picks.
    const cands = try candidates(&b);
    var queue: std.PriorityQueue(Entry, void, Entry.first) = .empty;
    for (cands, 0..) |c, i| {
        const g = gain(&b, c);
        if (g >= pesos.ganancia_minima) try queue.push(a, .{ .gain = g, .cost = c.len + pesos.costo_linea, .order = c.order, .id = @intCast(i) });
    }
    while (queue.pop()) |top| {
        const c = cands[top.id];
        if (c.len + 1 > b.left) continue;
        const g = gain(&b, c);
        if (g < pesos.ganancia_minima) continue;
        if (g != top.gain) {
            try queue.push(a, .{ .gain = g, .cost = top.cost, .order = top.order, .id = top.id });
            continue;
        }
        _ = try b.emitRef(lists.getPtr(c.section), c.order, c.text, c.ref);
    }

    var out: List(u8) = .empty;
    try section(a, &out, "## Objective", &objetivo);
    try section(a, &out, "## Requirements", lists.getPtr(.requisitos));
    try section(a, &out, "## Earlier Checkpoint", lists.getPtr(.previo));
    try section(a, &out, "## Decisions", lists.getPtr(.decisiones));
    try out.appendSlice(a, "## Work State\n");
    try section(a, &out, "### Completed", lists.getPtr(.hecho));
    try section(a, &out, "### Active", lists.getPtr(.activo));
    try section(a, &out, "### Blocked", lists.getPtr(.bloqueado));
    try section(a, &out, "## Next Move", lists.getPtr(.siguiente));
    try section(a, &out, "## Relevant Files", &archivos);
    if (opt.texto.len > 0) {
        try lists.getPtr(.contexto).append(a, .{ .order = std.math.maxInt(u64), .text = try std.fmt.allocPrint(a, "- Nada se borró: la conversación completa ({d} líneas) está en `{s}`. L123 es su línea 123: lee desde ahí, o busca lo que falte con `zigrep -n \"texto\" \"{s}\"`.", .{ total_lines, opt.texto, opt.texto }) });
    }
    try section(a, &out, "## Important Context", lists.getPtr(.contexto));
    return out.items;
}

/// Always in conversation order, whatever order the lines were chosen in.
fn section(a: Allocator, out: *List(u8), title: []const u8, list: *List(Line)) Allocator.Error!void {
    if (list.items.len == 0) return;
    try out.print(a, "{s}\n", .{title});
    std.mem.sort(Line, list.items, {}, byOrder);
    for (list.items, 1..) |l, i| {
        try out.appendSlice(a, l.text);
        const again = i < list.items.len and list.items[i].ref == l.ref;
        if (l.ref > 0 and !again) try out.print(a, " (L{d})", .{l.ref});
        try out.append(a, '\n');
    }
    try out.append(a, '\n');
}

/// The person's words, verbatim or clipped: newest first for the budget.
fn requests(b: *Builder, goal: *List(Line), out: *List(Line), share: usize) Allocator.Error!void {
    const a = b.a;
    var reqs: List(u32) = .empty;
    for (b.evs, 0..) |e, i| {
        if (e.kind == .usuario and requestText(e.text).len > 0) try reqs.append(a, @intCast(i));
    }
    if (reqs.items.len == 0) return;
    var left = share;
    var omitted: usize = 0;
    var seen: std.AutoHashMapUnmanaged(u64, void) = .empty;
    var k = reqs.items.len;
    while (k > 0) {
        k -= 1;
        const e = b.evs[reqs.items[k]];
        const one = try oneLine(a, try withoutPaste(a, requestText(e.text)));
        const age = reqs.items.len - 1 - k;
        const g = try seen.getOrPut(a, std.hash.Wyhash.hash(0, one));
        if (age > 0 and (g.found_existing or (age > 3 and ackOnly(one)))) continue;
        if (age == 0) {
            const room = if (k == 0) left -| 40 else left / 2;
            const t = try clip(a, one, @min(@max(room, 200), pesos.pedido_ultimo));
            const line = try std.fmt.allocPrint(a, "- Último pedido (L{d}): {s}", .{ e.line, t });
            if (try b.emit(goal, e.line, line)) left -|= chars(line) + 1;
            continue;
        }
        // What is left is shared by the requests not shown yet.
        const fair = @max(pesos.pedido_minimo, left / (k + 1) -| 10);
        const want = if (age <= 2) @max(fair, pesos.pedido_reciente) else fair;
        const line = try std.fmt.allocPrint(a, "- (L{d}) {s}", .{ e.line, try clip(a, one, @min(want, pesos.pedido_reciente)) });
        const n = chars(line) + 1;
        if (n <= left and try b.emit(out, e.line, line)) left -= n else omitted += 1;
    }
    if (omitted > 0) {
        _ = try b.emit(out, 0, try std.fmt.allocPrint(a, "- ({d} pedidos más solo están en el texto completo)", .{omitted}));
    }
}

/// The task list as the agent last left it.
fn tasks(b: *Builder, next: *List(Line), done: *List(Line), share: usize) Allocator.Error!void {
    const a = b.a;
    var last: ?usize = null;
    for (b.evs, 0..) |e, i| {
        if (e.tasks.len > 0) last = i;
    }
    const at = last orelse return;
    const e = b.evs[at];
    var left = share;
    for (e.tasks, 0..) |t, i| {
        var text: []const u8 = str(t);
        for ([_][]const u8{ "content", "title", "text", "step", "description", "name" }) |k| {
            if (text.len == 0) text = str(field(t, k));
        }
        if (trim(text).len == 0) continue;
        const state = str(field(t, "status"));
        const closed = startsWithAny(state, &.{ "complete", "done", "DONE", "COMPLETE", "cancel" });
        const line = try std.fmt.allocPrint(a, "- [{s}] {s} (L{d})", .{ if (closed) "x" else if (state.len > 0) state else " ", try clip(a, try oneLine(a, text), 160), e.line });
        const n = chars(line) + 1;
        if (n > left) break;
        if (try b.emit(if (closed) done else next, (@as(u64, at) << 8) | @min(i, 255), line)) left -= n;
    }
}

/// Failed calls with no later success of the same call.
fn openErrors(b: *Builder, out: *List(Line), share: usize) Allocator.Error!void {
    const a = b.a;
    var open: std.StringArrayHashMapUnmanaged(u32) = .empty;
    for (b.evs, 0..) |e, i| {
        if (e.kind != .resultado) continue;
        const c = if (e.call) |k| b.evs[k] else e;
        const key = try std.mem.concat(a, u8, &.{ c.name, "\x00", prefix(try commandCore(a, c.target), 60) });
        if (e.failed) try open.put(a, key, @intCast(i)) else _ = open.swapRemove(key);
    }
    const list = try a.dupe(u32, open.values());
    std.mem.sort(u32, list, {}, std.sort.desc(u32));
    var left = share;
    for (list) |i| {
        const e = b.evs[i];
        const c = if (e.call) |k| b.evs[k] else e;
        const why = try errorLine(a, b.cues, e.text);
        // An exit code with no error text is usually a search with no hits.
        if (percent(i, b.evs.len) < 85 and !Cues.hit(&b.cues.fallo, why)) continue;
        const line = try std.fmt.allocPrint(a, "- (L{d}) {s} `{s}` → {s}", .{ e.line, c.name, try clip(a, try commandCore(a, c.target), 90), try clip(a, why, 180) });
        const n = chars(line) + 1;
        if (n > left) break;
        if (try b.emit(out, e.line, line)) left -= n;
    }
}

/// How the last run of each test, build or check command ended.
fn checks(b: *Builder, out: *List(Line), share: usize) Allocator.Error!void {
    const a = b.a;
    var runs: std.StringArrayHashMapUnmanaged(u32) = .empty;
    for (b.evs, 0..) |e, i| {
        const c = if (e.kind == .resultado and e.call != null) b.evs[e.call.?] else continue;
        if (!c.is_command) continue;
        const core = try commandCore(a, c.target);
        if (chars(core) > 200 or !Cues.hit(&b.cues.prueba, core)) continue;
        const key = prefix(core, 80);
        _ = runs.orderedRemove(key);
        try runs.put(a, key, @intCast(i));
    }
    var left = share;
    var k = runs.count();
    while (k > 0) {
        k -= 1;
        const e = b.evs[runs.values()[k]];
        const line = try std.fmt.allocPrint(a, "- {s} `{s}` (L{d})", .{ if (e.failed) "falló:" else "corrió bien:", runs.keys()[k], e.line });
        const n = chars(line) + 1;
        if (n > left) break;
        if (try b.emit(out, @as(u64, runs.values()[k]) << 8, line)) left -= n;
    }
}

/// A command without its `cd …` and variable preamble.
fn commandCore(a: Allocator, cmd: []const u8) Allocator.Error![]const u8 {
    var s = trim(cmd);
    for (0..6) |_| {
        const end = std.mem.indexOfAny(u8, s, ";\n&") orelse break;
        const head = trim(s[0..end]);
        const eq = std.mem.indexOfScalar(u8, head, '=');
        const is_var = eq != null and std.mem.indexOfScalar(u8, head[0..eq.?], ' ') == null;
        if (!is_var and !startsWithAny(head, &.{ "cd ", "set ", "#", "export " })) break;
        const rest = std.mem.trimStart(u8, s[end..], ";\n& \t\r");
        if (rest.len == 0) break;
        s = rest;
    }
    return oneLine(a, s);
}

/// `0 fail` is good news inside a failed command.
fn zeroFailures(l: []const u8) bool {
    var p: usize = 0;
    while (std.mem.indexOfPos(u8, l, p, "0 ")) |k| : (p = k + 2) {
        if (k > 0 and std.ascii.isDigit(l[k - 1])) continue;
        if (startsWithAny(l[k + 2 ..], &.{ "fail", "error", "fallo" })) return true;
    }
    return false;
}

fn errorLine(a: Allocator, cues: *const Cues, text: []const u8) Allocator.Error![]const u8 {
    var it = std.mem.splitScalar(u8, text, '\n');
    var found: []const u8 = "";
    var last: []const u8 = "";
    while (it.next()) |raw| {
        const l = trim(raw);
        if (l.len < 4) continue;
        last = l;
        if (l.len < 600 and Cues.hit(&cues.fallo, l) and !zeroFailures(l)) found = l;
    }
    return oneLine(a, if (found.len > 0) found else last);
}

const FileRef = struct {
    id: u32,
    weight: u32,

    fn less(_: void, x: FileRef, y: FileRef) bool {
        return if (x.weight != y.weight) x.weight > y.weight else x.id < y.id;
    }
};

/// `/home/ana` or `/Users/ana` when the conversation names it.
fn homeOf(evs: []const Event) []const u8 {
    for (evs) |e| {
        for ([_][]const u8{ "/home/", "/Users/" }) |root| {
            const k = std.mem.indexOf(u8, e.text, root) orelse continue;
            var i = k + root.len;
            while (i < e.text.len and (std.ascii.isAlphanumeric(e.text[i]) or e.text[i] == '_' or e.text[i] == '-' or e.text[i] == '.')) i += 1;
            if (i > k + root.len and i < e.text.len and e.text[i] == '/') return e.text[k..i];
        }
    }
    return "";
}

/// Files by weight, grouped by folder so that a folder is paid for once.
fn files(b: *Builder, out: *List(Line), share: usize) Allocator.Error!void {
    const a = b.a;
    var refs: List(FileRef) = .empty;
    for (b.ids.values(), 0..) |x, i| {
        if (x.kind != .ruta or !(x.in_args or x.in_user)) continue;
        if ((!hasExt(x.show) and x.edits + x.reads == 0) or x.show[x.show.len - basename(x.show).len] == '$') continue;
        // Edited files go first; the others, by worth per character.
        const worth: u32 = if (x.edits > 0) 1_000_000 + x.weight else @intCast(x.weight * 1000 / (chars(x.show) + 30));
        try refs.append(a, .{ .id = @intCast(i), .weight = worth });
    }
    std.mem.sort(FileRef, refs.items, {}, FileRef.less);
    const home = homeOf(b.evs);
    const legend = if (home.len > 0)
        try std.fmt.allocPrint(a, "- (* = escrito o editado en esta conversación; ~ = {s})", .{home})
    else
        "- (* = escrito o editado en esta conversación)";
    var left = @min(share, b.left) -| chars(legend) -| 1;
    const had = left;
    var groups: std.StringArrayHashMapUnmanaged(List(u8)) = .empty;
    for (refs.items) |r| {
        const x = &b.ids.values()[r.id];
        const name = basename(x.show);
        var full = x.show[0 .. x.show.len - name.len];
        if (home.len > 0 and std.mem.startsWith(u8, full, home) and full.len > home.len and full[home.len] == '/')
            full = try std.mem.concat(a, u8, &.{ "~", full[home.len..] });
        if (std.mem.startsWith(u8, full, "./") and full.len > 2) full = full[2..];
        if (std.mem.eql(u8, full, "/")) full = "";
        // `../` only means something next to a `cd` that is not shown.
        const dir = if (std.mem.startsWith(u8, full, ".") and std.mem.trimStart(u8, full, "./").len == 0) "" else full;
        const mark = if (x.edits > 0) "*" else "";
        const new = !groups.contains(dir);
        const cost = chars(name) + mark.len + 1 + (if (new) chars(dir) + 6 else 0);
        if (cost > left) continue;
        left -= cost;
        const g = try groups.getOrPut(a, dir);
        if (new) g.value_ptr.* = .empty;
        try g.value_ptr.print(a, " {s}{s}", .{ name, mark });
        x.covered = true;
    }
    if (groups.count() == 0) return;
    b.left -= had - left + chars(legend) + 1;
    var it = groups.iterator();
    var n: u64 = 1;
    while (it.next()) |g| : (n += 1) {
        const dir = g.key_ptr.*;
        const line = if (dir.len == 0)
            try std.fmt.allocPrint(a, "-{s}", .{g.value_ptr.items})
        else
            try std.fmt.allocPrint(a, "- `{s}`{s}", .{ dir, g.value_ptr.items });
        try out.append(a, .{ .order = n, .text = line });
    }
    try out.append(a, .{ .order = n, .text = legend });
}

fn addCandidate(b: *Builder, list: *List(Candidate), ev: u32, sub: u32, sec: Section, base: u32, body: []const u8) Allocator.Error!void {
    const a = b.a;
    const text = try std.fmt.allocPrint(a, "- {s}", .{body});
    const ref: u32 = if (sec == .previo) 0 else b.evs[ev].line;
    var idl: List(u32) = .empty;
    var it = Tokens{ .s = body };
    while (it.next()) |t| if (b.ids.getIndex(t.key)) |k| {
        if (std.mem.indexOfScalar(u32, idl.items, @intCast(k)) == null) try idl.append(a, @intCast(k));
    };
    var wl: List(u64) = .empty;
    var w = Words{ .s = body };
    while (w.next()) |h| if (std.mem.indexOfScalar(u64, wl.items, h) == null) try wl.append(a, h);
    try list.append(a, .{ .order = (ev << 8) | @min(sub, 255), .section = sec, .base = base, .text = text, .ref = ref, .ids = idl.items, .words = wl.items, .len = chars(text) + refChars(ref) });
}

fn gain(b: *const Builder, c: Candidate) u64 {
    var fresh: u64 = 0;
    for (c.words) |h| fresh += @intFromBool(!b.seen.contains(h));
    var g: u64 = if (c.words.len == 0) 0 else @as(u64, c.base) * fresh / c.words.len;
    const vals = b.ids.values();
    for (c.ids) |k| {
        if (!vals[k].covered) g += vals[k].weight;
    }
    return g;
}

/// Sentences of the agent, commands, and result lines that state an outcome.
fn candidates(b: *Builder) Allocator.Error![]Candidate {
    const a = b.a;
    var list: List(Candidate) = .empty;
    const total = b.evs.len;
    // The agent's last message before each new request closes that exchange:
    // it is a summary that the model already wrote.
    const closing = try a.alloc(bool, total);
    @memset(closing, false);
    var last_agent: ?usize = null;
    for (b.evs, 0..) |e, i| switch (e.kind) {
        .agente => last_agent = i,
        .usuario => {
            if (last_agent) |k| closing[k] = true;
            last_agent = null;
        },
        else => {},
    };
    if (last_agent) |k| closing[k] = true;

    var said: List(Raw) = .empty;
    var printed: List(Raw) = .empty;
    for (b.evs, 0..) |e, i| {
        const ev: u32 = @intCast(i);
        switch (e.kind) {
            .agente, .previo => {
                var p = Pieces{ .a = a, .s = e.text, .max = pesos.frase_max };
                for (try p.run(), 1..) |one, sub| {
                    if (one.len >= 16) try said.append(a, .{ .ev = ev, .sub = @intCast(sub), .text = one });
                }
            },
            .llamada => {
                if (e.is_edit or e.is_read) continue;
                const core = try commandCore(a, e.target);
                if (core.len < 4) continue;
                const cmd = try clip(a, core, pesos.comando_max);
                const body = if (e.note.len > 0)
                    try std.fmt.allocPrint(a, "{s}: `{s}`", .{ try clip(a, e.note, 90), cmd })
                else
                    try std.fmt.allocPrint(a, "`{s}`", .{cmd});
                const rec = percent(i, total);
                try addCandidate(b, &list, ev, 0, if (rec >= 85) .activo else .contexto, pesos.comando * (pesos.recencia_piso + rec) / 100, body);
            },
            .resultado => {
                // What failed and stayed so is already under Blocked.
                if (e.failed) continue;
                var it = std.mem.splitScalar(u8, e.text, '\n');
                while (it.next()) |raw| {
                    const l = trim(raw);
                    if (l.len >= 8 and l.len <= 400) try printed.append(a, .{ .ev = ev, .sub = 0, .text = l });
                }
            },
            else => {},
        }
    }

    const res = try Cues.pass(a, &b.cues.resultado, said.items);
    const pend = try Cues.pass(a, &b.cues.pendiente, said.items);
    const dec = try Cues.pass(a, &b.cues.decision, said.items);
    const nar = try Cues.pass(a, &b.cues.narra, said.items);
    for (said.items, res, pend, dec, nar) |l, r, p, d, n| {
        const rec = percent(l.ev, total);
        var base: u32 = pesos.frase;
        if (r) base += pesos.frase_resultado;
        if (p) base += pesos.frase_pendiente;
        if (d) base += pesos.frase_decision;
        if (closing[l.ev]) base += pesos.frase_cierre;
        if (b.evs[l.ev].kind == .previo) base += pesos.frase_previo;
        base = base * (pesos.recencia_piso + rec) / 100;
        if (n and !r and !p and !d) base /= 4;
        const state: Section = if (rec >= 85) .activo else .hecho;
        const sec: Section = if (b.evs[l.ev].kind == .previo) .previo else if (p and rec >= 60) .siguiente else if (d and !r) .decisiones else if (r or closing[l.ev]) state else .contexto;
        try addCandidate(b, &list, l.ev, l.sub, sec, base, try clip(a, l.text, pesos.frase_max));
    }

    const out = try Cues.pass(a, &b.cues.salida, printed.items);
    var got: u32 = 0;
    var of: u32 = std.math.maxInt(u32);
    for (printed.items, out) |l, o| {
        if (!o) continue;
        got = if (l.ev == of) got + 1 else 1;
        of = l.ev;
        if (got > pesos.salida_por_resultado) continue;
        const rec = percent(l.ev, total);
        try addCandidate(b, &list, l.ev, got, if (rec >= 85) .activo else .hecho, pesos.salida * (pesos.recencia_piso + rec) / 100, try clip(a, try oneLine(a, l.text), 160));
    }
    return list.items;
}

fn percent(i: usize, total: usize) u32 {
    return @intCast(i * 100 / total);
}

fn stripBullet(s: []const u8) []const u8 {
    const t = std.mem.trimStart(u8, trim(s), "#>-* \t");
    return if (t.len > 0 and t[0] == '|') std.mem.trim(u8, t, "| \t") else t;
}

/// Bold marks cost characters and break when a piece is cut; `**/` globs and code stay.
fn withoutBold(a: Allocator, s: []const u8) Allocator.Error![]const u8 {
    if (std.mem.indexOf(u8, s, "**") == null) return s;
    var out: List(u8) = .empty;
    var code = false;
    var i: usize = 0;
    while (i < s.len) : (i += 1) {
        if (s[i] == '`') code = !code;
        if (!code and std.mem.startsWith(u8, s[i..], "**") and
            !(i > 0 and s[i - 1] == '/') and !(i + 2 < s.len and s[i + 2] == '/'))
        {
            i += 1;
            continue;
        }
        try out.append(a, s[i]);
    }
    return out.items;
}

/// Cuts an answer into pieces that read on their own: a short paragraph or list
/// stays whole, a long one goes by line or sentence, and an item under
/// `Lo que falta:` keeps that lead. Code blocks and table rules are skipped.
const Pieces = struct {
    a: Allocator,
    s: []const u8,
    max: usize,
    out: List([]const u8) = .empty,

    const lead_max = 70;

    fn run(self: *Pieces) Allocator.Error![]const []const u8 {
        var it = std.mem.splitScalar(u8, self.s, '\n');
        var block: List([]const u8) = .empty;
        var fenced = false;
        while (it.next()) |raw| {
            const l = try withoutBold(self.a, trim(raw));
            if (std.mem.startsWith(u8, l, "```")) {
                fenced = !fenced;
                continue;
            }
            if (fenced) continue;
            if (startsWithAny(l, &.{ "|--", "| --", "|:-", "| :-" })) {
                // The rule under a header: neither says anything by itself.
                if (block.items.len > 0 and block.items[block.items.len - 1][0] == '|') _ = block.pop();
                continue;
            }
            // A lead stays with its list across the blank line between them.
            const leads = block.items.len == 1 and std.mem.endsWith(u8, block.items[0], ":");
            if (l.len == 0) {
                if (!leads) try self.flush(&block);
                continue;
            }
            if (l[0] == '#') try self.flush(&block);
            try block.append(self.a, l);
        }
        try self.flush(&block);
        return self.out.items;
    }

    fn flush(self: *Pieces, block: *List([]const u8)) Allocator.Error!void {
        defer block.clearRetainingCapacity();
        const lines = block.items;
        if (lines.len == 0) return;
        var whole: List(u8) = .empty;
        for (lines, 0..) |l, i| {
            if (i > 0) try whole.appendSlice(self.a, if (std.mem.endsWith(u8, lines[i - 1], ":")) " " else if (isItem(l)) " · " else " ");
            try whole.appendSlice(self.a, if (i > 0) stripBullet(l) else l);
        }
        if (chars(whole.items) <= self.max) {
            const one = try oneLine(self.a, stripBullet(whole.items));
            // `Lo que falta:` with nothing after it is a loose heading.
            if (std.mem.endsWith(u8, one, ":") and chars(one) <= lead_max) return;
            return self.out.append(self.a, one);
        }
        var lead: []const u8 = "";
        for (lines) |l| {
            const t = try oneLine(self.a, stripBullet(l));
            if (std.mem.endsWith(u8, t, ":")) {
                lead = if (chars(t) <= lead_max) t else "";
                if (lead.len == 0) try self.out.append(self.a, t);
                continue;
            }
            if (lead.len > 0 and isItem(l)) {
                try self.out.append(self.a, try std.mem.concat(self.a, u8, &.{ lead, " ", t }));
            } else if (chars(t) <= self.max) {
                try self.out.append(self.a, t);
            } else {
                try self.sentences(t);
            }
        }
    }

    fn sentences(self: *Pieces, s: []const u8) Allocator.Error!void {
        var from: usize = 0;
        for (s, 0..) |c, i| {
            const ends = c == '.' or c == '!' or c == '?';
            if (!ends or i - from < 40 or i + 1 >= s.len or s[i + 1] != ' ') continue;
            try self.out.append(self.a, s[from .. i + 1]);
            from = i + 2;
        }
        if (from < s.len) try self.out.append(self.a, s[from..]);
    }

    fn isItem(l: []const u8) bool {
        if (startsWithAny(l, &.{ "- ", "* ", "• ", "|" })) return true;
        var i: usize = 0;
        while (i < l.len and std.ascii.isDigit(l[i])) i += 1;
        return i > 0 and i < l.len and (l[i] == '.' or l[i] == ')');
    }
};

// ── the message array to send ─────────────────────────────────────────────

fn isResult(m: Value) bool {
    if (isRole(m, &.{ "tool", "function" })) return true;
    if (field(m, "content")) |c| if (c == .array) {
        for (c.array.items) |b| if (std.mem.eql(u8, str(field(b, "type")), "tool_result")) return true;
    };
    return false;
}

pub const History = struct { json: []u8, cut: usize, before: usize, after: usize };

/// Where the verbatim part starts. Replays the growth of the conversation: when
/// the checkpoint plus the messages after the last cut pass `limite_chars`, cut
/// again and leave about `reciente_chars`. Stateless, so the same history always
/// has the same cut, and between two cuts the bytes already sent do not change
/// (the provider's prompt cache keeps working).
fn findCut(sizes: []const usize, msgs: []const Value, first: usize, opt: Options) usize {
    var cut = first;
    var sum: usize = 0;
    for (first..sizes.len) |i| {
        sum += sizes[i];
        if (sum + (if (cut > first) opt.max_chars else 0) <= opt.limite_chars) continue;
        var k = i + 1;
        var kept: usize = 0;
        while (k > cut and kept + sizes[k - 1] <= opt.reciente_chars) {
            k -= 1;
            kept += sizes[k];
        }
        // A tool result never loses its call.
        while (k <= i and isResult(msgs[k])) : (k += 1) kept -= sizes[k];
        if (k > i) {
            k = i;
            while (k > cut and isResult(msgs[k])) k -= 1;
            kept = 0;
            for (sizes[k .. i + 1]) |x| kept += x;
        }
        if (k > cut) {
            cut = k;
            sum = kept;
        }
    }
    return cut;
}

fn clipResult(a: Allocator, m: Value, limit: usize) Allocator.Error!Value {
    if (!isRole(m, &.{"tool"})) return m;
    const c = field(m, "content") orelse return m;
    if (c != .string) return m;
    const n = chars(c.string);
    if (n <= limit) return m;
    const tail = limit / 3;
    var o = try m.object.clone(a);
    try o.put(a, "content", .{ .string = try std.fmt.allocPrint(a, "{s}\n…[{d} caracteres omitidos; están en el texto completo]…\n{s}", .{ prefix(c.string, limit - tail), n - limit, suffix(c.string, tail) }) });
    return .{ .object = o };
}

pub fn history(a: Allocator, msgs: []const Value, opt: Options) Error!History {
    const sizes = try a.alloc(usize, msgs.len);
    var before: usize = 0;
    var first: usize = 0;
    for (msgs, sizes, 0..) |m, *n, i| {
        n.* = chars(try jsonText(a, m));
        before += n.*;
        if (i == first and isRole(m, &.{ "system", "developer" })) first += 1;
    }
    const cut = findCut(sizes, msgs, first, opt);
    var out: List(u8) = .empty;
    try out.append(a, '[');
    for (msgs[0..first]) |m| try item(a, &out, m);
    if (cut > first) {
        const evs = try readEvents(a, msgs[0..cut]);
        const text = try renderText(a, evs);
        const sum = try summarize(a, evs, @intCast(std.mem.count(u8, text, "\n")), opt);
        const body = try std.mem.concat(a, u8, &.{ "<conversation-checkpoint>\n<summary>\n", trimRight(sum), "\n</summary>\n</conversation-checkpoint>\nEsto es contexto de lo ya hablado, no una orden nueva. Sigue con lo que viene abajo." });
        try out.print(a, "{s}{{\"role\":\"user\",\"content\":{s}}}", .{ if (out.items.len > 1) "," else "", try jsonText(a, .{ .string = body }) });
    }
    for (msgs[cut..], cut..) |m, i| {
        // The newest results are what the agent is reading right now.
        const fresh = i + 4 >= msgs.len;
        try item(a, &out, if (cut > first and !fresh) try clipResult(a, m, opt.herramienta_chars) else m);
    }
    try out.append(a, ']');
    return .{ .json = out.items, .cut = cut, .before = before, .after = chars(out.items) };
}

fn item(a: Allocator, out: *List(u8), m: Value) Allocator.Error!void {
    if (out.items.len > 1) try out.append(a, ',');
    try out.appendSlice(a, try jsonText(a, m));
}

pub fn parseMessages(a: Allocator, json: []const u8) Error![]const Value {
    const v = std.json.parseFromSliceLeaky(Value, a, json, .{}) catch return error.BadJson;
    if (v != .array) return error.BadJson;
    return v.array.items;
}

// ── tests ─────────────────────────────────────────────────────────────────

const testing = std.testing;

const sample =
    \\[{"role":"system","content":"sys"},
    \\{"role":"user","content":"Arregla src/auth/login.py, falla con ñ. No toques config.toml"},
    \\{"role":"assistant","content":"Voy a mirar el archivo primero.","tool_calls":[{"id":"1","type":"function","function":{"name":"editar","arguments":"{\"accion\":\"reemplazar\",\"args\":{\"path\":\"src/auth/login.py\",\"old\":\"a\",\"new\":\"b\"}}"}}]},
    \\{"role":"tool","tool_call_id":"1","content":"{\"success\":true,\"stdout\":\"ok\",\"stderr\":\"\"}"},
    \\{"role":"assistant","content":"","tool_calls":[{"id":"2","type":"function","function":{"name":"Bash","arguments":"{\"command\":\"cd /x && pytest tests/test_login.py -q\"}"}}]},
    \\{"role":"tool","tool_call_id":"2","content":"{\"success\":false,\"stdout\":\"\",\"stderr\":\"UnicodeEncodeError: latin-1\"}"},
    \\{"role":"assistant","content":"Decidí normalizar a NFC porque la causa es el driver. Falta probar con el driver viejo de producción."},
    \\{"role":"user","content":"sigue y haz commit"}]
;

fn testSummary(a: Allocator, json: []const u8, opt: Options) ![]u8 {
    const evs = try readEvents(a, try parseMessages(a, json));
    const text = try renderText(a, evs);
    return summarize(a, evs, @intCast(std.mem.count(u8, text, "\n")), opt);
}

test "resumen: pedidos, archivos, errores abiertos, decisiones y pendientes" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const out = try testSummary(arena.allocator(), sample, .{ .texto = "/tmp/x.txt" });
    for ([_][]const u8{
        "Último pedido (L28): sigue y haz commit",
        "(L3) Arregla src/auth/login.py, falla con ñ. No toques config.toml",
        "`src/auth/` login.py*",
        "Bash `pytest tests/test_login.py -q` → UnicodeEncodeError: latin-1",
        "falló: `pytest tests/test_login.py -q` (L22)",
        "## Next Move\n- Decidí normalizar a NFC porque la causa es el driver. Falta probar con el driver viejo de producción. (L25)",
        "`/tmp/x.txt`",
    }) |want| {
        if (std.mem.indexOf(u8, out, want) == null) {
            std.debug.print("falta: {s}\n{s}\n", .{ want, out });
            return error.TestUnexpectedResult;
        }
    }
}

test "archivo de sesión de la TUI: eventos, líneas reales y resultados recortados" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const md =
        \\# ISyCode Session Context
        \\- session_key: k
        \\<!-- isycode-session-turns -->
        \\
        \\## Turn — 2026-12-24T10:00:00-06:00 [user] (mode: flow)
        \\
        \\Arregla el arranque de src/app/boot.py
        \\### Assistant (sin fecha no es encabezado)
        \\
        \\### Tool `workspace_run` (2026-12-24T10:00:01-06:00)
        \\- args: `{"argv": ["bash", "-c", "cd /x && python3 -m pytest tests/boot -q"]}`
        \\- result:
        \\```text
        \\{"argv": ["bash"], "exit_code": 1, "output": "AssertionError: boot tardó 9 s\\nmás te
        \\…[truncated]
        \\```
        \\
        \\### Tool `update_tasks` (2026-12-24T10:00:02-06:00)
        \\- args: `{"tasks": [{"title": "medir el arranque", "status": "completed"}, {"title": "quitar la espera fija", "status": "pending"}]}`
        \\
        \\### Assistant (2026-12-24T10:00:03-06:00) [nvidia/x]
        \\
        \\La causa es una espera fija en boot.py.
        \\
    ;
    const evs = try readSession(a, md);
    try testing.expectEqual(@as(usize, 5), evs.len);
    try testing.expectEqual(@as(u32, 5), evs[0].line);
    try testing.expectEqual(@as(u32, 10), evs[2].line);
    try testing.expect(evs[2].failed);
    const out = try summarize(a, evs, 25, .{});
    for ([_][]const u8{ "workspace_run `python3 -m pytest tests/boot -q` → AssertionError: boot tardó 9 s", "- [pending] quitar la espera fija", "- [x] medir el arranque", "La causa es una espera fija", "Arregla el arranque" }) |want| {
        if (std.mem.indexOf(u8, out, want) == null) {
            std.debug.print("falta: {s}\n{s}\n", .{ want, out });
            return error.TestUnexpectedResult;
        }
    }
    _ = try readSession(a, "");
    _ = try readSession(a, "### Tool `x` (2026)");
}

test "respuestas: listas con su encabezado, sin código ni reglas de tabla, y lo pegado resumido" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var p = Pieces{ .a = a, .max = 60, .s = "Lo que falta:\n\n- probar en Windows con la carpeta de red\n- subir la versión nueva del paquete\n\n```\nrm -rf x\n```\n| a | b |\n|---|---|\nCorto y ya." };
    const got = try p.run();
    try testing.expectEqual(@as(usize, 3), got.len);
    try testing.expectEqualStrings("Lo que falta: probar en Windows con la carpeta de red", got[0]);
    try testing.expectEqualStrings("Corto y ya.", got[2]);
    const paste = try withoutPaste(a, "mira <pasted_content id=\"x\">uno dos</pasted_content id=\"x\"> y dime");
    try testing.expectEqualStrings("mira [pegó: uno dos] y dime", paste);
}

test "misma entrada, mismos bytes; y nunca pasa del presupuesto" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var big: List(u8) = .empty;
    try big.appendSlice(a, "[{\"role\":\"user\",\"content\":\"empieza\"}");
    for (0..400) |i| try big.print(a, ",{{\"role\":\"assistant\",\"content\":\"El archivo src/m{d}.py falla en do_thing_{d}. Falta probar ñandú {d}.\"}},{{\"role\":\"user\",\"content\":\"arregla también src/n{d}.zig y dime qué pasó con el caso {d}\"}}", .{ i, i, i, i, i });
    try big.append(a, ']');
    for ([_]usize{ 1000, 3000, 12_000 }) |n| {
        const one = try testSummary(a, big.items, .{ .max_chars = n, .texto = "/tmp/x.txt" });
        const two = try testSummary(a, big.items, .{ .max_chars = n, .texto = "/tmp/x.txt" });
        try testing.expectEqualStrings(one, two);
        try testing.expect(chars(one) <= n);
        try testing.expect(std.unicode.utf8ValidateSlice(one));
    }
}

test "el texto completo solo crece y L123 es la línea 123" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    const msgs = try parseMessages(a, sample);
    const evs = try readEvents(a, msgs);
    const whole = try renderText(a, evs);
    const part = try renderText(a, try readEvents(a, msgs[0..4]));
    try testing.expect(std.mem.startsWith(u8, whole, part));
    for (evs) |e| {
        var it = std.mem.splitScalar(u8, whole, '\n');
        for (1..e.line) |_| _ = it.next();
        try testing.expect(std.mem.startsWith(u8, it.next().?, "## "));
    }
}

test "historial: corta sin separar una llamada de su resultado y no se mueve entre cortes" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    var src: List(u8) = .empty;
    try src.appendSlice(a, "[{\"role\":\"system\",\"content\":\"s\"},{\"role\":\"user\",\"content\":\"hazlo\"}");
    for (0..60) |i| try src.print(a, ",{{\"role\":\"assistant\",\"content\":\"paso {d}\",\"tool_calls\":[{{\"id\":\"c{d}\",\"type\":\"function\",\"function\":{{\"name\":\"Bash\",\"arguments\":\"{{}}\"}}}}]}},{{\"role\":\"tool\",\"tool_call_id\":\"c{d}\",\"content\":\"salida {d} del comando que se corrió en este paso\"}}", .{ i, i, i, i });
    try src.append(a, ']');
    const msgs = try parseMessages(a, src.items);
    const opt = Options{ .limite_chars = 6000, .reciente_chars = 2000, .max_chars = 1200 };
    var last: usize = 1;
    var moves: usize = 0;
    for (2..msgs.len + 1) |n| {
        const h = try history(a, msgs[0..n], opt);
        try testing.expect(h.cut >= last);
        if (h.cut != last) moves += 1;
        last = h.cut;
        const back = try parseMessages(a, h.json);
        try testing.expectEqualStrings("system", str(field(back[0], "role")));
        if (h.cut > 1) try testing.expect(!isResult(back[2]));
        try testing.expect(h.after <= 6000 + 400);
    }
    // 60 steps, a handful of cuts: the prefix is stable the rest of the time.
    try testing.expect(moves >= 2 and moves <= 6);
}

test "entradas raras: vacía, sin contenido, bloques de Anthropic, JSON roto" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    const a = arena.allocator();
    _ = try testSummary(a, "[]", .{});
    _ = try testSummary(a, "[{\"role\":\"user\"},{\"role\":\"assistant\",\"content\":null,\"tool_calls\":null},7,\"x\"]", .{ .max_chars = 10 });
    const out = try testSummary(a, "[{\"role\":\"assistant\",\"content\":[{\"type\":\"tool_use\",\"id\":\"t\",\"name\":\"Write\",\"input\":{\"file_path\":\"/a/b.zig\",\"content\":\"x\"}}]},{\"role\":\"user\",\"content\":[{\"type\":\"tool_result\",\"tool_use_id\":\"t\",\"content\":\"ok\"}]}]", .{});
    try testing.expect(std.mem.indexOf(u8, out, "`/a/` b.zig*") != null);
    try testing.expectError(error.BadJson, parseMessages(a, "{no"));
}

test "pieces drop bold marks, loose headings and table headers" {
    var arena = std.heap.ArenaAllocator.init(testing.allocator);
    defer arena.deinit();
    var p = Pieces{ .a = arena.allocator(), .max = 300, .s =
        \\**Qué se perdió:**
        \\
        \\| Caso | Estado |
        \\|------|--------|
        \\| **uno** | falla en `a**b` |
        \\
        \\Revisé src/**/*.zig y **pasan** todas.
    };
    const got = try p.run();
    try testing.expectEqual(@as(usize, 2), got.len);
    try testing.expectEqualStrings("Qué se perdió: uno | falla en `a**b`", got[0]);
    try testing.expectEqualStrings("Revisé src/**/*.zig y pasan todas.", got[1]);
}
