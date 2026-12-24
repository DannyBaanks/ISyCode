"""Persistent switches for implemented runtime tools; never register schema-only tools."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from core.desktop_tools import BASH, CI, DESKTOP, OLD_BASH, Presets, schema
from core.ide_state import atomic_write, project_state, state_lock


class ToolSettings:
    def __init__(self, workspace: str | Path):
        self.presets = Presets(workspace)
        self.path = project_state(workspace) / "tools.json"

    def _load(self):
        if not self.path.exists():
            return {}
        data = json.loads(self.path.read_text())
        if not isinstance(data, dict) or any(not isinstance(value, bool) for value in data.values()):
            raise ValueError("La configuración de herramientas no es válida.")
        if OLD_BASH in data:  # Whoever turned it off keeps it off under the new name.
            data.setdefault(BASH, data[OLD_BASH])
            del data[OLD_BASH]
        return data

    def available(self, name):
        if name == CI:
            return True
        if name == BASH:
            return Path("/bin/bash").is_file()
        if name.startswith("local_"):
            return name in self.presets.load()
        if name == "run_command":
            from core.runtime.linux import installation_status
            return installation_status()["installed"]
        from core.isycode_tools import ALL_ISYCODE_TOOLS
        # Legacy Python interpreter execution is intentionally unavailable.
        return name in ({"read", "write", "edit", "project_tree", "glob", "grep", "verify", "resident_query", "resident_scan"} | ALL_ISYCODE_TOOLS)

    def enabled(self, name):
        return self.available(name) and self._load().get(name, True)

    def set_enabled(self, name, enabled):
        if not self.available(name):
            raise ValueError("Esta herramienta no tiene un runtime habilitado.")
        with state_lock(self.path.with_suffix(".lock")):
            values = self._load()
            values[name] = bool(enabled)
            atomic_write(self.path, json.dumps(values, indent=2) + "\n")

    def catalog(self):
        from core.agent.run import AVAILABLE_TOOLS
        tools = AVAILABLE_TOOLS + self.desktop()
        return [{**copy.deepcopy(tool["function"]), "builtin": not tool["function"]["name"].startswith("local_"),
                 "available": self.available(tool["function"]["name"]),
                 "enabled": self.enabled(tool["function"]["name"])} for tool in tools]

    def desktop(self):
        return DESKTOP + [schema(key, row["description"]) for key, row in self.presets.load().items()]
