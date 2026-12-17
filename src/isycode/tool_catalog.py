"""Deterministic schema discovery for large, turn-local MCP catalogs.

The index only promotes existing schemas. Flow can query the configured Hub
via the ordinary MCP dispatcher. A match never invokes a downstream tool.
"""

from __future__ import annotations

import hashlib
import json
import re

SEARCH = "isycode_tool_search"
EAGER_LIMIT = 32
PAGE_SIZE = 16
DISCOVER = "mcp__isymcp-hub__hub_discover"
DESCRIBE = "mcp__isymcp-hub__hub_describe"
EXECUTE = "mcp__isymcp-hub__hub_execute"


def _server_index_summary(remote: list[dict], *, max_chars: int = 900) -> str:
    by_server: dict[str, list[str]] = {}
    for schema in remote:
        full = _name(schema)
        parts = full.split("__", 2)
        if len(parts) < 3:
            continue
        by_server.setdefault(parts[1], []).append(parts[2])
    chunks: list[str] = []
    for server in sorted(by_server):
        names = by_server[server]
        preview = ", ".join(names[:4])
        extra = f", +{len(names) - 4}" if len(names) > 4 else ""
        chunks.append(f"{server} ({preview}{extra})")
    summary = "; ".join(chunks)
    if len(summary) <= max_chars:
        return summary
    return summary[: max_chars - 1].rstrip(" ;,") + "…"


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
        self.hub = {_name(t): t for t in self.remote if _name(t) in {DISCOVER, DESCRIBE, EXECUTE}}
        self._hub_cache: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {}
        self._pinned: list[dict] = []
        self._pinned_names: set[str] = set()
        self.lazy = len(self.remote) > EAGER_LIMIT
        if self.lazy:
            self.snapshot = _digest(self.remote)
            server_summary = _server_index_summary(self.remote)
            self.base.append(
                {
                    "type": "function",
                    "function": {
                        "name": SEARCH,
                        "description": (
                            f"Search local MCP tools by server, name or keywords before calling them. "
                            f"The next request offers up to {PAGE_SIZE} matching schemas, replacing the previous selection. "
                            "Flow may send nonempty queries to the configured local ISyMCP Hub for discovery. "
                            "Use an empty query to browse. Prefer a direct match over hub_execute. "
                            "Available servers: " + server_summary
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

    def _with_pinned(self, schemas: list[dict]) -> list[dict]:
        if not self._pinned:
            return schemas
        existing = {_name(t) for t in schemas}
        return schemas + [t for t in self._pinned if _name(t) not in existing]

    def preload_server(self, server: str) -> list[dict]:
        """Promote every local MCP tool belonging to ``server`` into the active tool set."""
        prefix = f"mcp__{server}__"
        if not self.lazy:
            return self.initial()
        for schema in self.remote:
            name = _name(schema)
            if name.startswith(prefix) and name not in self._pinned_names:
                self._pinned_names.add(name)
                self._pinned.append(schema)
        return self.initial()

    def initial(self) -> list[dict]:
        return self._with_pinned(list(self.base)) if self.lazy else self.base + self.remote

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
        if not ranked and len(terms) > 1:
            for schema in self.remote:
                name = _name(schema).casefold()
                description = schema["function"].get("description", "").casefold()
                hits = sum(word in name or word in description for word in terms)
                if hits:
                    rank = (
                        -hits,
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
        if query and not ranked:
            result["hint"] = _hint(query)
        return result, self._with_pinned(self.base + selected)

    async def search_with_hub(self, raw: str, dispatch, call_id: str) -> tuple[dict, list[dict] | None]:
        """Augment the first local page. Reuse one bounded discovery per query per turn."""
        result, schemas = self.search(raw)
        if schemas is None:
            return result, None
        args = json.loads(raw)
        query = args["query"].casefold().strip()
        if not query or "cursor" in args:
            return result, schemas
        matches = ()
        if DISCOVER in self.hub and dispatch is not None:
            if query not in self._hub_cache:
                call = {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": DISCOVER, "arguments": json.dumps({"query": query})},
                }
                try:
                    _, text = await dispatch(call)
                    self._hub_cache[query] = _matches(text)
                except (OSError, ValueError, TimeoutError):
                    self._hub_cache[query] = ("unavailable", ())
            result["hub_status"], matches = self._hub_cache[query]
            if result["hub_status"] == "denied":
                result["hint"] = "Hub discovery was denied. Do not retry it. Local results only."
                return result, schemas
        if matches and EXECUTE in self.hub:
            result["hub_matches"] = [
                {"server": server, "tool": tool, "via": EXECUTE} for server, tool in matches
            ]
            if not result["available"]:
                result["hint"] = "Use hub_describe for the schema, then hub_execute with server, tool and arguments."
        elif not result["available"]:
            result["hint"] = _hint(query)
        # Promote the actual local router, never a schema supplied inside a remote result.
        if ("hint" in result or "hub_matches" in result) and DISCOVER in self.hub:
            existing = {_name(t) for t in schemas}
            for name in ([DESCRIBE, EXECUTE] if "hub_matches" in result else [DISCOVER]):
                if name in self.hub and name not in existing:
                    schemas.append(self.hub[name])
        return result, schemas


def _hint(query: str) -> str:
    return f"If configured and authorized, try {DISCOVER} query={json.dumps(query, ensure_ascii=False)}"


def _matches(text: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Read only bounded identifiers from an untrusted structured Hub response."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return "unavailable", ()
    if isinstance(data, dict) and (
        data.get("decision") == "DENY" or data.get("status") == "rejected_by_user"
    ):
        return "denied", ()
    if not isinstance(data, dict) or data.get("is_error") or data.get("error"):
        return "unavailable", ()
    payload = data.get("structuredContent")
    if not isinstance(payload, dict) or payload.get("error"):
        return "unavailable", ()
    rows = payload.get("matches")
    if not isinstance(rows, list):
        return "unavailable", ()
    hits = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = (row.get("server"), row.get("tool"))
        if not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", v) for v in key):
            continue
        score = row.get("score")
        hits[key] = max(hits.get(key, 0), score if type(score) is int else 0)
    return "ok", tuple(sorted(hits, key=lambda k: (-hits[k], k))[:PAGE_SIZE])
