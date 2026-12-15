"""Hermes's background-task notices, reshaped for Burrow.

Hermes's process watcher (``_send_watcher_message``, gateway/run_notifications.py
on both pinned trees) posts a notice when a background command finishes, fails
or is still running. The adapter calls ``reshape`` only for a send whose CALLER
is that watcher, never because of what the text says, so a model answer that
reads like a notice is never touched.

The shape is read with Hermes's OWN wording: the literals of hermes-agent
fdec926e (gateway/run.py ``_format_concise_process_notification``,
gateway/run_notifications.py ``_format_process_running_message``), plus the
strings Hermes's i18n ``t()`` returns for the same keys on Hermes 1.0
(locales/<lang>.yaml ``gateway.background.*``), whichever exist.

- finished / still running: a temporary bubble holding the first line, through
  the step-line rules (plain text).
- failed: ONE persisted message of two lines, Hermes's first line (without its
  trailing "Last output:" lead-in, the command re-trimmed inside its code span)
  and Hermes's closing ask. The output tail and any traceback are dropped; the
  agent still holds the full log.
- anything else: not recognised; the caller posts it unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

from .steps import step_line

# Hermes's wording at hermes-agent fdec926e, where the strings are literals.
FDEC_WORDING = {
    "finished": "✅ Background task finished",
    "failed": "❌ Background task failed",
    "running": "⏳ Background task still running",
    "last_output": ". Last output:",
    "rerun_hint": "Ask me to rerun it or show the full log.",
}
# Hermes 1.0's i18n keys for the same strings (agent.i18n ``t``).
I18N_KEYS = {
    "finished": "gateway.background.task_finished",
    "failed": "gateway.background.task_failed",
    "running": "gateway.background.still_running",
    "last_output": "gateway.background.last_output",
    "rerun_hint": "gateway.background.rerun_hint",
}
# How Hermes puts the command after the status (both pinned trees).
COMMAND_OPENER = " — `"


@dataclass(frozen=True)
class Notice:
    """What to do with one watcher send. ``kind`` is "temporary" (show
    ``text`` in a bubble for a while), "failure" (persist ``text``) or None
    (not recognised: ``reason`` names the missing piece, never the text)."""

    kind: str | None
    text: str = ""
    reason: str = ""


def _hermes_t():
    try:
        from agent.i18n import t
    except Exception:  # noqa: BLE001 - a Hermes without i18n uses literals
        return None
    return t


def wording() -> dict[str, set[str]]:
    """Every wording Hermes may use for each piece: the fdec literals, plus
    what Hermes's ``t()`` gives for the 1.0 keys when it knows them (a miss
    returns the bare key, which is ignored)."""
    words = {piece: {text} for piece, text in FDEC_WORDING.items()}
    t = _hermes_t()
    if t is None:
        return words
    for piece, key in I18N_KEYS.items():
        try:
            value = t(key)
        except Exception:  # noqa: BLE001 - a broken catalog leaves the literals
            continue
        if not isinstance(value, str) or not value.strip() or value == key:
            continue
        if piece == "last_output":
            # ". Last output:\n```\n{tail}\n```": the lead-in is its first line.
            value = value.split("\n", 1)[0]
        words[piece].add(value.strip("\n"))
    return words


def _starts(line: str, prefixes: set[str]) -> str | None:
    for prefix in sorted(prefixes, key=len, reverse=True):
        if line.startswith(prefix):
            return prefix
    return None


def short_command_span(command: str) -> str | None:
    """``command`` re-trimmed by the step-line rules (first line, tokens over
    30 characters cut to 29 plus "…", at most 60 characters) and put in an
    inline code span, cut BEFORE the closing backtick. A command holding a
    backtick gets a double-backtick span with padding spaces. None when
    nothing is left."""
    short = step_line(command, balance=False)
    if short is None:
        return None
    if "`" in short:
        return f"`` {short} ``"
    return f"`{short}`"


def _failure_first_line(line: str, prefix: str, lead_ins: set[str]) -> str:
    for lead in sorted(lead_ins, key=len, reverse=True):
        if line.endswith(lead):
            line = line[: -len(lead)]
            break
    line = line.rstrip()
    rest = line[len(prefix) :]
    if not rest.startswith(COMMAND_OPENER):
        return line  # no separable command: plain text as Hermes wrote it
    body = rest[len(COMMAND_OPENER) :]
    close = body.rfind("`")  # Hermes's details "(12s, exit 1)" hold no backtick
    if close <= 0:
        return line
    span = short_command_span(body[:close])
    if span is None:
        return line
    return prefix + " — " + span + body[close + 1 :]


def reshape(text: str, words: dict[str, set[str]] | None = None) -> Notice:
    """How a watcher send is shown (see the module docstring)."""
    if not isinstance(text, str) or not text.strip():
        return Notice(None, reason="empty notice")
    words = words if words is not None else wording()
    lines = text.split("\n")
    first = lines[0]
    if _starts(first, words["finished"]) or _starts(first, words["running"]):
        line = step_line(first)
        if line is None:
            return Notice(None, reason="empty first line")
        return Notice("temporary", line)
    prefix = _starts(first, words["failed"])
    if prefix is None:
        return Notice(None, reason="first line is not a finished, failed or running status")
    # The closing ask sits on the last line (concise: after the output tail) or
    # straight after the first line (the raw-output modes put the output below).
    hints = words["rerun_hint"]
    tail = [ln.strip() for ln in lines[1:]]
    hint = next((h for h in (tail[-1:] + tail[:1]) if h in hints), None) if tail else None
    if hint is None:
        return Notice(None, reason="failed notice without Hermes's closing ask")
    return Notice("failure", _failure_first_line(first, prefix, words["last_output"]) + "\n" + hint)
