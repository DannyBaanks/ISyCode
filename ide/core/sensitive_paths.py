"""Sensitive filename policy for provider-callable IDE file tools.

The IDE is packaged independently from the main ``isycode`` distribution, so
it cannot import ``isycode.sensitive_paths`` at runtime.  Keep these constants
identical to that canonical policy; the repository regression suite asserts
their parity.
"""

from __future__ import annotations

from pathlib import PurePath


SENSITIVE_NAMES = frozenset({
    ".git", ".isycode", ".ssh", ".aws", ".gnupg", ".kube",
    ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".htpasswd", ".pgpass",
    ".bash_history", ".zsh_history",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "credentials", "credentials.json",
    "secrets.json", "secrets.yaml", "secrets.yml", "vault.json",
    "shadow", "gshadow", "sudoers",
})
SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".tfstate", ".jks", ".keystore")


def is_sensitive_path_name(name: str) -> bool:
    """Return whether one path component names a credential container."""
    lower = name.casefold()
    return (lower in SENSITIVE_NAMES
            or lower == ".env" or lower.startswith(".env.")
            or lower.endswith(SENSITIVE_SUFFIXES))


def has_sensitive_path_part(path: str | PurePath) -> bool:
    """Return whether any component of a relative path is sensitive."""
    parts = path.parts if isinstance(path, PurePath) else PurePath(path).parts
    return any(is_sensitive_path_name(part) for part in parts)


def git_sensitive_excludes() -> tuple[str, ...]:
    """Return Git pathspecs that omit the same sensitive names from bulk reads."""
    patterns = [
        f":(exclude,glob,icase){prefix}{name}{suffix}"
        for name in sorted(SENSITIVE_NAMES | {".env"})
        for prefix in ("", "**/")
        for suffix in ("", "/**")
    ]
    patterns.extend(
        f":(exclude,glob,icase){prefix}{pattern}{suffix}"
        for pattern in (".env.*", *(f"*{suffix}" for suffix in SENSITIVE_SUFFIXES))
        for prefix in ("", "**/")
        for suffix in ("", "/**")
    )
    return tuple(patterns)
