"""Background-task notices, with Hermes's REAL GatewayRunner in the loop.

Same rig as tests/test_gateway_in_loop.py, Hermes's default config. StubLLM
scripts a turn that calls Hermes's built-in ``terminal`` tool with
``background`` and ``notify`` on a harmless script, then answers slowly, so
the process exits while its launching turn still runs. Hermes's watcher then
posts its concise notice through ``_send_watcher_message`` (both pinned
trees), and after the turn injects the completion as a new agent turn.

What is shown, on each pinned Hermes:

- a failing job that prints a multi-line fake traceback gives exactly ONE
  persisted row from the watcher: two lines, Hermes's failed line with the
  command in a code span, then Hermes's closing ask; no traceback, no fence,
  no output tail. Nothing is sent to the agent after the turn;
- a succeeding job's notice is a temporary bubble: reply_chunk frames with
  Hermes's finished line, done:true about 10 s later, no persisted row;
- a model answer that reads exactly like a failure notice is persisted in
  full, unmodified: notices are told apart by their caller, never their text.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from stub_llm import Text, Tools
from test_gateway_in_loop import TURN_TIMEOUT, _rig

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.notices import FDEC_WORDING

FAILED = FDEC_WORDING["failed"]
FINISHED = FDEC_WORDING["finished"]
HINT = FDEC_WORDING["rerun_hint"]
# The launching turn's answer comes this long after the tool call. Hermes's
# watcher checks every 5 s, and the notice's bubble lasts NOTICE_BUBBLE_S; the
# completion turn Hermes injects after this turn would replace the bubble.
SLOW_ANSWER_S = 18.0
LOOKALIKE = (
    "❌ Background task failed — `x` (1s, exit 1). Last output:\n"
    '```\nTraceback (most recent call last):\n  File "x", line 1\nValueError: no\n```\n'
    f"{HINT}"
)


def _scripts(tmp_path) -> dict:
    fail = tmp_path / "failing-job.sh"
    fail.write_text(
        "echo 'Traceback (most recent call last):' >&2\n"
        "echo '  File \"job.py\", line 3, in <module>' >&2\n"
        "echo '    main()' >&2\n"
        "echo 'ValueError: boom' >&2\n"
        "exit 1\n"
    )
    ok = tmp_path / "good-job.sh"
    ok.write_text("echo all good\n")
    return {
        "run the failing job": [
            Tools([("terminal", {"command": f"sh {fail}", "background": True, "notify": True})]),
            Text("Started it in the background.", delay_s=SLOW_ANSWER_S),
        ],
        "run the good job": [
            Tools([("terminal", {"command": f"sh {ok}", "background": True, "notify": True})]),
            Text("Started it in the background.", delay_s=SLOW_ANSWER_S),
        ],
        "answer lookalike": [Text(LOOKALIKE)],
    }


@pytest.fixture
async def nrig(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, scripts=_scripts(tmp_path)):
        r.llm.LATENCY_S = 0.5
        # What GatewayRunner.start() sets once the gateway serves
        # (gateway/run_startup.py, both pinned trees). The rig never calls
        # start(), and without these Hermes arms the watcher only after the
        # turn (arm_process_watcher), so a process that exits mid-turn is
        # never noticed while the turn runs, as it is on a live gateway.
        r.runner._gateway_loop = asyncio.get_running_loop()
        r.runner._running = True
        try:
            yield r
        finally:
            r.runner._running = False


async def _until(predicate, timeout: float = TURN_TIMEOUT) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(poll(), timeout)


async def _completion_turn_done(rig) -> None:
    """Wait for the completion turn Hermes injects after the launching turn."""
    await _until(lambda: any(r.startswith("stub reply") for r in rig.replies()))
    await rig.idle()
    await asyncio.sleep(1.0)


async def test_failure_notice_has_no_traceback(nrig):
    await nrig.say("run the failing job")
    await _completion_turn_done(nrig)
    rows = nrig.replies()
    notices = [r for r in rows if r.startswith(FAILED)]
    assert len(notices) == 1, rows
    lines = notices[0].split("\n")
    assert len(lines) == 2, notices
    assert lines[0].startswith(FAILED + " — `") and "` (" in lines[0], lines[0]
    span = lines[0].split("`", 1)[1].rsplit("`", 1)[0]
    assert "failing-job.sh" in span or span.endswith("…"), span
    assert len(span) <= 60
    assert lines[1] == HINT
    for row in rows:
        assert "Traceback" not in row and "ValueError" not in row, row
        assert "Last output" not in row
    assert "```" not in notices[0]
    # No step text or notice in any bubble left open.
    open_ids = {c["chunk_id"] for c in nrig.chunks()}
    assert all(any(c["chunk_id"] == i and c["done"] for c in nrig.chunks()) for i in open_ids)


async def test_success_notice_is_temporary(nrig):
    before = len(nrig.replies())
    task = asyncio.ensure_future(nrig.say("run the good job"))

    def notice_frames():
        return [c for c in nrig.chunks() if c["text"].startswith(FINISHED)]

    await _until(lambda: notice_frames())
    opened_at = time.monotonic()
    opened = notice_frames()[0]
    assert opened["done"] is False and "\n" not in opened["text"]
    assert len(opened["text"]) <= 60
    await _until(
        lambda: any(c["chunk_id"] == opened["chunk_id"] and c["done"] for c in nrig.chunks()),
        timeout=adapter_mod.NOTICE_BUBBLE_S + 5,
    )
    lasted = time.monotonic() - opened_at
    assert adapter_mod.NOTICE_BUBBLE_S - 0.5 <= lasted <= adapter_mod.NOTICE_BUBBLE_S + 1.5, lasted
    await task
    await _completion_turn_done(nrig)
    rows = nrig.replies()[before:]
    assert not any(r.startswith(FINISHED) for r in rows), rows
    assert not any("Background task" in r for r in rows), rows


async def test_answer_that_looks_like_a_notice_persists(nrig):
    replies = await nrig.say("answer lookalike")
    assert replies == [LOOKALIKE]
