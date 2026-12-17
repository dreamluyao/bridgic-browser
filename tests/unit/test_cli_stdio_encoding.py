"""CLI output must survive a non-UTF-8 stdout (Windows pipes default to the ANSI code page)."""
from __future__ import annotations

import os
import subprocess
import sys

_GLYPHS = "search \U0001F50D 搜索 "

_SCRIPT = (
    "import click\n"
    "from bridgic.browser.cli import ensure_utf8_stdio\n"
    "{call}"
    f"click.echo({_GLYPHS!r})\n"
    f"click.echo({_GLYPHS!r}, err=True)\n"
)


def _run(call: str) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env.pop("PYTHONUTF8", None)
    env["PYTHONIOENCODING"] = "cp1252"  # what a piped stdout gets on Windows
    return subprocess.run(
        [sys.executable, "-c", _SCRIPT.format(call=call)],
        capture_output=True,
        env=env,
        timeout=60,
    )


def test_narrow_encoding_crashes_without_fix() -> None:
    """Guards the test itself: the simulated environment really reproduces the bug."""
    proc = _run("")
    assert proc.returncode != 0
    assert b"UnicodeEncodeError" in proc.stderr


def test_ensure_utf8_stdio_emits_utf8() -> None:
    proc = _run("ensure_utf8_stdio()\n")
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    assert proc.stdout.decode("utf-8").strip() == _GLYPHS
    assert proc.stderr.decode("utf-8").strip() == _GLYPHS


def test_ensure_utf8_stdio_is_idempotent() -> None:
    proc = _run("ensure_utf8_stdio()\nensure_utf8_stdio()\n")
    assert proc.returncode == 0
    assert proc.stdout.decode("utf-8").strip() == _GLYPHS
