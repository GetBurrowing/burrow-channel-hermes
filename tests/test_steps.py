"""steps.step_line: the one-line plain-text tool step."""

import pytest

from hermes_burrow_channel.steps import (
    MAX_LINE,
    STOPPED_NOTE,
    close_open_fence,
    step_line,
    stopped_message,
)


def test_hermes_words_and_emoji_are_kept():
    assert step_line("📖 Reading notes-one.txt") == "📖 Reading notes-one.txt"


def test_a_31_char_token_is_cut_to_29_plus_ellipsis():
    token = "a" * 31
    assert step_line(f"💻 terminal {token} done") == f"💻 terminal {'a' * 29}… done"


def test_a_30_char_token_is_kept_whole():
    token = "b" * 30
    assert step_line(f"read {token}") == f"read {token}"


def test_a_61_char_line_is_capped_at_60_ending_in_ellipsis():
    line = "word " * 12 + "x"  # 61 characters, no long token
    assert len(line) == 61
    out = step_line(line)
    assert len(out) == MAX_LINE == 60
    assert out.endswith("…")
    assert out[:-1] == line[:59].strip()


def test_a_60_char_line_is_kept():
    line = "c" * 20 + " " + "d" * 20 + " " + "e" * 18
    assert len(line) == 60
    assert step_line(line) == line


def test_both_ends_are_trimmed():
    assert step_line("   📚 Reading skill brand-check   ") == "📚 Reading skill brand-check"


def test_a_traceback_keeps_only_its_first_line():
    raw = (
        "❌ terminal failed\n"
        "Traceback (most recent call last):\n"
        '  File "/srv/app/main.py", line 3, in <module>\n'
        "ValueError: boom"
    )
    assert step_line(raw) == "❌ terminal failed"


@pytest.mark.parametrize("raw", ["", "   ", "\n", "\n\nsecond line only after blanks"])
def test_nothing_left_is_none(raw):
    assert step_line(raw) is None


def test_plain_text_no_markers_no_escapes():
    raw = "_x_ *y* `z` [a] <b> \\c"
    assert step_line(raw) == raw


def test_long_token_cut_happens_before_the_line_cap():
    raw = "📝 " + "p" * 80
    out = step_line(raw)
    assert out == "📝 " + "p" * 29 + "…"
    assert "\n" not in out and len(out) <= MAX_LINE


# ── stopped half-answers (stage 2) ───────────────────────────────────────


@pytest.mark.parametrize(
    ("partial", "closer"),
    [
        ("Intro\n\n```python\ndef f():\n    return 1", "```"),
        ("Intro\n\n~~~\nsome text", "~~~"),
        ("Intro\n\n````md\n```\ninner fence\n```\nstill open", "````"),
        ("Intro\n\n~~~~~\nx\n~~~\ny", "~~~~~"),
    ],
)
def test_an_open_fence_is_closed_with_its_own_marker(partial, closer):
    out = stopped_message(partial)
    body, note = out.rsplit("\n\n", 1)
    assert note == STOPPED_NOTE
    assert body == partial + "\n" + closer


def test_a_closed_fence_gets_no_extra_closer():
    partial = "Intro\n```\ncode\n```\nAfter the block"
    assert stopped_message(partial) == partial + "\n\n" + STOPPED_NOTE


def test_a_shorter_or_other_marker_does_not_close():
    assert close_open_fence("````\nx\n```") == "````\nx\n```\n````"
    assert close_open_fence("```\nx\n~~~") == "```\nx\n~~~\n```"
    assert close_open_fence("```\nx\n``` trailing") == "```\nx\n``` trailing\n```"


def test_inline_triple_backticks_are_not_a_fence():
    assert close_open_fence("use ```x``` here") == "use ```x``` here"
