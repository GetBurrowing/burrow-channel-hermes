"""steps.step_line: the one-line plain-text tool step."""

import pytest

from hermes_burrow_channel.steps import (
    MAX_LINE,
    STOPPED_NOTE,
    balance_backticks,
    close_open_fence,
    hide_partial_fence,
    last_progress_entry,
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


# ── picking the step from Hermes's progress block (stage 4) ───────────────


def test_a_terminal_entry_is_its_header_and_first_command_line():
    block = "💻 terminal\n```\necho first-step\n```"
    assert last_progress_entry(block) == ("💻 terminal: echo first-step", "💻 terminal")


def test_the_last_entry_wins_and_a_fence_is_never_the_step():
    block = "📖 Reading notes-one.txt\n💻 terminal\n```\nls -la\n```"
    entry, _ = last_progress_entry(block)
    assert entry == "💻 terminal: ls -la"
    assert step_line(entry) == "💻 terminal: ls -la"


def test_a_header_less_terminal_block_borrows_the_earlier_header():
    block = "💻 terminal\n```\necho one\n```\n```\necho two\n```"
    assert last_progress_entry(block)[0] == "💻 terminal: echo two"


def test_a_header_less_block_uses_the_header_carried_from_an_earlier_frame():
    assert last_progress_entry("```\necho two\n```", "💻 terminal")[0] == ("💻 terminal: echo two")
    # With no header known anywhere, the command alone (never the fence).
    assert last_progress_entry("```\necho two\n```")[0] == "echo two"


def test_a_block_with_no_command_shows_the_header_alone():
    assert last_progress_entry("💻 terminal\n```\n\n```")[0] == "💻 terminal"


def test_the_dedup_counter_after_a_closing_fence_is_kept():
    block = "💻 terminal\n```\nmake\n``` (×2)"
    assert last_progress_entry(block)[0] == "💻 terminal: make (×2)"


def test_a_cursor_after_the_closing_fence_is_not_shown():
    assert last_progress_entry("💻 terminal\n```\nmake\n``` ▉")[0] == "💻 terminal: make"


def test_a_multi_line_command_shows_its_first_line_only():
    block = "💻 terminal\n```\nset -e\nmake test\n```"
    out = step_line(last_progress_entry(block)[0])
    assert out == "💻 terminal: set -e"


def test_one_line_entries_are_unchanged():
    assert last_progress_entry("📖 Reading a.txt\n📖 Reading b.txt")[0] == "📖 Reading b.txt"
    assert last_progress_entry("")[0] == ""


# ── a cut never leaves a dangling backtick (stage 4) ──────────────────────


def test_a_cut_that_drops_a_closing_backtick_drops_the_opener_too():
    raw = "✅ Background task finished — `sh /tmp/rv7ae3-files-y4pw9je2/fake-job.sh` (5s)"
    out = step_line(raw)
    assert out.count("`") % 2 == 0, out
    assert "`" not in out
    assert out.startswith("✅ Background task finished — sh ")
    assert len(out) <= MAX_LINE


def test_a_balanced_span_keeps_its_markers():
    assert step_line("💻 ran `ls` fine") == "💻 ran `ls` fine"
    long = "x " * 40 + "`y`"
    assert balance_backticks("a `b` c `d…") == "a `b` c d…"
    assert step_line(long).count("`") % 2 == 0


def test_double_backtick_spans_pair_by_run_length():
    assert balance_backticks("`` a`b `` and ``c…") == "`` a`b `` and c…"


# ── a fence still arriving is not shown as a stray "``" (stage 4) ─────────


def test_a_partial_fence_line_at_the_end_is_hidden_while_streaming():
    assert hide_partial_fence("ValueError: no\n``") == "ValueError: no"
    assert hide_partial_fence("ValueError: no\n`") == "ValueError: no"
    assert hide_partial_fence("x\n~~") == "x"
    assert hide_partial_fence("x\n```") == "x\n```"
    assert hide_partial_fence("use `code` here") == "use `code` here"
