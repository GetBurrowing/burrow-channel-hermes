"""Tool progress as temporary steps, with Hermes's REAL GatewayRunner in the loop.

Same rig as tests/test_gateway_in_loop.py (FakePhoenix as core, StubLLM as the
model, the real agent loop). StubLLM scripts turns that call Hermes's built-in
``read_file`` (no approval, no network) on two temp files, then answer. Two
configs: Hermes's default (no streaming key) and ``streaming.enabled: true``
written into the TEST home's config.yaml before the runner starts.

What is shown, on each pinned Hermes and each config:

- the steps reach core only as ``reply_chunk`` frames, one line each, the
  second replacing the first on the same chunk_id, and that chunk ends with
  done:true;
- the only persisted reply is the answer, whole: no step text is ever a
  ``reply``;
- streamed answer frames are uncut prefixes of the answer;
- answers that start with the emoji Hermes uses for progress are persisted in
  full, exactly once, unmodified.
"""

from __future__ import annotations

import asyncio

import pytest
from stub_llm import Text, Tools
from test_gateway_in_loop import TURN_TIMEOUT, _rig

from hermes_burrow_channel.adapter import (
    FRAME_PROGRESS_SEPARATOR,
    TURN_END_GRACE_S,
    BurrowAdapter,
)

STREAMING = "streaming:\n  enabled: true\n"
CONFIGS = {"default": "", "streaming": STREAMING}
# Like a real model's latency: Hermes starts its stream consumer up to 50 ms
# after the turn starts, and an instant tool call can race it.
LATENCY_S = 0.5

ANSWER = (
    "The two files say alpha and beta, which is what the notes were meant to hold.\n"
    "Second line of the answer.\n"
    "Third."
)
EMOJI_ANSWERS = {
    "emoji-books": (
        "📚 Reading list:\n"
        "- The Pragmatic Programmer\n"
        "- Structure and Interpretation of Computer Programs\n"
        "- Designing Data-Intensive Applications"
    ),
    "emoji-memo": "📝 skill_manage is not something I ran; here is a note about it instead.",
    "emoji-laptop": "💻 terminal: npm test is the command you asked about, and it passes.",
    "emoji-cross": (
        "❌ Background task failed — `x` is how such a notice reads, but this is my answer."
    ),
}

TERMINAL_ANSWER = "Both commands ran and printed what they were asked to."

# Text -> tool -> text (S3m): answer text before each tool call, in the same
# assistant message, then the final answer.
SEGMENT_ONE = "Let me check one file first."
SEGMENT_TWO = "That one says alpha; now the second file."
SEGMENT_LAST = "Done: the files say alpha and beta.\n\nSecond paragraph of the answer."
# One answer, no tool: a rule inside it must not split it.
NO_TOOL_ANSWER = "First part of a single answer.\n\n---\nAfter a rule, still the same answer."


def _scripts(tmp_path) -> dict:
    one = tmp_path / "notes-one.txt"
    one.write_text("alpha\n")
    two = tmp_path / "notes-two.txt"
    two.write_text("beta\n")
    scripts = {
        "please read the notes": [
            Tools([("read_file", {"path": str(one)})]),
            Tools([("read_file", {"path": str(two)})]),
            Text(ANSWER),
        ]
    }
    scripts.update({marker: [Text(answer)] for marker, answer in EMOJI_ANSWERS.items()})
    scripts["please check one file"] = [
        Tools([("read_file", {"path": str(one)})], text=SEGMENT_ONE),
        Text(SEGMENT_LAST),
    ]
    scripts["please check both files"] = [
        Tools([("read_file", {"path": str(one)})], text=SEGMENT_ONE),
        Tools([("read_file", {"path": str(two)})], text=SEGMENT_TWO),
        Text(SEGMENT_LAST),
    ]
    scripts["answer without tools"] = [Text(NO_TOOL_ANSWER)]
    scripts["please run the commands"] = [
        Tools([("terminal", {"command": "echo first-step"})]),
        Tools([("terminal", {"command": "echo second-step"})]),
        Text(TERMINAL_ANSWER),
    ]
    return scripts


@pytest.fixture(params=sorted(CONFIGS))
async def prig(request, tmp_path, monkeypatch):
    async for r in _rig(
        tmp_path, monkeypatch, extra_yaml=CONFIGS[request.param], scripts=_scripts(tmp_path)
    ):
        r.llm.LATENCY_S = LATENCY_S
        r.config_name = request.param
        yield r


@pytest.fixture
async def streaming_rig(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, extra_yaml=STREAMING, scripts=_scripts(tmp_path)):
        r.llm.LATENCY_S = LATENCY_S
        yield r


def _is_step(text: str) -> bool:
    return "notes-one.txt" in text or "notes-two.txt" in text


async def _turn(rig, text: str) -> tuple[list[str], list[dict]]:
    chunks_before = len(rig.chunks())
    replies = await rig.say(text)
    return replies, rig.chunks()[chunks_before:]


async def _turn_rows(rig, text: str, rows: int) -> tuple[list[str], list[dict]]:
    """Like ``_turn``, for a turn that posts ``rows`` rows: waits until that
    many landed (an earlier row can land before the final is settled), then
    long enough past the turn-end grace for any EXTRA row to land too."""
    chunks_before, before = len(rig.chunks()), len(rig.replies())
    await rig.send(text)
    await rig.fake.wait_for(lambda: len(rig.replies()) - before >= rows, timeout=TURN_TIMEOUT)
    await rig.idle()
    await asyncio.sleep(TURN_END_GRACE_S + 0.5)
    return rig.replies()[before:], rig.chunks()[chunks_before:]


def _steps(chunks: list[dict]) -> list[dict]:
    return [c for c in chunks if not c["done"] and _is_step(c["text"])]


async def test_progress_never_persisted(prig):
    replies, chunks = await _turn(prig, "please read the notes")
    assert replies == [ANSWER], (prig.config_name, replies)
    assert not any(_is_step(r) for r in prig.replies())
    steps = _steps(chunks)
    assert steps, (prig.config_name, chunks)
    for step in steps:
        assert "\n" not in step["text"] and len(step["text"]) <= 60
        assert "_" not in step["text"].replace("notes-one", "").replace("notes-two", "")
    step_chunk = steps[0]["chunk_id"]
    assert {s["chunk_id"] for s in steps} == {step_chunk}
    assert any(c["chunk_id"] == step_chunk and c["done"] for c in chunks)
    # No empty bubble was ever opened.
    assert all(c["text"] for c in chunks if not c["done"])


async def test_steps_replace(prig):
    _replies, chunks = await _turn(prig, "please read the notes")
    steps = _steps(chunks)
    assert len(steps) >= 2, (prig.config_name, chunks)
    first, second = steps[0], steps[-1]
    assert first["chunk_id"] == second["chunk_id"]
    assert "notes-one.txt" in first["text"]
    assert "notes-two.txt" in second["text"] and "notes-one.txt" not in second["text"]


async def test_answer_persists(streaming_rig):
    replies, chunks = await _turn(streaming_rig, "please read the notes")
    assert replies == [ANSWER]
    answer_frames = [c["text"] for c in chunks if not c["done"] and not _is_step(c["text"])]
    assert answer_frames, chunks
    for text in answer_frames:
        assert ANSWER.startswith(text), text
    # Uncut: the last streamed frame is the whole multi-line answer, not one
    # 60-character line.
    assert answer_frames[-1] == ANSWER
    # No step after the first answer frame (steps and answer never share a bubble).
    first_answer = next(i for i, c in enumerate(chunks) if c["text"] == answer_frames[0])
    assert not any(_is_step(c["text"]) for c in chunks[first_answer:] if not c["done"])


async def test_emoji_answer_persists(prig):
    for marker, answer in EMOJI_ANSWERS.items():
        replies, chunks = await _turn(prig, f"answer {marker}")
        assert replies == [answer], (prig.config_name, marker, replies)
        for c in chunks:
            if not c["done"]:
                assert answer.startswith(c["text"]), (marker, c["text"])
    assert prig.replies().count(EMOJI_ANSWERS["emoji-books"]) == 1


@pytest.mark.parametrize("config", sorted(CONFIGS))
async def test_progress_never_persisted_without_model_latency(tmp_path, monkeypatch, config):
    """An instant tool call can reach Hermes before its stream consumer has
    started; Hermes then sends that progress line through ``send`` (its
    progress queue). It still never becomes a message."""
    async for rig in _rig(
        tmp_path, monkeypatch, extra_yaml=CONFIGS[config], scripts=_scripts(tmp_path)
    ):
        replies, chunks = await _turn(rig, "please read the notes")
        assert replies == [ANSWER], (config, replies)
        assert not any(_is_step(r) for r in rig.replies())
        assert all(c["text"] for c in chunks if not c["done"])


class CountingAdapter(BurrowAdapter):
    """Records every frame Hermes hands to ``send_stream_frame``."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.native_frames: list[str] = []

    async def send_stream_frame(self, text, **kwargs):
        self.native_frames.append(text if isinstance(text, str) else "")
        return await super().send_stream_frame(text, **kwargs)


async def test_default_config_steps_come_through_the_native_lane(tmp_path, monkeypatch):
    """Under Hermes's default config, with model latency, the steps reach
    ``send_stream_frame``: the native lane, not the progress-queue catch in
    ``send`` (``_send_progress_text``). The answer is still exactly one row."""
    async for rig in _rig(
        tmp_path, monkeypatch, adapter_cls=CountingAdapter, scripts=_scripts(tmp_path)
    ):
        rig.llm.LATENCY_S = 0.6
        replies, _chunks = await _turn(rig, "please read the notes")
        native_steps = [t for t in rig.adapter.native_frames if _is_step(t)]
        assert native_steps, rig.adapter.native_frames
        assert replies == [ANSWER], replies


INTERIM_OFF = "display:\n  interim_assistant_messages: false\n"


@pytest.mark.parametrize("latency", [0.0, LATENCY_S])
async def test_progress_never_persisted_with_interim_messages_and_streaming_off(
    tmp_path, monkeypatch, latency
):
    """With ``display.interim_assistant_messages: false`` and streaming off,
    Hermes creates no stream consumer, so nothing reaches the native lane. Its
    progress lines go through its progress queue (``_send_progress_text``),
    which the adapter shows as a temporary step: still never a message."""
    async for rig in _rig(
        tmp_path,
        monkeypatch,
        extra_yaml=INTERIM_OFF,
        adapter_cls=CountingAdapter,
        scripts=_scripts(tmp_path),
    ):
        rig.llm.LATENCY_S = latency
        replies, chunks = await _turn(rig, "please read the notes")
        assert replies == [ANSWER], replies
        assert not any(_is_step(r) for r in rig.replies())
        assert rig.adapter.native_frames == []
        steps = _steps(chunks)
        assert steps, chunks
        step_chunk = steps[0]["chunk_id"]
        assert [c["done"] for c in chunks if c["chunk_id"] == step_chunk].count(True) == 1


async def test_terminal_step_shows_the_command_not_a_fence(prig):
    """The adapter declares code-block support, so Hermes renders a terminal
    step as a header plus a fenced command ("💻 terminal", "```", "<cmd>",
    "```"), and drops the header on a terminal call that follows another one.
    The step shown is that entry's header and first command line: never a
    fence, never more than one line."""
    replies, chunks = await _turn(prig, "please run the commands")
    assert replies == [TERMINAL_ANSWER], (prig.config_name, replies)
    steps = [c for c in chunks if not c["done"] and not TERMINAL_ANSWER.startswith(c["text"])]
    assert steps, (prig.config_name, chunks)
    for step in steps:
        text = step["text"]
        assert text.strip().strip("`~") != "", ("a bare fence is shown", text)
        assert "```" not in text and "\n" not in text and len(text) <= 60, text
        assert "terminal" in text, text
    assert any("echo first-step" in s["text"] for s in steps), steps
    # The second call, whose header Hermes dropped, still reads as a terminal step.
    assert "echo second-step" in steps[-1]["text"] and "terminal" in steps[-1]["text"]
    assert not any("echo" in r for r in prig.replies())


@pytest.mark.parametrize(
    ("marker", "segments"),
    [
        ("please check one file", [SEGMENT_ONE, SEGMENT_LAST]),
        ("please check both files", [SEGMENT_ONE, SEGMENT_TWO, SEGMENT_LAST]),
    ],
)
async def test_every_answer_segment_persists_once_in_order(prig, marker, segments):
    """Text -> tool -> text (S3m). Under streaming Hermes's native frames are
    cumulative and its finalize frame carries only the LAST segment, so the
    earlier segments exist only in interim frames. Each shown answer segment
    is persisted exactly once, as its own row, in order, as Hermes posts them
    without streaming; no row holds step text."""
    replies, chunks = await _turn_rows(prig, marker, len(segments))
    assert replies == segments, (prig.config_name, replies)
    assert not any(_is_step(r) for r in replies)
    assert not any(FRAME_PROGRESS_SEPARATOR in r for r in replies)
    shown = [c["text"] for c in chunks if not c["done"]]
    for segment in segments:
        if prig.config_name == "streaming":
            # Shown in the bubble first (default config posts the earlier
            # segments straight away instead).
            assert any(segment in t for t in shown), (segment, shown)
        assert sum(r.count(segment) for r in replies) == 1, (segment, replies)
    # Every bubble got done:true.
    assert {c["chunk_id"] for c in chunks} == {c["chunk_id"] for c in chunks if c["done"]}


async def test_a_turn_without_tools_persists_one_row(prig):
    replies, _chunks = await _turn_rows(prig, "answer without tools", 1)
    assert replies == [NO_TOOL_ANSWER], (prig.config_name, replies)
