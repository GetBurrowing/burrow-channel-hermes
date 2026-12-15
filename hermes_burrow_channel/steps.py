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


def step_line(raw: str, *, balance: bool = True) -> str | None:
    """``raw`` as one step line, or None when nothing is left (the caller then
    keeps the previous step).

    In this order: the first line only; any token over 30 characters cut to 29
    plus "…"; the line capped at 60 characters ending "…"; both ends trimmed.
    A traceback, a path dump or a multi-line command keeps only its first line.
    With ``balance`` (the default), a backtick run the cut left unmatched is
    dropped (``balance_backticks``); text that goes INSIDE a code span passes
    False, because a backtick there is literal.
    """
    if not isinstance(raw, str):
        return None
    lines = raw.splitlines()
    line = lines[0] if lines else ""
    cut = _LONG_TOKEN.sub(lambda m: m.group(0)[: MAX_TOKEN - 1] + ELLIPSIS, line)
    if len(cut) > MAX_LINE:
        cut = cut[: MAX_LINE - 1] + ELLIPSIS
    if balance and cut != line:
        cut = balance_backticks(cut)
    line = cut.strip()
    return line or None


_BACKTICK_RUN = re.compile(r"`+")


def balance_backticks(line: str) -> str:
    """``line`` without the backtick runs a cut left unmatched.

    A cut can drop a code span's closing backtick, and the plain-text bubble
    would then show a dangling one. Runs pair as in markdown: a run is closed
    by the next run of the same length. A run with no partner is removed; a
    matched span keeps its markers.
    """
    runs = [(m.start(), m.end()) for m in _BACKTICK_RUN.finditer(line)]
    unmatched: list[tuple[int, int]] = []
    i = 0
    while i < len(runs):
        start, end = runs[i]
        partner = next(
            (j for j in range(i + 1, len(runs)) if runs[j][1] - runs[j][0] == end - start),
            None,
        )
        if partner is None:
            unmatched.append(runs[i])
            i += 1
        else:
            i = partner + 1
    for start, end in reversed(unmatched):
        line = line[:start] + line[end:]
    return line


# One line of a fenced block in Hermes's progress text: Hermes renders a
# terminal command as a fenced block when the adapter supports code blocks
# (``_progress_terminal_blocks``, both pinned trees), and its dedup counter
# can follow the closing fence ("``` (×2)").
_PROGRESS_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DEDUP = re.compile(r"\(×\d+\)")


def last_progress_entry(block: str, header: str | None = None) -> tuple[str, str | None]:
    """The last of Hermes's progress entries in ``block``, as ONE raw line,
    and the header a header-less block should use next time.

    Hermes joins its progress entries with newlines. Most are one line
    ("📖 Reading notes.txt"). A terminal entry is a header line, then the
    command in a fenced block ("💻 terminal", "```", "<cmd>", "```"); back-to-
    back terminal calls drop the repeated header. Such an entry is shown as
    "<header>: <first command line>": the header from the entry itself, else
    the nearest earlier one (in this block, else ``header``), else the command
    alone. A fence line or a blank line is never the step.
    """
    entries: list[tuple[str, str | None, str | None, str]] = []  # (kind, head, cmd, suffix)
    lines = block.split("\n") if isinstance(block, str) else []
    i = 0
    while i < len(lines):
        match = _PROGRESS_FENCE.match(lines[i])
        if match is None or (match.group(1)[0] == "`" and "`" in match.group(2)):
            if lines[i].strip():
                entries.append(("line", lines[i].strip(), None, ""))
            i += 1
            continue
        run, cmd, suffix, j = match.group(1), None, "", i + 1
        while j < len(lines):
            close = _PROGRESS_FENCE.match(lines[j])
            if close and close.group(1)[0] == run[0] and len(close.group(1)) >= len(run):
                tail = close.group(2).strip()
                suffix = tail if _DEDUP.fullmatch(tail) else ""
                break
            if cmd is None and lines[j].strip():
                cmd = lines[j].strip()
            j += 1
        if entries and entries[-1][0] == "line" and i > 0 and lines[i - 1].strip():
            # The line right above the fence is this entry's header.
            head = entries.pop()[1]
            header = head
        else:
            head = header
        entries.append(("block", head, cmd, suffix))
        i = j + 1
    if not entries:
        return "", header
    kind, head, cmd, suffix = entries[-1]
    if kind == "line":
        return head or "", header
    text = f"{head}: {cmd}" if head and cmd else (head or cmd or "")
    if suffix and text:
        text = f"{text} {suffix}"
    return text, header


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


# A trailing line that is only the start of a fence still arriving ("`" or
# "``"; tildes likewise).
_PARTIAL_FENCE_TAIL = re.compile(r"\n {0,3}(`{1,2}|~{1,2})\Z")


def hide_partial_fence(text: str) -> str:
    """While an answer streams, ``text`` without a last line that is only the
    first one or two characters of a fence. Shown as is, with a display-only
    fence close after it, the bubble would briefly read a stray "``" line."""
    match = _PARTIAL_FENCE_TAIL.search(text)
    return text[: match.start()] if match else text
