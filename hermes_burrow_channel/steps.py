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


# The one sentence added to an answer the turn stopped before it finished
# (markdown italics: core renders a persisted message as markdown).
STOPPED_NOTE = "_Stopped before finishing._"

# A fence opener or closer: up to 3 spaces, then 3 or more backticks or tildes.
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def close_open_fence(text: str) -> str:
    """``text`` with a code fence it leaves open closed by a matching marker.

    Line by line: an opener is 3 or more backticks or tildes (a backtick
    opener's info string holds no backtick); inside a block, only a line of the
    same character, at least as long, with nothing after it, closes it. An
    open block is closed with the opener's character at the opener's length.
    """
    open_char, open_len = "", 0
    for line in text.split("\n"):
        match = _FENCE.match(line)
        if match is None:
            continue
        run, rest = match.group(1), match.group(2)
        if not open_char:
            if run[0] == "`" and "`" in rest:
                continue  # inline code, not a fence
            open_char, open_len = run[0], len(run)
        elif run[0] == open_char and len(run) >= open_len and not rest.strip():
            open_char, open_len = "", 0
    if not open_char:
        return text
    return text.rstrip("\n") + "\n" + open_char * open_len


def stopped_message(partial: str) -> str:
    """The persisted form of an answer the turn stopped mid-way: the partial
    text once, any open code fence closed, then a blank line and the note as
    its own last paragraph, outside all markup."""
    return close_open_fence(partial.rstrip()) + "\n\n" + STOPPED_NOTE
