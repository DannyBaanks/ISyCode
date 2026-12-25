"""Build isycompact (Zig) where the TUI and IDE bridges look for it.

Used by CI and the release lanes so a packaged ISyCode ships the binary
instead of relying on a hand build on one machine:

    python scripts/build_isycompact.py            # zig build test + build
    python scripts/build_isycompact.py --no-test  # build only

Zig is pinned (0.16.0, the version build.zig.zon requires). A matching
zig already on PATH is used as-is; otherwise the official tarball for
this platform is downloaded and verified against its pinned sha256
before anything runs. The binary lands in
src/isycode/native/isycompact/zig-out/bin/, which is gitignored build
output: package-data (pyproject.toml) and the IDE PyInstaller spec pick
it up from there when packaging, same pattern as libisyjournal.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ZIG_VERSION = "0.16.0"
# Official tarballs from https://ziglang.org/download/0.16.0/ with the
# sha256 published in https://ziglang.org/download/index.json.
_TARBALLS = {
    ("linux", "x86_64"): ("zig-x86_64-linux-0.16.0.tar.xz",
                            "70e49664a74374b48b51e6f3fdfbf437f6395d42509050588bd49abe52ba3d00"),
    ("linux", "aarch64"): ("zig-aarch64-linux-0.16.0.tar.xz",
                             "ea4b09bfb22ec6f6c6ceac57ab63efb6b46e17ab08d21f69f3a48b38e1534f17"),
    ("darwin", "x86_64"): ("zig-x86_64-macos-0.16.0.tar.xz",
                             "0387557ed1877bc6a2e1802c8391953baddba76081876301c522f52977b52ba7"),
    ("darwin", "arm64"): ("zig-aarch64-macos-0.16.0.tar.xz",
                            "b23d70deaa879b5c2d486ed3316f7eaa53e84acf6fc9cc747de152450d401489"),
    ("win32", "amd64"): ("zig-x86_64-windows-0.16.0.zip",
                           "68659eb5f1e4eb1437a722f1dd889c5a322c9954607f5edcf337bc3684a75a7e"),
}
ROOT = Path(__file__).resolve().parent.parent
NATIVE_DIR = ROOT / "src" / "isycode" / "native" / "isycompact"
_EXE = "isycompact.exe" if os.name == "nt" else "isycompact"


def _zig_version(zig: str) -> str | None:
    try:
        out = subprocess.run([zig, "version"], capture_output=True, text=True, timeout=30)
    except OSError:
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _download_zig() -> str:
    key = (sys.platform, platform.machine().lower())
    entry = _TARBALLS.get(key)
    if entry is None:
        raise SystemExit(f"no pinned zig {ZIG_VERSION} tarball for {key}; install zig on PATH")
    name, sha256 = entry
    url = f"https://ziglang.org/download/{ZIG_VERSION}/{name}"
    cache = Path(tempfile.gettempdir()) / f"isycode-zig-{ZIG_VERSION}"
    archive = cache / name
    cache.mkdir(parents=True, exist_ok=True)
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != sha256:
        print(f"downloading {url}")
        with urllib.request.urlopen(url) as response, archive.open("wb") as handle:
            shutil.copyfileobj(response, handle)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != sha256:
        archive.unlink(missing_ok=True)
        raise SystemExit(f"zig tarball sha256 mismatch: {digest} != {sha256}")
    dest = cache / name.rsplit(".tar.xz", 1)[0].rsplit(".zip", 1)[0]
    if not dest.is_dir():
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(cache)
        else:
            with tarfile.open(archive) as bundle:
                bundle.extractall(cache, filter="data")
    zig = dest / ("zig.exe" if os.name == "nt" else "zig")
    if not zig.is_file():
        raise SystemExit(f"zig tarball did not contain {zig}")
    return str(zig)


def find_zig() -> str:
    override = os.environ.get("ZIG", "").strip()
    for candidate in (override, shutil.which("zig") or ""):
        if candidate and _zig_version(candidate) == ZIG_VERSION:
            return candidate
    zig = _download_zig()
    if _zig_version(zig) != ZIG_VERSION:
        raise SystemExit(f"downloaded zig reports {_zig_version(zig)}, expected {ZIG_VERSION}")
    return zig


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-test", action="store_true", help="skip zig build test")
    args = parser.parse_args()
    zig = find_zig()
    print(f"zig {ZIG_VERSION}: {zig}")
    if not args.no_test:
        subprocess.run([zig, "build", "test"], cwd=NATIVE_DIR, check=True)
    subprocess.run([zig, "build", "-Doptimize=ReleaseFast"], cwd=NATIVE_DIR, check=True)
    built = NATIVE_DIR / "zig-out" / "bin" / _EXE
    if not built.is_file():
        raise SystemExit(f"zig build did not produce {built}")
    out = subprocess.run([str(built), "version"], capture_output=True, text=True, timeout=30)
    print(f"{built} ({built.stat().st_size} bytes): {out.stdout.strip()}")
    if out.returncode != 0 or "isycompact" not in out.stdout:
        raise SystemExit("built isycompact does not answer `version`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
