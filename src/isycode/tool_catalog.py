"""Deterministic schema discovery for large, turn-local MCP catalogs.

The index contains only tools already offered by the owner. It cannot run a
tool or grant access. Actual calls still use the ordinary MCP dispatcher.
"""

from __future__ import annotations

import hashlib
import json
import re

SEARCH = "isycode_tool_search"
EAGER_LIMIT = 16
PAGE_SIZE = 6


def _name(schema: dict) -> str:
    return schema["function"]["name"]


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:20]


class ToolCatalog:
    def __init__(self, tools: list[dict]):
        self.base = [t for t in tools if not _name(t).startswith("mcp__")]
        self.remote = sorted((t for t in tools if _name(t).startswith("mcp__")), key=_name)
        self.lazy = len(self.remote) > EAGER_LIMIT
        if self.lazy:
            self.snapshot = _digest(self.remote)
            servers = sorted({_name(t).split("__")[1] for t in self.remote})
            self.base.append(
                {
                    "type": "function",
                    "function": {
                        "name": SEARCH,
                        "description": (
                            "Search local MCP tools by server, name or keywords before calling them. "
                            "The next request offers up to six matching schemas, replacing the previous selection. "
                            "Use an empty query to browse. Prefer a direct match over hub_execute. "
                            "Available server prefixes: " + ", ".join(servers)[:512]
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "query": {"type": "string", "maxLength": 160},
                                "cursor": {
                                    "type": "string",
                                    "description": "Exact next_cursor for the same query.",
                                },
                            },
                            "required": ["query"],
                            "additionalProperties": False,
                        },
                    },
                }
            )

    def initial(self) -> list[dict]:
        return list(self.base) if self.lazy else self.base + self.remote

    def search(self, raw: str) -> tuple[dict, list[dict] | None]:
        try:
            args = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            args = None
        if (
            not self.lazy
            or not isinstance(args, dict)
            or set(args) - {"query", "cursor"}
            or not isinstance(args.get("query"), str)
            or len(args["query"]) > 160
        ):
            return {
                "error": {
                    "code": "invalid_arguments",
                    "message": "Supply query and optional cursor.",
                }
            }, None
        query = args["query"].casefold().strip()
        terms = re.findall(r"[^\W_]+", query)
        if query and not terms:
            return {
                "error": {"code": "invalid_arguments", "message": "Use a tool name or keywords."}
            }, None
        ranked = []
        for schema in self.remote:
            name = _name(schema).casefold()
            description = schema["function"].get("description", "").casefold()
            if all(word in name or word in description for word in terms):
                rank = (
                    name != query,
                    not name.endswith("__" + query),
                    -sum(word in name for word in terms),
                    name,
                    _name(schema),
                )
                ranked.append((rank, schema))
        ranked.sort(key=lambda pair: pair[0])
        key = _digest([self.snapshot, query])
        start = 0
        if "cursor" in args:
            cursor = args["cursor"]
            match = (
                re.fullmatch(r"([0-9a-f]{20}):([1-9][0-9]{0,7})", cursor)
                if isinstance(cursor, str)
                else None
            )
            if (
                not match
                or match[1] != key
                or int(match[2]) >= len(ranked)
                or int(match[2]) % PAGE_SIZE
            ):
                return {
                    "error": {"code": "stale_cursor", "message": "Restart search without cursor."}
                }, None
            start = int(match[2])
        selected = [schema for _, schema in ranked[start : start + PAGE_SIZE]]
        end = start + len(selected)
        result = {
            "available": [_name(t) for t in selected],
            "total": len(ranked),
            "next_cursor": f"{key}:{end}" if end < len(ranked) else None,
        }
        return result, self.base + selected
