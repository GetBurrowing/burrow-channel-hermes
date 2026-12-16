"""Turn end: a stopped half-answer is posted once, and no bubble outlives its
turn. Hermes's REAL GatewayRunner in the loop, same rig as
tests/test_gateway_in_loop.py, with ``streaming.enabled: true`` in the TEST
home so answer text streams.

StubLLM's ``Cut`` step streams part of an answer and then resets the model
connection; every retry or continuation of that turn is refused, so Hermes
gives up. Measured on both pinned Hermes trees, Hermes then seals the native
stream with the partial as a finalize frame, and sends its final response,
the partial followed by its own error text, through ``send``.

What is shown, on each pinned Hermes:

- a half-answer cut inside a ```, a ~~~ or a ```` block is ONE persisted row,
  its fence closed with the opener's own marker, then "_Stopped before
  finishing._" as the last paragraph outside every fence; Hermes's error
  follows as its own row; the bubble got done:true;
- a tool-only turn that is stopped leaves no open bubble and persists nothing
  from it;
- when the native lane fails mid-answer, Hermes's fallback delivery of the
  answer is exactly one row, with no note;
- a socket drop mid-step: the open bubble gets done:true after the rejoin.
"""

from __future__ import annotations

import asyncio
import re

import pytest
from stub_llm import Cut, Text, Tools
from test_gateway_in_loop import TURN_TIMEOUT, _rig

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.adapter import BurrowAdapter
from hermes_burrow_channel.steps import STOPPED_NOTE

STREAMING = "streaming:\n  enabled: true\n"
LATENCY_S = 0.5

PARTIALS = {
    "backticks": "Here is the start of it.\n\n```python\ndef f():\n    return 1\n",
    "tildes": "Here is the start of it.\n\n~~~\nsome text in a block\nand more\n",
    "four-backticks": "Here is the start of it.\n\n````md\n```\ninner\n```\nstill in the block\n",
}
ANSWER = "The whole answer, first part.\nThen the second part of it.\nAnd the end."

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def fence_state(text: str) -> list[tuple[int, str, bool]]:
    """Per line: (index, line, inside a fenced block after this line). An
    independent CommonMark-style reading for the assertions."""
    out, open_run = [], ""
    for i, line in enumerate(text.split("\n")):
        m = _FENCE.match(line)
        if m:
            run, rest = m.group(1), m.group(2)
            if not open_run and not (run[0] == "`" and "`" in rest):
                open_run = run
            elif open_run and run[0] == open_run[0] and len(run) >= len(open_run):
                if not rest.strip():
                    open_run = ""
        out.append((i, line, bool(open_run)))
    return out


def _scripts(tmp_path) -> dict:
    one = tmp_path / "notes-one.txt"
    one.write_text("alpha\n")
    scripts = {f"cut-{name}": [Cut(partial)] for name, partial in PARTIALS.items()}
    scripts["cut-after-tool"] = [Tools([("read_file", {"path": str(one)})]), Cut("")]
    scripts["fail-native"] = [Text(ANSWER)]
    two = tmp_path / "notes-two.txt"
    two.write_text("beta\n")
    scripts["slow-steps"] = [
        Tools([("read_file", {"path": str(one)})]),
        Tools([("read_file", {"path": str(two)})]),
        Text(ANSWER),
    ]
    return scripts


async def _until(predicate, timeout: float = TURN_TIMEOUT) -> None:
    async def wait() -> None:
        while not predicate():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(wait(), timeout)


async def _turn(rig, text: str) -> tuple[list[str], list[dict]]:
    replies_before, chunks_before = len(rig.replies()), len(rig.chunks())
    await rig.say(text)
    # Past the turn-end grace, so every settle has landed.
    await asyncio.sleep(adapter_mod.TURN_END_GRACE_S + 0.5)
    return rig.replies()[replies_before:], rig.chunks()[chunks_before:]


def _every_chunk_closed(chunks: list[dict]) -> bool:
    ids = {c["chunk_id"] for c in chunks}
    return all(any(c["chunk_id"] == i and c["done"] for c in chunks) for i in ids)


@pytest.fixture
async def srig(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, extra_yaml=STREAMING, scripts=_scripts(tmp_path)):
        r.llm.LATENCY_S = LATENCY_S
        yield r


@pytest.mark.parametrize("variant", sorted(PARTIALS))
async def test_stopped_half_answer_posts_with_note(srig, variant):
    partial = PARTIALS[variant].rstrip()
    replies, chunks = await _turn(srig, f"please cut-{variant}")
    holding = [r for r in replies if partial in r]
    assert len(holding) == 1, (variant, replies)
    (row,) = holding
    assert row.count(partial) == 1
    lines = fence_state(row)
    assert not lines[-1][2], ("a fence is left open", row)
    assert row.endswith("\n\n" + STOPPED_NOTE), row
    # The note's line is outside every fence, and so is the blank line before it.
    assert not lines[-2][2] and not lines[-3][2] and lines[-2][1] == ""
    # Hermes's own error text follows as a later row of its own.
    after = replies[replies.index(row) + 1 :]
    assert after and all(partial not in r and STOPPED_NOTE not in r for r in after), replies
    assert _every_chunk_closed(chunks), chunks
    assert sum(STOPPED_NOTE in r for r in replies) == 1


@pytest.mark.parametrize("variant", ["backticks", "tildes"])
async def test_status_line_does_not_overtake_the_stopped_partial(srig, variant):
    """Row ORDER. Some Hermes versions send a "❌ ... rejected" status line
    (``_send_or_update_status_coro``, a non-final send) after sealing the
    stopped partial and before the final response. The held partial still
    lands first: the chat reads half-answer, then Hermes's messages."""
    partial = PARTIALS[variant].rstrip()
    replies, _chunks = await _turn(srig, f"please cut-{variant}")
    (row,) = [r for r in replies if partial in r]
    status_rows = [i for i, r in enumerate(replies) if r.startswith("❌")]
    assert replies.index(row) == 0, ("a Hermes row landed before the half-answer", replies)
    assert all(i > replies.index(row) for i in status_rows), replies
    assert len(replies) >= 2, replies


async def test_no_answer_turn_closes_bubble(srig):
    replies, chunks = await _turn(srig, "please cut-after-tool")
    assert chunks, "the step bubble was never shown"
    assert _every_chunk_closed(chunks), chunks
    step_texts = {c["text"] for c in chunks if c["text"]}
    assert not any(t in r for t in step_texts for r in replies), (replies, step_texts)
    assert not any(STOPPED_NOTE in r for r in replies)
    assert replies, "Hermes's error reply is a normal message"


class NativeFailsMidAnswer(BurrowAdapter):
    """The native lane refuses the second answer frame; Hermes then seals the
    native stream and delivers the answer another way."""

    answer_frames = 0

    async def send_stream_frame(self, text, *, finalize=False, **kw):
        if text.strip() and not finalize:
            self.answer_frames += 1
            if self.answer_frames == 2:
                return False
        return await super().send_stream_frame(text, finalize=finalize, **kw)


class NativeAndEditFail(NativeFailsMidAnswer):
    """The edit path refuses too, so Hermes falls back to a plain send."""

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        if (metadata or {}).get("expect_edits"):
            return adapter_mod.SendResult(success=False, error="refused for the test")
        return await super().send(chat_id, content, reply_to, metadata)


@pytest.mark.parametrize("adapter_cls", [NativeFailsMidAnswer, NativeAndEditFail])
async def test_fallback_final_not_duplicated(tmp_path, monkeypatch, adapter_cls):
    async for rig in _rig(
        tmp_path,
        monkeypatch,
        extra_yaml=STREAMING,
        adapter_cls=adapter_cls,
        scripts=_scripts(tmp_path),
    ):
        rig.llm.LATENCY_S = LATENCY_S
        replies, chunks = await _turn(rig, "please fail-native")
        assert rig.adapter.answer_frames >= 2, "the native lane never failed"
        assert replies == [ANSWER], replies
        assert _every_chunk_closed(chunks), chunks


@pytest.fixture
async def drig(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, scripts=_scripts(tmp_path)):
        # The step stays up long enough to drop the socket under it.
        r.llm.LATENCY_S = 2.5
        yield r


async def test_disconnect_closes_bubbles(drig):
    rig = drig
    before = len(rig.chunks())
    say = asyncio.ensure_future(rig.say("please slow-steps"))
    await _until(lambda: any(not c["done"] and c["text"] for c in rig.chunks()[before:]))
    step = next(c for c in rig.chunks()[before:] if not c["done"] and c["text"])
    dropped_on = len(rig.fake.connections) - 1
    await rig.fake.close_current()
    await _until(
        lambda: any(
            i > dropped_on and f[4]["chunk_id"] == step["chunk_id"] and f[4]["done"]
            for i, f in rig.fake.events("reply_chunk")
        ),
        timeout=15,
    )
    await say
    await asyncio.sleep(adapter_mod.TURN_END_GRACE_S + 0.5)
    chunks = rig.chunks()[before:]
    assert _every_chunk_closed(chunks), chunks
    assert rig.replies().count(ANSWER) == 1
