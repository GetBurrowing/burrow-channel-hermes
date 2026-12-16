"""Background-task notices: the reshaping rules, the adapter's handling of a
send from Hermes's process watcher, and drift guards on Hermes's own wording.

A watcher send is made the way Hermes makes it: from a function named
``_send_watcher_message`` in a ``gateway.`` module, so the adapter's caller
walk sees it as it sees Hermes's own. tests/test_gateway_notices_in_loop.py
drives the same path with Hermes's real GatewayRunner and a real background
process.
"""

import asyncio
import inspect
import logging
from types import SimpleNamespace

import pytest
from conftest import FAST, hermes_function
from gateway.config import PlatformConfig
from gateway.stream_consumer import GatewayStreamConsumer
from test_adapter import hermes_env, settle  # noqa: F401 - hermes_env is an autouse fixture

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel import notices
from hermes_burrow_channel.notices import FDEC_WORDING, reshape, short_command_span

CHAT = "sp-1"
HINT = FDEC_WORDING["rerun_hint"]
TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "job.py", line 3, in <module>\n'
    "    main()\n"
    "ValueError: boom"
)
FAILED = (
    "❌ Background task failed — `python3 job.py` (12s, exit 1). Last output:\n"
    f"```\n{TRACEBACK}\n```\n{HINT}"
)
FINISHED = "✅ Background task finished — `make build` (3s)"
RUNNING = "⏳ Background task still running — `sleep 100`\n\nRecent output:\n```\ntick\n```"


# ── reshaping rules ──────────────────────────────────────────────────────


def test_failure_keeps_the_first_line_and_the_closing_ask_only():
    notice = reshape(FAILED)
    assert notice.kind == "failure"
    assert notice.text == f"❌ Background task failed — `python3 job.py` (12s, exit 1)\n{HINT}"
    assert "Traceback" not in notice.text and "```" not in notice.text


def test_failure_in_a_raw_output_mode_has_the_ask_on_line_two():
    text = (
        f"❌ Background task failed — `make` (1s, exit 2)\n{HINT}\n\nFinal output:\n"
        f"```\n{TRACEBACK}\n```"
    )
    notice = reshape(text)
    assert notice.kind == "failure"
    assert notice.text == f"❌ Background task failed — `make` (1s, exit 2)\n{HINT}"


def test_a_long_command_is_trimmed_inside_its_span():
    long_path = "/srv/builds/" + "x" * 40 + "/run.sh"
    cmd = f"sh {long_path} --one --two --three --four --five --six --seven"
    text = f"❌ Background task failed — `{cmd}` (2s, exit 1)\n{HINT}"
    line1 = reshape(text).text.split("\n")[0]
    span = line1.split(" — ", 1)[1].rsplit(" (", 1)[0]
    assert span.startswith("`") and span.endswith("`")
    inner = span[1:-1]
    assert len(inner) <= 60 and inner.endswith("…")
    assert all(len(token) <= 30 for token in inner.split())
    assert line1.endswith("` (2s, exit 1)")


def test_a_command_with_a_backtick_gets_a_double_backtick_span():
    text = f"❌ Background task failed — `echo `date`` (0s, exit 1)\n{HINT}"
    line1 = reshape(text).text.split("\n")[0]
    assert line1 == "❌ Background task failed — `` echo `date` `` (0s, exit 1)"
    assert short_command_span("a`b") == "`` a`b ``"
    assert short_command_span("ls") == "`ls`"
    assert short_command_span("   ") is None


def test_a_cut_long_command_with_a_backtick_is_cut_before_the_closing_span():
    cmd = "echo `" + "y" * 80 + "`"
    span = short_command_span(cmd)
    assert span.startswith("`` ") and span.endswith(" ``")
    assert len(span[3:-3]) <= 60


def test_a_failure_with_no_separable_command_stays_plain():
    text = f"❌ Background task failed (4s, exit 1). Last output:\n```\nboom\n```\n{HINT}"
    assert reshape(text).text == f"❌ Background task failed (4s, exit 1)\n{HINT}"


def test_finished_and_running_are_temporary_first_lines():
    assert reshape(FINISHED) == notices.Notice("temporary", FINISHED)
    running = reshape(RUNNING)
    assert (
        running.kind == "temporary"
        and running.text == "⏳ Background task still running — `sleep 100`"
    )
    long_finished = "✅ Background task finished — `" + "z" * 90 + "` (1s)"
    shown = reshape(long_finished).text
    assert len(shown) <= 60 and "\n" not in shown


@pytest.mark.parametrize(
    "text",
    [
        "Something else entirely",
        "❌ Background task failed — `x` (1s, exit 1). Last output:\n```\nboom\n```",
        "",
    ],
)
def test_an_unrecognised_shape_is_not_reshaped(text):
    notice = reshape(text)
    assert notice.kind is None and notice.reason
    assert text == "" or text not in notice.reason


# ── the adapter: watcher sends, told apart by caller ─────────────────────


def _watcher():
    return hermes_function(
        "gateway.run_notifications",
        "async def _send_watcher_message(adapter, chat_id, text):\n"
        "    return await adapter.send(chat_id, text, metadata=None)\n",
        "_send_watcher_message",
    )


def chunks(server):
    return [f[4] for _, f in server.events("reply_chunk")]


def replies(server):
    return [f[4]["content"] for _, f in server.events("reply")]


@pytest.fixture(autouse=True)
def fresh_warning(monkeypatch):
    monkeypatch.setattr(adapter_mod, "_FALLBACK_WARNED", False)
    monkeypatch.setattr(adapter_mod, "_SIGNAL_WARNED", set())


@pytest.fixture
async def live(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    monkeypatch.setattr(adapter_mod, "NOTICE_BUBBLE_S", 0.3)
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


async def test_a_watcher_failure_persists_two_lines_and_no_bubble(live, server):
    result = await _watcher()(live, CHAT, FAILED)
    assert result.success
    await settle()
    (row,) = replies(server)
    assert row.split("\n") == ["❌ Background task failed — `python3 job.py` (12s, exit 1)", HINT]
    assert chunks(server) == []


async def test_a_watcher_success_is_a_temporary_bubble(live, server):
    result = await _watcher()(live, CHAT, FINISHED)
    assert result.success and result.message_id is None
    await settle()
    (opened,) = chunks(server)
    assert opened["text"] == FINISHED and opened["done"] is False
    await asyncio.sleep(adapter_mod.NOTICE_BUBBLE_S + 0.1)
    closed = chunks(server)[-1]
    assert closed["chunk_id"] == opened["chunk_id"] and closed["done"] is True
    assert replies(server) == []


async def test_the_same_text_not_from_the_watcher_is_posted_unchanged(live, server):
    for text in (FAILED, FINISHED):
        await live.send(CHAT, text)
    await settle()
    assert replies(server) == [FAILED, FINISHED]


async def test_an_unrecognised_watcher_notice_is_posted_unchanged_and_warns_once(
    live, server, caplog
):
    caplog.set_level(logging.WARNING)
    odd = "🛠 Something Hermes may say one day\nwith a second line"
    send = _watcher()
    await send(live, CHAT, odd)
    await send(live, CHAT, odd)
    await settle()
    assert replies(server) == [odd, odd]
    warnings = [r for r in caplog.records if "does not recognise" in r.getMessage()]
    assert len(warnings) == 1
    assert "Something Hermes" not in warnings[0].getMessage()
    assert "first line is not" in warnings[0].getMessage()


async def test_a_missing_watcher_sender_warns_once_by_name(server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(
        adapter_mod, "_missing_watcher_sender", lambda: "GatewayRunner._send_watcher_message"
    )
    monkeypatch.setenv("SUITE_URL", server.url)
    for _ in range(2):
        adapter = adapter_mod.BurrowAdapter(
            PlatformConfig(enabled=True, extra={"url": server.url, **FAST})
        )
        assert await adapter.connect() is True
        await adapter.disconnect()
    warnings = [
        r for r in caplog.records if "GatewayRunner._send_watcher_message" in r.getMessage()
    ]
    assert len(warnings) == 1


def consumer(lines=(), accumulated=""):
    c = object.__new__(GatewayStreamConsumer)
    c._tool_progress_lines = list(lines)
    c._accumulated = accumulated
    c.cfg = SimpleNamespace(cursor=" ▉")
    return c


async def frame(self, adapter, text, *, turn):
    """``self`` is the consumer, as in Hermes's ``_send_frame``."""
    return await adapter.send_stream_frame(text, chat_id=CHAT, reply_to=None, turn_id=turn)


async def test_a_new_turn_replaces_the_notice_bubble(live, server, monkeypatch):
    monkeypatch.setattr(adapter_mod, "NOTICE_BUBBLE_S", 30.0)
    await _watcher()(live, CHAT, FINISHED)
    await settle()
    (notice,) = chunks(server)
    await frame(consumer(["📖 Reading a.txt"]), live, "📖 Reading a.txt", turn="turn-new")
    await settle()
    closed = [c for c in chunks(server) if c["chunk_id"] == notice["chunk_id"] and c["done"]]
    assert len(closed) == 1
    steps = [c for c in chunks(server) if c["chunk_id"] != notice["chunk_id"]]
    assert steps and steps[0]["text"] == "📖 Reading a.txt"


async def test_frames_of_the_turn_already_running_keep_the_notice(live, server, monkeypatch):
    monkeypatch.setattr(adapter_mod, "NOTICE_BUBBLE_S", 30.0)
    c = consumer(["📖 Reading a.txt"])
    await frame(c, live, "📖 Reading a.txt", turn="turn-1")
    await _watcher()(live, CHAT, FINISHED)
    c._tool_progress_lines.append("📖 Reading b.txt")
    await frame(c, live, "📖 Reading a.txt\n📖 Reading b.txt", turn="turn-1")
    await settle()
    notice = next(x for x in chunks(server) if x["text"] == FINISHED)
    assert not any(x["chunk_id"] == notice["chunk_id"] and x["done"] for x in chunks(server))


async def test_a_second_notice_replaces_the_first(live, server, monkeypatch):
    monkeypatch.setattr(adapter_mod, "NOTICE_BUBBLE_S", 30.0)
    send = _watcher()
    await send(live, CHAT, FINISHED)
    await send(live, CHAT, RUNNING)
    await settle()
    first, closed, second = chunks(server)
    assert closed["chunk_id"] == first["chunk_id"] and closed["done"] is True
    assert second["chunk_id"] != first["chunk_id"] and second["done"] is False


async def test_disconnect_closes_a_notice_bubble(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    monkeypatch.setattr(adapter_mod, "NOTICE_BUBBLE_S", 30.0)
    adapter = adapter_mod.BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": server.url, **FAST})
    )
    assert await adapter.connect() is True
    await _watcher()(adapter, CHAT, FINISHED)
    await settle()
    await adapter.disconnect()
    opened, closed = chunks(server)
    assert closed["chunk_id"] == opened["chunk_id"] and closed["done"] is True


# ── drift guards: Hermes's watcher and its wording ───────────────────────


def test_drift_the_watcher_sender_exists_and_sends_plainly():
    assert adapter_mod._missing_watcher_sender() is None
    from gateway.run import GatewayRunner

    src = inspect.getsource(GatewayRunner._send_watcher_message)
    assert "adapter.send(" in src


def test_drift_hermes_failure_notice_is_recognised_and_reshaped():
    from gateway.run import _format_concise_process_notification

    text = _format_concise_process_notification(
        "proc_1", "python3 job.py", 1, TRACEBACK, duration_seconds=12
    )
    assert "Traceback" in text  # Hermes itself includes the tail
    notice = reshape(text)
    assert notice.kind == "failure", notice.reason
    assert notice.text == f"❌ Background task failed — `python3 job.py` (12s, exit 1)\n{HINT}"


def test_drift_hermes_success_and_running_notices_are_temporary():
    from gateway.run import GatewayRunner, _format_concise_process_notification

    ok = _format_concise_process_notification("proc_1", "make", 0, "", duration_seconds=3)
    assert reshape(ok).kind == "temporary"
    fake = SimpleNamespace(_redacted_output_tail=lambda _session, _n: "tick")
    running = GatewayRunner._format_process_running_message(
        fake, SimpleNamespace(command="sleep 100")
    )
    assert reshape(running) == notices.Notice(
        "temporary", "⏳ Background task still running — `sleep 100`"
    )


def test_drift_hermes_raw_output_failure_is_recognised():
    from gateway.run import GatewayRunner

    fake = SimpleNamespace(_redacted_output_tail=lambda _session, _n: TRACEBACK)
    session = SimpleNamespace(command="make", exit_code=2, started_at=None)
    text = GatewayRunner._format_process_final_message(fake, "proc_1", session, "all")
    notice = reshape(text)
    assert notice.kind == "failure", notice.reason
    assert "Traceback" not in notice.text and notice.text.endswith(HINT)


def test_drift_wording_comes_from_hermes_where_it_has_a_catalog():
    """On a Hermes with the 1.0 i18n keys, the wording read from its ``t()``
    is the English literal set (so a locale change is followed); on fdec926e
    ``t()`` misses and the literals stand."""
    words = notices.wording()
    for piece, literal in FDEC_WORDING.items():
        assert literal in words[piece]


def test_a_finished_bubble_cut_inside_its_span_shows_no_dangling_backtick():
    """Stage 4: the 60-character cut used to leave the span's opening backtick
    alone in the plain-text bubble."""
    text = "✅ Background task finished — `sh /tmp/job-files-abcdefgh/fake-job.sh --flag` (5s)"
    notice = reshape(text)
    assert notice.kind == "temporary"
    assert notice.text.count("`") % 2 == 0, notice.text
    assert len(notice.text) <= 60 and notice.text.startswith("✅ Background task finished — ")
