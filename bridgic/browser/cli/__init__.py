"""
bridgic.browser.cli — command-line interface for bridgic-browser.

Entry point: ``bridgic-browser`` (configured in pyproject.toml).
"""
import sys

from ._commands import cli


def ensure_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr when Python picked a narrower encoding.

    On Windows, a redirected or piped stream (an agent capturing output, a
    ``> file`` redirect) uses the ANSI code page — e.g. cp1252 — so echoing
    a snapshot that contains an icon glyph or CJK text raises
    ``UnicodeEncodeError: 'charmap' codec can't encode ...``. An interactive
    console is already UTF-8, and so is everything on POSIX with a UTF-8
    locale, so this is a no-op there. ``errors="replace"`` covers lone
    surrogates that page text can carry through JSON.
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding == "utf8":
            continue
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def main() -> None:
    """CLI entry point called by the ``bridgic-browser`` script."""
    ensure_utf8_stdio()
    cli()


__all__ = ["main", "cli", "ensure_utf8_stdio"]
