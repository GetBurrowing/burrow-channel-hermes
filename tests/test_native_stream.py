"""The native step lane of BurrowAdapter, frame by frame, against the fake core.

Each frame is sent the way Hermes sends it: from a function whose ``self`` is
a GatewayStreamConsumer (Hermes's real class; its state set by hand here), so
``send_stream_frame`` reads that consumer's booleans exactly as it does under
the real gateway. tests/test_gateway_progress_in_loop.py drives the same lane
with Hermes's real GatewayRunner. The drift guards at the end pin the private
Hermes internals the classification reads, on whichever Hermes tree
HERMES_AGENT_SRC names.
"""

import asyncio
import inspect
import logging
from types import SimpleNamespace

import pytest
from conftest import FAST, hermes_function, hermes_turn_end
from gateway.config import PlatformConfig
from gateway.stream_consumer import GatewayStreamConsumer, StreamConsumerConfig
from test_adapter import hermes_env, settle  # noqa: F401 - hermes_env is an autouse fixture

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.adapter import FRAME_PROGRESS_SEPARATOR, PROGRESS_SENDERS

CHAT = "sp-1"
CURSOR = " ▉"
ANSWER_ID = "0b9e4bfc-1111-4222-8333-444455556666"


def consumer(lines=(), accumulated=""):
    c = object.__new__(GatewayStreamConsumer)
    c._tool_progress_lines = list(lines)
    c._accumulated = accumulated
    c.cfg = SimpleNamespace(cursor=CURSOR)
    return c


async def frame(self, adapter, text, *, finalize=False, turn="turn-1", chat=CHAT):
    """``self`` is the consumer, as in Hermes's ``_send_frame``."""
    return await adapter.send_stream_frame(
        text, finalize=finalize, chat_id=chat, reply_to=None, turn_id=turn
    )


async def plain(adapter, text, turn="turn-1"):
    """A frame with no consumer on the stack."""
    return await adapter.send_stream_frame(text, chat_id=CHAT, reply_to=None, turn_id=turn)


def chunks(server):
    return [f[4] for _, f in server.events("reply_chunk")]


def replies(server):
    return [f[4]["content"] for _, f in server.events("reply")]


@pytest.fixture
async def live(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    adapter = adapter_mod.BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": server.url, **FAST})
    )

    async def capture(_event):
        pass

    adapter.handle_message = capture
    assert await adapter.connect() is True
    try:
        yield adapter
    finally:
        await adapter.disconnect()


@pytest.fixture(autouse=True)
def fresh_warning(monkeypatch):
    monkeypatch.setattr(adapter_mod, "_FALLBACK_WARNED", False)
    monkeypatch.setattr(adapter_mod, "_SIGNAL_WARNED", set())


@pytest.fixture(autouse=True)
def short_grace(monkeypatch):
    monkeypatch.setattr(adapter_mod, "TURN_END_GRACE_S", 0.05)


async def turn_end(adapter, chat=CHAT):
    await hermes_turn_end(adapter, chat)
    await settle()


async def final_send(adapter, text, chat=CHAT):
    """Hermes's final-response delivery (``_send_final_text``)."""
    send = hermes_function(
        "gateway.platforms.base",
        "async def _send_final_text(adapter, chat_id, text):\n"
        "    return await adapter.send(chat_id, text)\n",
        "_send_final_text",
    )
    result = await send(adapter, chat, text)
    await settle()
    return result


def test_the_adapter_declares_the_native_lane():
    assert adapter_mod.BurrowAdapter.SUPPORTS_NATIVE_STREAMING is True
    a = object.__new__(adapter_mod.BurrowAdapter)
    assert a.supports_native_streaming(chat_type="dm", metadata=None) is True
    assert a.supports_native_streaming() is True


async def test_the_seed_frame_sends_nothing(live, server):
    assert await frame(consumer(), live, "") is True
    await settle()
    assert chunks(server) == [] and replies(server) == []


async def test_a_step_is_one_line_and_the_next_replaces_it(live, server):
    c = consumer(["📖 Reading notes-one.txt"])
    assert await frame(c, live, "📖 Reading notes-one.txt" + CURSOR) is True
    c._tool_progress_lines.append("📖 Reading notes-two.txt")
    await frame(c, live, "📖 Reading notes-one.txt\n📖 Reading notes-two.txt" + CURSOR)
    await settle()
    got = chunks(server)
    assert [g["text"] for g in got] == ["📖 Reading notes-one.txt", "📖 Reading notes-two.txt"]
    assert len({g["chunk_id"] for g in got}) == 1
    assert not any(g["done"] for g in got)
    assert replies(server) == []


async def test_the_shown_step_comes_from_the_frame_not_the_raw_list(live, server):
    # Hermes 1.0 redacts the progress part of the frame for egress; the raw
    # list it keeps is not redacted. The bubble shows only what the frame says.
    c = consumer(["💻 terminal: export TOKEN=sk-raw-secret"])
    await frame(c, live, "💻 terminal: export TOKEN=***" + CURSOR)
    await settle()
    assert [g["text"] for g in chunks(server)] == ["💻 terminal: export TOKEN=***"]


async def test_a_step_is_trimmed_to_the_step_rules(live, server):
    long = "💻 terminal: " + "x" * 50 + " and more words to pass sixty characters"
    await frame(consumer([long]), live, long + CURSOR)
    await settle()
    (got,) = chunks(server)
    cut = "💻 terminal: " + "x" * 29 + "… and more words to pass sixty characters"
    assert got["text"] == cut[:59] + "…" and len(got["text"]) == 60


async def test_answer_text_replaces_the_step_and_steps_never_return(live, server):
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt" + CURSOR)
    # Answer text arrives: Hermes clears the progress lines.
    c._tool_progress_lines.clear()
    c._accumulated = "Here is the answer"
    await frame(c, live, "Here is the answer" + CURSOR)
    # Text -> tool (S3m): a progress line after answer text is never shown.
    c._tool_progress_lines.append("📖 Reading b.txt")
    text = "Here is the answer" + FRAME_PROGRESS_SEPARATOR + "📖 Reading b.txt" + CURSOR
    await frame(c, live, text)
    c._accumulated = "Here is the answer, continued"
    await frame(c, live, "Here is the answer, continued" + FRAME_PROGRESS_SEPARATOR + "x")
    await settle()
    texts = [g["text"] for g in chunks(server)]
    assert texts == ["📖 Reading a.txt", "Here is the answer", "Here is the answer, continued"]
    assert len({g["chunk_id"] for g in chunks(server)}) == 1


async def test_an_answer_containing_the_separator_is_shown_whole(live, server):
    answer = "Part one\n\n---\nPart two, after a rule, over sixty characters long in total."
    await frame(consumer([], answer), live, answer + CURSOR)
    await settle()
    assert [g["text"] for g in chunks(server)] == [answer]


async def test_finalize_with_answer_persists_first_then_done(live, server):
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt" + CURSOR)
    await settle()
    c._tool_progress_lines.clear()
    c._accumulated = "Final answer.\nSecond line."
    assert await frame(c, live, "Final answer.\nSecond line.", finalize=True) is True
    await settle()
    # Held until the turn ends: only then is it known not to be a stopped half.
    assert replies(server) == []
    await turn_end(live)
    assert replies(server) == ["Final answer.\nSecond line."]
    order = [f[3] for _, f in server.frames if f[3] in ("reply", "reply_chunk")]
    assert order[-2:] == ["reply", "reply_chunk"]
    last = chunks(server)[-1]
    assert last["done"] is True and last["chunk_id"] == chunks(server)[0]["chunk_id"]


async def test_frames_after_the_answer_landed_are_dropped(live, server):
    c = consumer([], "Answer.")
    await frame(c, live, "Answer." + CURSOR)
    await frame(c, live, "Answer.", finalize=True)
    await turn_end(live)
    before = (list(chunks(server)), list(replies(server)))
    assert before[1] == ["Answer."]
    c._tool_progress_lines.append("📖 Reading late.txt")
    assert await frame(c, live, "Answer." + FRAME_PROGRESS_SEPARATOR + "📖 late") is True
    assert await frame(c, live, "Answer.", finalize=True) is True
    await settle()
    assert (chunks(server), replies(server)) == before


async def test_a_step_only_finalize_closes_the_bubble_and_persists_nothing(live, server):
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt" + CURSOR)
    c._tool_progress_lines.clear()
    # Hermes's placeholder for a stream with no text.
    assert await frame(c, live, "✅", finalize=True) is True
    await settle()
    assert replies(server) == []
    got = chunks(server)
    assert got[-1]["done"] is True and len({g["chunk_id"] for g in got}) == 1
    # A later frame in the same turn opens a fresh bubble (the turn goes on).
    c._accumulated = "Late answer"
    await frame(c, live, "Late answer" + CURSOR)
    await settle()
    assert chunks(server)[-1]["chunk_id"] != got[0]["chunk_id"]


async def test_a_placeholder_finalize_with_nothing_shown_sends_nothing(live, server):
    c = consumer()
    await frame(c, live, "")
    assert await frame(c, live, "✅", finalize=True) is True
    await settle()
    assert chunks(server) == [] and replies(server) == []


async def test_without_a_consumer_a_frame_is_answer_and_warns_once(live, server, caplog):
    caplog.set_level(logging.WARNING)
    assert await plain(live, "📖 Reading looks like a step") is True
    assert await plain(live, "📖 Reading looks like a step, more") is True
    await settle()
    # Fail safe: answer text, never a step, never persisted before finalize.
    assert [g["text"] for g in chunks(server)] == [
        "📖 Reading looks like a step",
        "📖 Reading looks like a step, more",
    ]
    assert replies(server) == []
    warnings = [r for r in caplog.records if "could not read Hermes's stream state" in r.message]
    assert len(warnings) == 1
    assert "stream consumer not found" in warnings[0].message
    # Never the frame text.
    assert "looks like a step" not in warnings[0].message


@pytest.mark.parametrize("missing", ["_tool_progress_lines", "_accumulated", "cfg"])
async def test_a_consumer_missing_a_field_falls_back_and_names_it(live, server, caplog, missing):
    caplog.set_level(logging.WARNING)
    c = consumer(["📖 Reading a.txt"], "")
    delattr(c, missing)
    await frame(c, live, "📖 Reading a.txt")
    await frame(c, live, "📖 Reading a.txt, again")
    await settle()
    warnings = [r for r in caplog.records if "could not read Hermes's stream state" in r.message]
    assert len(warnings) == 1
    assert missing in warnings[0].message
    # Taken as answer text: shown whole, nothing persisted yet.
    assert chunks(server)[-1]["text"] == "📖 Reading a.txt, again"
    assert replies(server) == []


# ── progress that reached send before the native stream started ──────────


def _progress_sender():
    """A function named like Hermes's progress-queue sender, in a gateway
    module namespace, as in gateway/run_turn_runner.py (fdec) and
    gateway/run_turn_progress.py (1.0)."""
    ns = {"__name__": "gateway.run_turn_progress"}
    exec(
        "async def _send_progress_text(adapter, chat_id, text):\n"
        "    return await adapter.send(chat_id=chat_id, content=text, reply_to=None,"
        " metadata=None)\n",
        ns,
    )
    return ns["_send_progress_text"]


async def test_an_early_progress_send_is_a_step_and_the_stream_adopts_it(live, server):
    send_progress = _progress_sender()
    result = await send_progress(live, CHAT, "📖 Reading notes-one.txt")
    assert result.success and result.message_id is None
    await settle()
    assert replies(server) == []
    (early,) = chunks(server)
    assert early["text"] == "📖 Reading notes-one.txt" and early["done"] is False
    # The turn's native stream starts: same bubble.
    c = consumer()
    await frame(c, live, "")
    c._tool_progress_lines.append("📖 Reading notes-two.txt")
    await frame(c, live, "📖 Reading notes-two.txt" + CURSOR)
    c._tool_progress_lines.clear()
    c._accumulated = "Answer."
    await frame(c, live, "Answer.", finalize=True)
    await turn_end(live)
    assert {g["chunk_id"] for g in chunks(server)} == {early["chunk_id"]}
    assert chunks(server)[-1]["done"] is True
    assert replies(server) == ["Answer."]


async def test_an_early_step_is_closed_by_the_next_real_message(live, server):
    await _progress_sender()(live, CHAT, "📖 Reading notes-one.txt")
    await live.send(CHAT, "The answer, sent plainly.")
    await settle()
    assert replies(server) == ["The answer, sent plainly."]
    (opened, closed) = chunks(server)
    assert opened["chunk_id"] == closed["chunk_id"] and closed["done"] is True


async def test_a_send_from_elsewhere_with_the_same_text_still_persists(live, server):
    # Caller identity, never text: an answer that looks like progress persists.
    await live.send(CHAT, "📖 Reading notes-one.txt")
    await settle()
    assert replies(server) == ["📖 Reading notes-one.txt"] and chunks(server) == []


async def test_an_approval_confirmation_still_persists(live, server):
    # gateway/slash_commands.py _deliver_approval_confirmation, taken on a
    # native adapter: a plain send with control-lane metadata.
    await live.send(
        CHAT,
        "Approved. Continuing.",
        reply_to=ANSWER_ID,
        metadata={"is_approval_prompt": True, "force_proactive_send": True},
    )
    await settle()
    assert replies(server) == ["Approved. Continuing."]


# ── turn end: stopped half-answers and orphaned bubbles (stage 2) ────────

FENCED_PARTIAL = "Here is the start.\n\n```python\ndef f():\n    return 1\n"


async def stream_partial(adapter, partial=FENCED_PARTIAL, turn="turn-1"):
    """Answer text streamed as Hermes shows it: cursor, then its display
    fence close."""
    from gateway.stream_consumer_fences import ensure_closed_code_fences

    c = consumer([], partial)
    await frame(c, adapter, ensure_closed_code_fences(partial + CURSOR), turn=turn)
    await settle()
    return c


async def test_the_cursor_is_stripped_before_hermess_display_fence_close(live, server):
    await stream_partial(live)
    (shown,) = chunks(server)
    assert CURSOR.strip() not in shown["text"]
    assert shown["text"] == FENCED_PARTIAL.rstrip("\n") + "\n```"


async def test_a_closing_fence_still_arriving_shows_no_stray_backticks(live, server):
    partial = "Traceback:\n\n```\nValueError: no\n``"
    await stream_partial(live, partial)
    (shown,) = chunks(server)
    assert "``" not in shown["text"].split("\n")[:-1], shown["text"]
    assert shown["text"] == "Traceback:\n\n```\nValueError: no\n```"


async def test_a_held_final_posts_at_the_cap_without_any_turn_end(live, server, monkeypatch):
    monkeypatch.setattr(adapter_mod, "FINAL_HOLD_CAP_S", 0.1)
    c = consumer([], "Answer.")
    await frame(c, live, "Answer.", finalize=True)
    await settle()
    assert replies(server) == []
    await asyncio.sleep(0.3)
    await settle()
    assert replies(server) == ["Answer."] and chunks(server)[-1]["done"] is True


async def test_a_stopped_turn_posts_the_half_answer_with_the_note(live, server):
    await stream_partial(live)
    await turn_end(live)
    (row,) = replies(server)
    assert row == (
        "Here is the start.\n\n```python\ndef f():\n    return 1\n```\n\n"
        "_Stopped before finishing._"
    )
    assert chunks(server)[-1]["done"] is True


async def test_a_stopped_turn_with_no_answer_only_closes_the_bubble(live, server):
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt" + CURSOR)
    await turn_end(live)
    assert replies(server) == []
    opened, closed = chunks(server)
    assert closed["done"] is True and closed["chunk_id"] == opened["chunk_id"]


async def test_a_stop_typing_from_elsewhere_is_not_a_turn_end(live, server):
    await stream_partial(live)
    await live.stop_typing(CHAT)
    await asyncio.sleep(adapter_mod.TURN_END_GRACE_S + 0.1)
    await settle()
    assert replies(server) == [] and not any(g["done"] for g in chunks(server))


async def test_a_frame_after_the_turn_end_keeps_the_stream_going(live, server):
    c = await stream_partial(live, "Part one")
    stop = asyncio.ensure_future(turn_end(live))
    await asyncio.sleep(0)
    c._accumulated = "Part one, part two"
    await frame(c, live, "Part one, part two" + CURSOR)
    await stop
    assert replies(server) == []
    assert chunks(server)[-1] == {**chunks(server)[-1], "text": "Part one, part two"}


async def test_hermess_fallback_final_repeating_the_answer_is_one_row(live, server):
    c = consumer([], "The whole answer.")
    await frame(c, live, "The whole answer." + CURSOR)
    await frame(c, live, "The whole answer.", finalize=True)
    await final_send(live, "The whole answer.")
    await turn_end(live)
    assert replies(server) == ["The whole answer."]
    assert chunks(server)[-1]["done"] is True


async def test_a_full_final_after_native_failed_is_one_row_without_note(live, server):
    await stream_partial(live, "The whole answer begins")
    await final_send(live, "The whole answer begins, and ends here.")
    await turn_end(live)
    assert replies(server) == ["The whole answer begins, and ends here."]
    assert chunks(server)[-1]["done"] is True


async def test_hermess_error_final_after_a_sealed_partial_splits_with_the_note(live, server):
    from gateway.stream_consumer_fences import ensure_closed_code_fences

    c = await stream_partial(live)
    sealed = ensure_closed_code_fences(FENCED_PARTIAL.rstrip())
    await frame(c, live, sealed, finalize=True)
    await final_send(live, FENCED_PARTIAL.rstrip() + "\n\nThe model provider refused the request.")
    await turn_end(live)
    assert replies(server) == [
        "Here is the start.\n\n```python\ndef f():\n    return 1\n```\n\n"
        "_Stopped before finishing._",
        "The model provider refused the request.",
    ]
    assert chunks(server)[-1]["done"] is True


async def test_an_unrelated_final_stops_the_open_answer_first(live, server):
    await stream_partial(live, "A half answer")
    await final_send(live, "Something went wrong.")
    assert replies(server) == [
        "A half answer\n\n_Stopped before finishing._",
        "Something went wrong.",
    ]


async def test_a_repeat_of_an_answer_already_posted_is_not_posted_again(live, server):
    c = consumer([], "Answer.")
    await frame(c, live, "Answer.", finalize=True)
    await turn_end(live)
    result = await final_send(live, "Answer.")
    assert result.success and replies(server) == ["Answer."]


# ── a status line never overtakes the answer (stage 4) ───────────────────


async def status_send(adapter, text, chat=CHAT):
    """A non-final plain send, as Hermes's status line
    (``_send_or_update_status_coro`` falls back to ``adapter.send``)."""
    result = await adapter.send(chat, text)
    await settle()
    return result


async def test_a_status_before_hermes_seals_a_stopped_partial_posts_after_it(live, server):
    from gateway.stream_consumer_fences import ensure_closed_code_fences

    c = await stream_partial(live)
    result = await status_send(live, "❌ the provider refused the request")
    assert result.success and replies(server) == []
    sealed = ensure_closed_code_fences(FENCED_PARTIAL.rstrip())
    await frame(c, live, sealed, finalize=True)
    await final_send(live, FENCED_PARTIAL.rstrip() + "\n\nThe model provider refused the request.")
    await turn_end(live)
    assert replies(server) == [
        "Here is the start.\n\n```python\ndef f():\n    return 1\n```\n\n"
        "_Stopped before finishing._",
        "❌ the provider refused the request",
        "The model provider refused the request.",
    ]


async def test_a_status_after_a_held_final_posts_after_the_answer(live, server):
    c = consumer([], "The whole answer.")
    await frame(c, live, "The whole answer.", finalize=True)
    await status_send(live, "⚠️ a status line")
    assert replies(server) == []
    await turn_end(live)
    assert replies(server) == ["The whole answer.", "⚠️ a status line"]


async def test_a_status_during_a_live_answer_posts_on_the_next_frame_and_ends_nothing(live, server):
    c = await stream_partial(live, "Part one")
    await status_send(live, "⚠️ a status line")
    assert replies(server) == []
    c._accumulated = "Part one, part two"
    await frame(c, live, "Part one, part two" + CURSOR)
    await settle()
    assert replies(server) == ["⚠️ a status line"]
    # The stream goes on: no done:true, and its answer still lands once.
    assert not any(g["done"] for g in chunks(server))
    await frame(c, live, "Part one, part two", finalize=True)
    await turn_end(live)
    assert replies(server) == ["⚠️ a status line", "Part one, part two"]


async def test_a_status_during_a_quiet_live_answer_posts_after_the_hold(live, server, monkeypatch):
    monkeypatch.setattr(adapter_mod, "STATUS_HOLD_S", 0.1)
    await stream_partial(live, "Part one")
    await status_send(live, "⚠️ a status line")
    assert replies(server) == []
    await asyncio.sleep(0.3)
    await settle()
    assert replies(server) == ["⚠️ a status line"]
    assert not any(g["done"] for g in chunks(server))


async def test_a_new_turn_ends_the_previous_stream(live, server):
    await stream_partial(live, "First turn, half", turn="turn-1")
    c2 = consumer(["📖 Reading b.txt"])
    await frame(c2, live, "📖 Reading b.txt" + CURSOR, turn="turn-2")
    await settle()
    assert replies(server) == ["First turn, half\n\n_Stopped before finishing._"]
    first = chunks(server)[0]["chunk_id"]
    assert any(g["chunk_id"] == first and g["done"] for g in chunks(server))


async def test_disconnect_closes_every_open_bubble_and_posts_a_held_answer(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    adapter = adapter_mod.BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": server.url, **FAST})
    )
    assert await adapter.connect() is True
    await frame(consumer(["📖 Reading a.txt"]), adapter, "📖 Reading a.txt", chat="sp-1")
    held = consumer([], "Held answer.")
    await frame(held, adapter, "Held answer.", finalize=True, chat="sp-2")
    await settle()
    await adapter.disconnect()
    assert replies(server) == ["Held answer."]
    done = {g["space_id"] for g in chunks(server) if g["done"]}
    assert done == {"sp-1", "sp-2"}


async def test_a_bubble_open_at_a_socket_drop_is_closed_after_the_rejoin(live, server):
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt" + CURSOR)
    await settle()
    (opened,) = chunks(server)
    await server.close_current()
    await server.wait_for(lambda: len(server.events("phx_join")) >= 2, timeout=3)
    await server.wait_for(
        lambda: any(f[4]["done"] for i, f in server.events("reply_chunk") if i == 1), timeout=3
    )
    closed = [f[4] for i, f in server.events("reply_chunk") if i == 1][0]
    assert closed["chunk_id"] == opened["chunk_id"] and closed["done"] is True
    # The turn goes on in a fresh bubble.
    c._tool_progress_lines.append("📖 Reading b.txt")
    await frame(c, live, "📖 Reading a.txt\n📖 Reading b.txt" + CURSOR)
    await settle()
    assert chunks(server)[-1]["chunk_id"] != opened["chunk_id"]


async def test_a_missing_turn_end_signal_warns_once_by_name(server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(
        adapter_mod, "_missing_turn_end_signals", lambda: ["GatewayRunner.some_signal"]
    )
    monkeypatch.setenv("SUITE_URL", server.url)
    for _ in range(2):
        adapter = adapter_mod.BurrowAdapter(
            PlatformConfig(enabled=True, extra={"url": server.url, **FAST})
        )
        assert await adapter.connect() is True
        await adapter.disconnect()
    warnings = [r for r in caplog.records if "GatewayRunner.some_signal" in r.message]
    assert len(warnings) == 1


# ── drift guards: the private Hermes internals the classification reads ──


# ── S3m: text -> tool -> text ─────────────────────────────────────────────

SEG1 = "Let me check one file first."
SEG2 = "Done: the file says alpha."


async def segment_break(self, adapter, text, *, turn="turn-1"):
    """The frame Hermes's ``_push_update`` sends for a segment break: ``self``
    is the consumer and its ``tick`` has ``got_segment_break`` set."""
    tick = SimpleNamespace(got_segment_break=True, got_done=False)  # noqa: F841 - read from the stack
    return await frame(self, adapter, text, turn=turn)


async def stream_text_tool_text(adapter, *, tick=True, progress=True, final=SEG2):
    """Hermes's frames for text -> tool -> text under streaming (measured on
    both pinned trees): cumulative interim frames, then a finalize frame with
    only the last segment."""
    c = consumer([], "Let me che")
    await frame(c, adapter, "Let me che" + CURSOR)
    c._accumulated = SEG1
    await frame(c, adapter, SEG1 + CURSOR)
    if tick:
        await segment_break(c, adapter, SEG1)
    if progress:
        c._tool_progress_lines.append("📖 Reading notes-one.txt")
        await frame(
            c, adapter, SEG1 + FRAME_PROGRESS_SEPARATOR + "📖 Reading notes-one.txt" + CURSOR
        )
        c._tool_progress_lines.clear()
    c._accumulated = SEG1 + "\n\n" + SEG2
    await frame(c, adapter, c._accumulated + CURSOR)
    c._accumulated = final
    await frame(c, adapter, final, finalize=True)


@pytest.mark.parametrize(
    ("tick", "progress"), [(True, True), (True, False), (False, True)], ids=["both", "tick", "step"]
)
async def test_earlier_segments_persist_as_their_own_rows_before_the_final(
    live, server, tick, progress
):
    await stream_text_tool_text(live, tick=tick, progress=progress)
    await turn_end(live)
    assert replies(server) == [SEG1, SEG2]
    assert chunks(server)[-1]["done"] is True


async def test_without_a_segment_break_signal_only_the_final_persists(live, server):
    """No tick and no progress after the answer: nothing says a segment ended,
    so the finalize frame is the answer, as before (one row)."""
    await stream_text_tool_text(live, tick=False, progress=False)
    await turn_end(live)
    assert replies(server) == [SEG2]


async def test_a_final_carrying_the_full_text_does_not_repeat_the_earlier_segment(live, server):
    await stream_text_tool_text(live, final=SEG1 + "\n\n" + SEG2)
    await turn_end(live)
    assert replies(server) == [SEG1, SEG2]


async def test_a_turn_without_a_tool_persists_one_row(live, server):
    c = consumer([], "One answer.")
    await frame(c, live, "One answer." + CURSOR)
    c._accumulated = "One answer.\n\nSecond paragraph."
    await frame(c, live, c._accumulated + CURSOR)
    await frame(c, live, c._accumulated, finalize=True)
    await turn_end(live)
    assert replies(server) == ["One answer.\n\nSecond paragraph."]


async def test_a_turn_stopped_after_a_tool_posts_the_segment_then_the_half_with_the_note(
    live, server
):
    c = consumer([], SEG1)
    await frame(c, live, SEG1 + CURSOR)
    await segment_break(c, live, SEG1)
    c._accumulated = SEG1 + "\n\nDone: the fi"
    await frame(c, live, c._accumulated + CURSOR)
    await turn_end(live)
    assert replies(server) == [SEG1, "Done: the fi\n\n_Stopped before finishing._"]


async def test_hermess_fallback_final_after_a_tool_keeps_the_earlier_segment(live, server):
    """Hermes leaves the native lane and sends the last segment itself: the
    earlier segment still posts, once, ahead of it."""
    c = consumer([], SEG1)
    await frame(c, live, SEG1 + CURSOR)
    await segment_break(c, live, SEG1)
    c._accumulated = SEG1 + "\n\nDone: the"
    await frame(c, live, c._accumulated + CURSOR)
    await final_send(live, SEG2)
    assert replies(server) == [SEG1, SEG2]


def test_answer_rows_splits_cumulative_frames_into_segments():
    rows = adapter_mod.answer_rows
    assert rows([], "Only.") == ([], "Only.")
    assert rows([SEG1], SEG2) == ([SEG1], SEG2)
    assert rows(["A.", "A.\n\nB."], "C.") == (["A.", "B."], "C.")
    # A final that carries the full text: the earlier segment is cut off its head.
    assert rows(["A."], "A.\n\nC.") == (["A."], "C.")
    assert rows(["A.", "A.\n\nB."], "A.\n\nB.\n\nC.") == (["A.", "B."], "C.")
    # A final going on mid-line after a snapshot posts whole.
    assert rows(["Here is"], "Here is the answer.") == ([], "Here is the answer.")
    # A trailing tool boundary after the final segment: not posted twice.
    assert rows(["A.", "A.\n\nC."], "C.") == (["A."], "C.")
    # Nothing after the last snapshot: the segments are the rows.
    assert rows(["A."], "A.") == (["A."], "")
    # Step text is never part of a snapshot (cut at the separator before).
    assert all(FRAME_PROGRESS_SEPARATOR not in r for r in rows(["A."], "C.")[0])


def test_drift_segment_break_is_a_tick_flag_in_push_update():
    params = inspect.signature(GatewayStreamConsumer._push_update).parameters
    assert "tick" in params
    from gateway.stream_consumer import _Tick

    tick = _Tick()
    assert tick.got_segment_break is False and tick.got_done is False
    assert "got_segment_break" in inspect.getsource(GatewayStreamConsumer._push_update)


def test_drift_consumer_fields_exist_on_a_real_consumer():
    c = GatewayStreamConsumer(object(), CHAT, StreamConsumerConfig())
    assert isinstance(c._tool_progress_lines, list)
    assert isinstance(c._accumulated, str)
    assert isinstance(c.cfg.cursor, str) and c.cfg.cursor
    assert c.accepts_tool_progress is False  # native resolves in run()


def test_drift_frames_join_answer_and_progress_with_the_separator():
    c = GatewayStreamConsumer(object(), CHAT, StreamConsumerConfig())
    c._tool_progress_lines = ["📖 Reading a.txt", "📖 Reading b.txt"]
    params = inspect.signature(c._compose_frame_content).parameters
    if params:  # Hermes 1.0: the (redacted) text is passed in
        composed = c._compose_frame_content("answer")
        progress_only = c._compose_frame_content("")
    else:  # fdec926e: reads _accumulated
        c._accumulated = "answer"
        composed = c._compose_frame_content()
        c._accumulated = ""
        progress_only = c._compose_frame_content()
    assert composed == "answer" + FRAME_PROGRESS_SEPARATOR + "📖 Reading a.txt\n📖 Reading b.txt"
    assert progress_only == "📖 Reading a.txt\n📖 Reading b.txt"


def test_drift_hermes_calls_send_stream_frame_with_the_kwargs_we_take():
    from gateway.stream_consumer_transport import StreamTransportMixin

    for name in ("_send_frame", "_try_seed_frame"):
        src = inspect.getsource(getattr(StreamTransportMixin, name))
        assert "send_stream_frame(" in src
        for kw in ("chat_id=", "reply_to=", "turn_id="):
            assert kw in src, (name, kw)
    assert "finalize=" in inspect.getsource(StreamTransportMixin._send_frame)
    assert hasattr(StreamTransportMixin, "_resolve_native_streaming")


def test_drift_the_progress_sender_name_exists_in_hermes():
    import importlib

    found = []
    for module_name in ("gateway.run_turn_progress", "gateway.run_turn_runner"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        for obj in vars(module).values():
            if inspect.isclass(obj):
                found += [n for n in PROGRESS_SENDERS if n in vars(obj)]
    assert found, "Hermes's progress-queue sender was renamed"


def test_drift_approval_confirmation_on_a_native_adapter_is_a_plain_send():
    from gateway.slash_commands import GatewaySlashCommandsMixin

    src = inspect.getsource(GatewaySlashCommandsMixin._deliver_approval_confirmation)
    assert "SUPPORTS_NATIVE_STREAMING" in src and "adapter.send(" in src


def test_drift_turn_end_signals_exist_in_hermes():
    assert adapter_mod._missing_turn_end_signals() == []
    from gateway.platforms import base

    # The final-send functions are on the call path of a final delivery.
    assert any(hasattr(base.BasePlatformAdapter, n) for n in adapter_mod.FINAL_SENDERS)
    assert adapter_mod._hermes_fence_closer() is not None


def test_drift_hermess_fence_close_is_undone_exactly():
    from gateway.stream_consumer_fences import ensure_closed_code_fences

    for raw in (FENCED_PARTIAL, "a ````\nx\n", "plain answer", "x `inline"):
        shown = ensure_closed_code_fences(raw + CURSOR)
        assert adapter_mod._strip_cursor(shown, CURSOR).rstrip() == raw.rstrip(), raw
