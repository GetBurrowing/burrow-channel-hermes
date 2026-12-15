"""The one-line tool step shown in the agent's temporary Burrow bubble.

A step is Hermes's own progress line ("📖 Reading notes.txt"), trimmed so it
fits one short line. It is PLAIN text: core renders the streaming bubble body
as plain text, so markdown markers would reach the screen as literal
characters. Nothing here re-words, parses or wraps Hermes's text.
"""

from __future__ import annotations

import re

# A token (a run of non-space characters) longer than this is cut, so a long
# path or flag cannot overflow the bubble without a place to wrap.
MAX_TOKEN = 30
# The whole step, in characters, ellipsis included.
MAX_LINE = 60
ELLIPSIS = "…"

_LONG_TOKEN = re.compile(rf"\S{{{MAX_TOKEN + 1},}}")


def step_line(raw: str) -> str | None:
    """``raw`` as one step line, or None when nothing is left (the caller then
    keeps the previous step).

    In this order: the first line only; any token over 30 characters cut to 29
    plus "…"; the line capped at 60 characters ending "…"; both ends trimmed.
    A traceback, a path dump or a multi-line command keeps only its first line.
    """
    if not isinstance(raw, str):
        return None
    lines = raw.splitlines()
    line = lines[0] if lines else ""
    line = _LONG_TOKEN.sub(lambda m: m.group(0)[: MAX_TOKEN - 1] + ELLIPSIS, line)
    if len(line) > MAX_LINE:
        line = line[: MAX_LINE - 1] + ELLIPSIS
    line = line.strip()
    return line or None
