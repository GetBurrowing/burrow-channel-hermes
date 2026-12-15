import asyncio
import os
import sys

import pytest
from fake_phoenix import FakePhoenix

from hermes_burrow_channel.config import BurrowConfig

# The adapter tests import the REAL hermes-agent gateway (no stub of its API).
# HERMES_AGENT_SRC points at a hermes-agent checkout; CI clones the commit
# pinned in .github/workflows/ci.yml. Missing, the adapter tests fail at
# collection with a pointer here, never skip: a green run that ran none of
# them would be the exact failure the CI comment warns about.
_HERMES_SRC = os.environ.get("HERMES_AGENT_SRC")
if _HERMES_SRC and _HERMES_SRC not in sys.path:
    sys.path.insert(0, _HERMES_SRC)

FAST = {
    "reconnect_min_ms": 20,
    "reconnect_max_ms": 100,
    "reconnect_jitter": 0.0,
    "push_timeout_ms": 200,
    "join_timeout_ms": 1000,
    "heartbeat_ms": 30_000,
    "watchdog_interval_ms": 30_000,
    "stale_traffic_ms": 120_000,
    "dedupe_window_ms": 1_000,
}


def make_config(url: str, token: str = "tok-plain-01a0d6c5", **overrides) -> BurrowConfig:
    return BurrowConfig(url=url, runtime_id="rt-01a0d6c5", token=token, **{**FAST, **overrides})


@pytest.fixture
async def server():
    async with FakePhoenix() as fake:
        yield fake


def hermes_function(module: str, source: str, name: str):
    """A function with Hermes's name, in a ``gateway.`` module namespace, so
    the adapter's caller walk sees it exactly as it sees Hermes's own."""
    ns = {"__name__": module}
    exec(source, ns)
    return ns[name]


async def hermes_turn_end(adapter, chat_id: str) -> None:
    """Hermes's end-of-turn stop_typing (``_hmwa_stop_typing_for_turn``, both
    pinned trees), then past the adapter's turn-end grace."""
    from hermes_burrow_channel import adapter as adapter_mod

    stop = hermes_function(
        "gateway.run_turn",
        "async def _hmwa_stop_typing_for_turn(adapter, chat_id):\n"
        "    await adapter.stop_typing(chat_id)\n",
        "_hmwa_stop_typing_for_turn",
    )
    await stop(adapter, chat_id)
    await asyncio.sleep(adapter_mod.TURN_END_GRACE_S + 0.1)
