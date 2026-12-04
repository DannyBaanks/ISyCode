"""Bounded display of decoded MCP payloads; never changes results or tool identity."""
from __future__ import annotations

import math

from isycode.localization import tr
from isycode.tool_presentation._common import (
    MAX_ROWS, exit_summary, group, json_object, line, lines_summary, row, text_rows)


def unwrap(data: dict) -> tuple[dict, bool, bool, bool]:
    """Decode known transport containers at most four times, retaining error flags."""
    failed = truncated = decoded = False
    for _ in range(4):
        failed |= data.get('is_error') is True or data.get('isError') is True
        truncated |= data.get('truncated') is True
        if data.get('browser_read') is True:
            break
        inner = None
        if isinstance(data.get('text'), str) and 'is_error' in data:
            inner = json_object(data['text'])
        elif isinstance(data.get('structuredContent'), dict):
            inner = data['structuredContent']
        elif isinstance(data.get('content'), list) and len(data['content']) == 1:
            item = data['content'][0]
            if isinstance(item, dict) and item.get('type') == 'text':
                inner = json_object(item.get('text'))
        if inner is None:
            break
        decoded, data = True, inner
    # The last decoded layer can itself carry the final error/truncation flags.
    failed |= data.get('is_error') is True or data.get('isError') is True
    truncated |= data.get('truncated') is True
    return data, failed, truncated, decoded


def shell_result(identification, data: dict, *, failed: bool, truncated: bool):
    """Recognise the shell result schema, without classifying its command as a tool."""
    from isycode.tool_presentation import Presentation
    if not (isinstance(data.get('command'), str)
            and isinstance(data.get('stdout'), str)
            and isinstance(data.get('stderr'), str)
            and type(data.get('executed')) is bool):
        return None
    code = data.get('exit_code') if type(data.get('exit_code')) is int else None
    if not data['executed']:
        outcome, summary = 'unknown', tr('Not executed')
    elif data.get('timed_out') is True:
        outcome, summary = 'timed_out', tr('Timed out')
    elif failed or data.get('ok') is False or code not in (None, 0):
        outcome = 'error'
        summary = (exit_summary(code) if code not in (None, 0) else
                   tr('Server returned an error') + (' · ' + exit_summary(code) if code == 0 else ''))
    elif code is None:
        outcome, summary = 'unknown', tr('Exit status unavailable')
    else:
        outcome, summary = 'ok', exit_summary(code)
    duration = data.get('duration_ms')
    if type(duration) in (int, float) and 0 <= duration <= 86_400_000 and math.isfinite(duration):
        summary += ' · ' + str(round(duration)) + ' ms'
    if truncated:
        summary += ' · ' + tr('output truncated')
    groups = [group('', [row(data['command'], '$')])]
    budget = MAX_ROWS - 1
    for label, text in ((tr('Output'), data['stdout']), ('stderr', data['stderr'])):
        if not text:
            continue
        rows, hidden = text_rows(text)
        kept = rows[:budget]
        groups.append(group(label, kept, hidden=hidden + len(rows) - len(kept)))
        budget -= len(kept)
    return Presentation(identification, outcome, line(summary, 200), tuple(groups),
                        output_truncated=truncated, exit_code=code)


def json_fields(identification, data: dict, *, failed: bool, truncated: bool):
    """Readable JSON fields with one shared row budget and a bounded walk depth."""
    from isycode.tool_presentation import Presentation
    rows, hidden = [], 0

    def emit(text):
        nonlocal hidden
        if len(rows) < MAX_ROWS:
            rows.append(row(text))
        else:
            hidden += 1

    def walk(value, label='', depth=0):
        if len(rows) >= MAX_ROWS or depth >= 4:
            emit(label + ': …')
            return
        if isinstance(value, dict):
            if not value:
                emit(label + ': {}')
            for key, item in list(value.items())[:MAX_ROWS + 1]:
                walk(item, (label + ' · ' if label else '') + line(key, 80), depth + 1)
            if len(value) > MAX_ROWS + 1:
                emit('…')
        elif isinstance(value, list):
            if not value:
                emit(label + ': []')
            for index, item in enumerate(value[:MAX_ROWS + 1], start=1):
                walk(item, label + ' [' + str(index) + ']', depth + 1)
            if len(value) > MAX_ROWS + 1:
                emit('…')
        else:
            text = value if isinstance(value, str) else (
                'true' if value is True else 'false' if value is False else
                'null' if value is None else str(value))
            parts, more = text_rows(text)
            for index, part in enumerate(parts or [row('')]):
                emit((label + ': ' if index == 0 else '  ') + part.text)
            if more:
                emit('…')

    walk(data)
    failed |= data.get('ok') is False
    summary = (tr('Server returned an error') if failed else
               tr('Result · {lines}', lines=lines_summary(len(rows))))
    return Presentation(identification, 'error' if failed else 'ok', summary,
                        (group('', rows, hidden=hidden),), output_truncated=truncated)
