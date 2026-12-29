"""Check the two versions, release channel and exact native download set."""
from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def versions(ref: str) -> tuple[str, str]:
    def read(directory: Path) -> str:
        with (directory / "pyproject.toml").open("rb") as stream:
            return tomllib.load(stream)["project"]["version"]

    tui, ide = read(ROOT), read(ROOT / "ide")
    for version in (tui, ide):
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:rc[0-9]+)?", version):
            raise ValueError(f"Unsupported version: {version}")
    if ref.startswith("refs/tags/"):
        if ref == f"refs/tags/preview-v{tui}" and "rc" in tui:
            return tui, ide
        if ref != f"refs/tags/v{tui}" or "rc" in tui + ide:
            raise ValueError(f"Wrong tag or channel for TUI {tui} and IDE {ide}: {ref}")
    return tui, ide


def expected(tui: str) -> set[str]:
    return {
        f"isycode-{tui}-windows-x86_64.exe",
        f"isycode-{tui}-linux-x86_64",
        f"isycode-{tui}-linux-x86_64.deb",
        f"isycode-{tui}-linux-x86_64.AppImage",
        f"isycode-{tui}-macos-arm64.pkg",
        f"isycode-{tui}-macos-arm64.tar.gz",
        "ISyCode-IDE-linux-x86_64.AppImage",
        "ISyCode-IDE-windows-x86_64.exe",
        "ISyCode-IDE-macos-arm64.dmg",
    }


def manifest(folder: Path, tui: str) -> str:
    files = expected(tui)
    actual = {entry.name for entry in folder.iterdir()}
    if actual != files:
        raise ValueError(f"Missing: {sorted(files - actual)}, unexpected: {sorted(actual - files)}")
    lines = []
    for name in sorted(files):
        path = folder / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Invalid package: {name}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {name}\n")
    return "".join(lines)


if __name__ == "__main__":
    tui, ide = versions(os.environ["GITHUB_REF"])
    if sys.argv[1] == "versions":
        print(f"tui={tui}\nide={ide}")
    else:
        folder = Path(sys.argv[1])
        (folder / "SHA256SUMS.txt").write_text(manifest(folder, tui), encoding="ascii")
