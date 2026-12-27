"""ISyCode IDE: native desktop entry, independent of the official isycode CLI."""

__version__ = "1.0.0"


def main() -> int:
    from .__main__ import main as entry
    return entry()
