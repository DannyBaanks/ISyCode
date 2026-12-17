"""ZiGrep (``ziggrep`` or ``zigrep``) output → typed presentation. Display only.

Supported, from the approved argv (never guessed from the output alone):

* line-numbered matches ``path:N:text`` / context ``path-N-text`` / ``--``;
  ``N:text`` when no file name is printed; ``--heading`` blocks;
* ``--json`` events of schema ``zgrep/1`` (exact match columns);
* ``-l`` / ``-L`` file lists and ``-c`` counts; ``-q`` by exit status.

Anything else (``--json=compact``, ``--null``, output without line numbers,
an unknown schema, a single line that does not fit) returns ``None`` so the
card keeps the generic rendering of the untouched output. Exit status follows
grep: 0 found, 1 none, 2 error.
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import dataclass, field

from isycode.localization import tr
from isycode.tool_presentation.sanitize import MAX_PATH_CHARS, bounded_lines, clean, clip
from isycode.tui_theme import CYAN

MAX_GROUPS = 200
MAX_LINES_PER_GROUP = 40
MAX_LINES_TOTAL = 800

_NUM = re.compile(r"(\d+)([:-])(.*)\Z", re.S)
_LITERAL = re.compile(r"[A-Za-z0-9_ .,/=@#%&+-]+\Z")
_DIAG = ("zgrep:", "ziggrep:")

_SHORT_NOARG = frozenset("rRniwlLcFEGvHhsoxqaIUSNZ")
_SHORT_ARG = frozenset("eABCmtTgf")
_LONG_ARG = frozenset({
    "--include", "--exclude", "--exclude-dir", "--context", "--after-context",
    "--before-context", "--max-count", "--regexp", "--glob", "--iglob", "--type",
    "--type-not", "--max-columns", "--file", "--max-depth",
})


@dataclass
class _Options:
    patterns: list[str] = field(default_factory=list)
    operands: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    trusted_pattern: bool = True

    def has(self, *names: str) -> bool:
        return any(name in self.flags for name in names)


def _options(argv: tuple[str, ...]) -> _Options:
    opts, positional, ended, i = _Options(), [], False, 1
    while i < len(argv):
        token = argv[i]
        if ended or token == "-" or not token.startswith("-"):
            positional.append(token)
        elif token == "--":
            ended = True
        elif token.startswith("--"):
            name, eq, value = token.partition("=")
            opts.flags.add(token if name == "--json" else name)
            if name in _LONG_ARG:
                if not eq:
                    i += 1
                    value = argv[i] if i < len(argv) else ""
                if name == "--regexp":
                    opts.patterns.append(value)
                elif name == "--file":
                    opts.trusted_pattern = False
        else:
            body = token[1:]
            for k, char in enumerate(body):
                if char in _SHORT_ARG:
                    value = body[k + 1:]
                    if not value:
                        i += 1
                        value = argv[i] if i < len(argv) else ""
                    opts.flags.add("-" + char)
                    if char == "e":
                        opts.patterns.append(value)
                    elif char == "f":
                        opts.trusted_pattern = False
                    break
                if char not in _SHORT_NOARG:
                    # Unknown flag: its arity is unknown, so is the pattern.
                    opts.trusted_pattern = False
                opts.flags.add("-" + char)
        i += 1
    if not opts.patterns and positional:
        opts.patterns.append(positional.pop(0))
    opts.operands = positional
    return opts


def _highlighter(opts: _Options):
    """Exact literal match ranges, or None when the pattern cannot be mirrored."""
    if not opts.trusted_pattern or opts.has("-v", "--invert-match") or not opts.patterns:
        return None
    fixed = opts.has("-F", "--fixed-strings")
    literals = []
    for pattern in opts.patterns:
        if not pattern or (not fixed and not _LITERAL.fullmatch(pattern)):
            return None
        literals.append(re.escape(pattern))
    flags = re.I if opts.has("-i", "--ignore-case") else 0
    body = "|".join(sorted(literals, key=len, reverse=True))
    if opts.has("-w", "--word-regexp"):
        body = rf"(?<!\w)(?:{body})(?!\w)"
    regex = re.compile(body, flags)

    def spans(text: str) -> tuple[tuple[int, int], ...]:
        return tuple((m.start(), m.end()) for m in regex.finditer(text) if m.end() > m.start())
    return spans


class _Collector:
    def __init__(self) -> None:
        self.groups: OrderedDict[str, dict] = OrderedDict()
        self.total = 0
        self.kept = 0
        self.hidden_groups = 0
        self._omitted_groups: set[str] = set()
        self.diagnostics: list[str] = []

    def group(self, path: str) -> dict:
        if path in self.groups:
            return self.groups[path]
        if len(self.groups) >= MAX_GROUPS:
            if path not in self._omitted_groups:
                self._omitted_groups.add(path)
                self.hidden_groups += 1
            return {"lines": [], "count": 0, "hidden": 0}
        self.groups[path] = {"lines": [], "count": 0, "hidden": 0}
        return self.groups[path]

    def add(self, path: str, number: int | None, text: str, spans=(), *, context=False) -> None:
        group = self.group(path)
        if not context:
            self.total += 1
            if path in self.groups:
                group["count"] += 1
        elif path not in self.groups:
            return
        if path not in self.groups:
            return
        if len(group["lines"]) >= MAX_LINES_PER_GROUP or self.kept >= MAX_LINES_TOTAL:
            group["hidden"] += 1
            return
        shown, cut = clip(clean(text))
        if cut:
            spans = tuple((a, min(b, len(shown) - 1)) for a, b in spans if a < len(shown) - 1)
        group["lines"].append((number, shown, tuple(spans), context))
        self.kept += 1

    def gap(self, path: str | None) -> None:
        if path is not None and path in self.groups and self.groups[path]["lines"]:
            self.groups[path]["lines"].append((None, "", (), True))


def _label(path: str) -> str:
    return clip(clean(path), MAX_PATH_CHARS)[0]


_LOOKAHEAD = 64
# Overlapping ``:N:`` / ``-N-`` separators (lookahead), found in C rather than per char.
_SPLIT = re.compile(r"(?=([:-])(\d+)\1)")


@dataclass(frozen=True)
class _Split:
    path: str
    context: bool
    number: int
    text: str


def _splits(raw: str) -> list[_Split]:
    """Every reading of ``raw`` as ``path:N:text`` (match) or ``path-N-text`` (context).

    A path may itself contain ``-12-`` or ``:3:``, so one line can have several
    readings; the caller picks the one its neighbours agree with.
    """
    found = []
    for m in _SPLIT.finditer(raw, 1, MAX_PATH_CHARS + 1):
        i, sep, digits = m.start(), m.group(1), m.group(2)
        found.append(_Split(raw[:i], sep == "-", int(digits), raw[i + len(digits) + 2:]))
    return found


def _parse_with_paths(lines: list[str], spans_of, out: _Collector,
                      operands: list[str]) -> bool:
    """``path:N:text`` / ``path-N-text`` / ``--`` (with -A/-B/-C context).

    Context lines may come before the first match of their file, so the path
    is resolved by agreement: keep the current file while the line allows it,
    otherwise take the reading that the most following lines share; on a tie
    the shortest path wins (grep prints the path first, and line text holds
    ``:N:`` far more often than a file name). Every file must hold a match.
    """
    rows: list[list[_Split] | str | None] = []
    for raw in lines:
        if not raw:
            continue
        if raw.startswith(_DIAG):
            rows.append(raw)
        elif raw == "--":
            rows.append(None)
        else:
            splits = _splits(raw)
            if not splits:
                return False
            rows.append(splits)
    current: str | None = None
    explicit_paths = set(operands)
    for index, row in enumerate(rows):
        if isinstance(row, str):
            out.diagnostics.append(clip(clean(row))[0])
            continue
        if row is None:
            out.gap(_label(current) if current is not None else None)
            continue
        choice = next((split for split in row if split.path == current), None)
        if choice is None:
            # An explicit file operand is stronger evidence than separator
            # length: a file named a:2:b can emit a:2:b:1:foo.
            exact = [split for split in row if split.path in explicit_paths]
            if len(exact) == 1:
                choice = exact[0]
        if choice is None:
            def agreement(path: str) -> int:
                run = 0
                for later in rows[index + 1:index + 1 + _LOOKAHEAD]:
                    if not isinstance(later, list) or not any(s.path == path for s in later):
                        break
                    run += 1
                return run
            choice = min(row, key=lambda split: (-agreement(split.path), len(split.path)))
        current = choice.path
        label = _label(choice.path)
        out.add(label, choice.number, choice.text,
                () if choice.context or not spans_of else spans_of(clean(choice.text)),
                context=choice.context)
    return all(group["count"] > 0 for group in out.groups.values())


def _parse_numbered(lines: list[str], opts: _Options, spans_of, out: _Collector) -> bool:
    heading = opts.has("--heading")
    body = [line for line in lines if line and line != "--" and not line.startswith(_DIAG)]
    no_file = opts.has("-h", "--no-filename") or (
        not opts.has("-H", "--with-filename") and not heading and body
        and all(_NUM.match(line) for line in body))
    if not (no_file or heading):
        return _parse_with_paths(lines, spans_of, out, opts.operands)
    single = _label(opts.operands[0]) if len(opts.operands) == 1 else (
        "(stdin)" if not opts.operands else "")
    current: str | None = single if no_file else None
    for raw in lines:
        if not raw:
            continue
        if raw.startswith(_DIAG):
            out.diagnostics.append(clip(clean(raw))[0])
            continue
        if raw == "--":
            out.gap(current)
            continue
        m = _NUM.match(raw)
        if m is None:
            if heading and not no_file:
                current = _label(raw)
                continue
            return False
        if current is None:
            return False
        number, sep, text = int(m.group(1)), m.group(2), m.group(3)
        out.add(current, number, text, () if sep == "-" or not spans_of
                else spans_of(clean(text)), context=sep == "-")
    return True


def _parse_json(lines: list[str], out: _Collector) -> bool:
    merged: OrderedDict[tuple[str, int], dict] = OrderedDict()
    for raw in lines:
        if not raw.strip():
            continue
        if raw.startswith(_DIAG):
            out.diagnostics.append(clip(clean(raw))[0])
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            return False
        if not isinstance(event, dict) or event.get("schema") != "zgrep/1":
            return False
        kind = event.get("type")
        if kind not in ("match", "context"):
            continue  # summaries and future event types add nothing to show
        path, line, text = event.get("path"), event.get("line"), event.get("text")
        if not isinstance(path, str) or type(line) is not int or not isinstance(text, str):
            return False
        key = (path, line)
        entry = merged.setdefault(key, {"text": text, "spans": [], "context": kind == "context",
                                        "matches": 0})
        if kind == "match":
            entry["context"] = False
            entry["matches"] += 1
            match, column = event.get("match"), event.get("column")
            if isinstance(match, str) and match and not event.get("inverted"):
                cleaned = clean(text)
                start = column - 1 if type(column) is int and column > 0 else -1
                if not (0 <= start and cleaned[start:start + len(match)] == match):
                    start = cleaned.find(match)
                if start >= 0:
                    entry["spans"].append((start, start + len(match)))
    for (path, line), entry in merged.items():
        label = _label(path)
        if entry["context"]:
            out.add(label, line, entry["text"], context=True)
            continue
        out.add(label, line, entry["text"], tuple(sorted(set(entry["spans"]))))
        # One line with several matches still counts every match.
        extra = entry["matches"] - 1
        if extra > 0:
            out.total += extra
            if label in out.groups:
                out.groups[label]["count"] += extra
    return True


def _parse_files(lines: list[str], out: _Collector) -> bool:
    for raw in lines:
        if not raw:
            continue
        if raw.startswith(_DIAG):
            out.diagnostics.append(clip(clean(raw))[0])
            continue
        path = _label(raw)
        if path in out.groups:
            pass
        elif len(out.groups) < MAX_GROUPS:
            out.group(path)
        elif path not in out._omitted_groups:
            out._omitted_groups.add(path)
            out.hidden_groups += 1
        out.total += 1
    return True


def _parse_counts(lines: list[str], opts: _Options, out: _Collector) -> bool:
    for raw in lines:
        if not raw:
            continue
        if raw.startswith(_DIAG):
            out.diagnostics.append(clip(clean(raw))[0])
            continue
        path, sep, number = raw.rpartition(":")
        if not number.isdigit():
            return False
        if not sep:
            path = opts.operands[0] if len(opts.operands) == 1 else "(stdin)"
        count = int(number)
        if count:
            out.total += count
            label = _label(path)
            group = out.group(label)
            if label in out.groups:
                group["count"] += count
    return True


def _files(count: int) -> str:
    return tr("{n} file", n=count) if count == 1 else tr("{n} files", n=count)


def _lines(count: int) -> str:
    return tr("{n} matching line", n=count) if count == 1 else tr("{n} matching lines", n=count)


def parse(identification, output: str, exit_code: int | None, truncated: bool):
    from isycode.tool_presentation import Presentation, ResultGroup, ResultLine

    opts = _options(identification.argv)
    if opts.has("--null", "-Z") or any(flag.startswith("--json=") for flag in opts.flags):
        return None
    lines, cut = bounded_lines(output)
    out = _Collector()
    files_mode = opts.has("-l", "--files-with-matches", "-L", "--files-without-match")
    counts_mode = opts.has("-c", "--count", "--count-matches")
    quiet = opts.has("-q", "--quiet", "--silent")
    if opts.has("--json"):
        ok = _parse_json(lines, out)
    elif files_mode:
        ok = _parse_files(lines, out)
    elif counts_mode:
        ok = _parse_counts(lines, opts, out)
    elif quiet:
        ok = not any(line and not line.startswith(_DIAG) for line in lines)
        out.diagnostics.extend(clip(clean(line))[0] for line in lines if line)
    elif opts.has("-n", "--line-number"):
        ok = _parse_numbered(lines, opts, _highlighter(opts), out)
    else:
        ok = False  # without line numbers the structure is ambiguous
    if not ok:
        return None
    if exit_code is not None and exit_code == 1 and out.total and not files_mode:
        return None  # grep says "none" but lines parsed as matches: not certain
    notes = []
    if cut:
        notes.append(tr("display parsed the first part of the output; raw output has all of it"))
    for data in out.groups.values():
        while data["lines"] and data["lines"][-1][0] is None:
            data["lines"].pop()  # a "--" between two files belongs to neither
    groups = tuple(
        ResultGroup(path, tuple(ResultLine(n, t, s, c) for n, t, s, c in data["lines"]),
                    data["count"], data["hidden"])
        for path, data in list(out.groups.items())[:MAX_GROUPS])
    hidden_groups = out.hidden_groups
    if exit_code is None:
        outcome, summary = "running", tr("running")
    elif exit_code >= 2:
        outcome, summary = "error", tr("error · exit {code}", code=exit_code)
    elif files_mode:
        outcome = "files" if out.total else "no_matches"
        summary = _files(out.total) if out.total else tr("no files")
    elif quiet:
        outcome = "matches" if exit_code == 0 else "no_matches"
        summary = tr("match found") if exit_code == 0 else tr("no matches")
    elif out.total:
        outcome = "counts" if counts_mode else "matches"
        summary = _lines(out.total) + " · " + _files(len(out.groups) + out.hidden_groups)
    else:
        outcome, summary = "no_matches", tr("no matches")
    if cut and outcome not in ("error", "running"):
        summary += " · " + tr("partial count")
    if truncated:
        summary += " · " + tr("output truncated")
    return Presentation(identification, outcome, summary, groups, hidden_groups,
                        tuple(out.diagnostics[:20]), truncated, exit_code, tuple(notes))


def _identity():
    from isycode.tool_presentation import ToolIdentity
    return ToolIdentity("ziggrep", "⌕", "[zg]", "ZiGrep", CYAN)


def _spec():
    from isycode.tool_presentation import ToolSpec
    return ToolSpec(_identity(), frozenset({"ziggrep", "zigrep"}), parse)


SPEC = _spec()
