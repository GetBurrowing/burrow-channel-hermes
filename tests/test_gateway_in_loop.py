"""The command lane with Hermes's REAL GatewayRunner in the loop.

Nothing of Hermes is stubbed: the runner is ``gateway.run.GatewayRunner``
built from a throwaway HERMES_HOME (tmp_path), its message handler is wired to
this adapter exactly as the gateway wires a plugin adapter, and each turn runs
the real agent loop. Core is FakePhoenix (tests/fake_phoenix.py) and the model
is StubLLM (tests/stub_llm.py), an OpenAI-compatible server on 127.0.0.1 that
records every request, so a test reads which ``model`` a turn asked for and
which earlier turns it carried.

What is shown, on each pinned Hermes:

- owner ``/new``: the adapter's confirm is posted (approve or cancel, never
  Always), nothing changes until ``approve``, then the chat's session id
  changes and the next turn carries no earlier turns. No model call is made
  for ``/new`` or ``approve``;
- owner ``/model model-b``: the next turn in THAT chat asks for model-b,
  another chat still asks for model-a, and config.yaml's bytes never change
  (also with a config that has neither model.default nor model.provider,
  where Hermes would otherwise persist the first pick);
- ``/new`` and ``/reset`` take the rest of the line as a session NAME, so
  ``/new --global`` and ``/reset --yes`` still ask first and write nothing;
- the same texts from an untrusted user, an agent, a same-named user and a
  message with no author_user_id change neither the session nor the model,
  and reach the model as conversation inside the nonce envelope; a
  same-named user's ``approve`` does not resolve the owner's confirm;
- the owner's ``always`` does not resolve the confirm and writes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from fake_phoenix import FakePhoenix
from gateway.config import GatewayConfig, Platform, PlatformConfig, StreamingConfig
from gateway.platform_registry import PlatformEntry, platform_registry
from gateway.run import GatewayRunner
from gateway.session import SessionSource
from stub_llm import StubLLM, conversation, last_user_text

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.adapter import BurrowAdapter, register
from hermes_burrow_channel.envelope import TAG

OWNER = "86149c7d-0000-7000-8000-00000000c0de"
OTHER = "86149c7d-0000-7000-8000-00000000beef"
OWNER_NAME = "Owner Person"
TOKEN = "tok-in-loop-SENTINEL"
DM = "sp-dm-one"
DM2 = "sp-dm-two"
TURN_TIMEOUT = 45.0

AUTHORS: dict[str, dict[str, Any]] = {
    "owner": {"author": OWNER_NAME, "author_type": "user", "author_user_id": OWNER},
    "untrusted_user": {"author": "Someone Else", "author_type": "user", "author_user_id": OTHER},
    "agent_author": {"author": "Helper Agent", "author_type": "agent", "author_agent_id": OWNER},
    "same_named_user": {"author": OWNER_NAME, "author_type": "user", "author_user_id": OTHER},
    "no_author_user_id": {"author": OWNER_NAME, "author_type": "user"},
}
NON_OWNERS = sorted(set(AUTHORS) - {"owner"})


class _Ctx:
    def register_platform(self, **kwargs):
        entry = PlatformEntry(source="plugin", plugin_name="burrow-platform", **kwargs)
        platform_registry.register(entry)
        return entry


def _config_yaml(base_url: str, *, with_default: bool) -> str:
    model = (
        f"model:\n  default: model-a\n  provider: custom\n  base_url: {base_url}\n"
        "  api_key: stub-key\n"
        if with_default
        # Neither model.default NOR model.provider: Hermes's persist-on-first-pick
        # rule only fires when both are absent.
        else f"model:\n  base_url: {base_url}\n  api_key: stub-key\n"
    )
    # A commented block, as a user's file has; its bytes are what must not move.
    return (
        "# the user's own config: Burrow must never rewrite this file\n"
        + model
        + "security:\n  tirith_enabled: false\n"
        + "auxiliary:\n  title_generation:\n    enabled: false\n"
        # An existing user: Hermes records its first-message onboarding offer
        # in config.yaml itself, which would move the bytes on turn one.
        + "onboarding:\n  seen:\n    profile_build_offered: true\n"
    )


_mids = itertools.count(1)


@dataclass
class Rig:
    runner: Any
    adapter: BurrowAdapter
    fake: FakePhoenix
    llm: StubLLM
    config_path: Path

    def config_sha(self) -> str:
        return hashlib.sha256(self.config_path.read_bytes()).hexdigest()

    def replies(self) -> list[str]:
        return [f[4].get("content", "") for _, f in self.fake.events("reply")]

    def chunks(self) -> list[dict[str, Any]]:
        """Every ``reply_chunk`` payload sent, in order."""
        return [f[4] for _, f in self.fake.events("reply_chunk")]

    def session_key(self, space: str = DM) -> str:
        source = SessionSource(platform=Platform("burrow"), chat_id=space, chat_type="dm")
        return self.runner._session_key_for_source(source)

    def session_id(self, space: str = DM) -> str | None:
        return self.runner.session_store.peek_session_id(self.session_key(space))

    async def idle(self) -> None:
        async def until() -> None:
            while self.adapter._active_sessions:
                await asyncio.sleep(0.05)

        await asyncio.wait_for(until(), TURN_TIMEOUT)

    async def say(self, text: str, who: str = "owner", space: str = DM) -> list[str]:
        """Deliver one message from ``who`` and return the replies it produced."""
        before = len(self.replies())
        await self.fake.push(
            "attention",
            {
                "signal": {
                    "reason": "mention",
                    "space_id": space,
                    "message_id": str(uuid.UUID(int=next(_mids))),
                    "agent_id": "agent-self",
                },
                "message": {"content": text, **AUTHORS[who]},
            },
        )
        await self.fake.wait_for(
            lambda: len(self.fake.events("reply")) > before, timeout=TURN_TIMEOUT
        )
        await self.idle()
        # Let a trailing send land (a reply posted after the run returns).
        await asyncio.sleep(0.2)
        return self.replies()[before:]


async def _rig(
    tmp_path: Path,
    monkeypatch,
    *,
    with_default: bool = True,
    extra_yaml: str = "",
    adapter_cls: type[BurrowAdapter] = BurrowAdapter,
    scripts: dict[str, list[Any]] | None = None,
):
    """A real GatewayRunner on a throwaway home. ``extra_yaml`` is appended to
    that TEST home's config.yaml before the runner starts (a fixture, e.g.
    ``streaming.enabled: true``); ``scripts`` is StubLLM's scripted turns."""
    home = tmp_path / "hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    # Hermes captures the home in module globals at import time; its own
    # gateway tests repoint them the same way.
    for module, attr in (
        ("gateway.run", "_hermes_home"),
        ("run_agent", "_hermes_home"),
        ("cli", "_hermes_home"),
        ("gateway.platforms.base", "_HERMES_HOME"),
    ):
        if module in sys.modules and hasattr(sys.modules[module], attr):
            monkeypatch.setattr(sys.modules[module], attr, home)
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    for name in (
        "BURROW_RUNTIME_TOKEN_FILE",
        "SUITE_RUNTIME_TOKEN_FILE",
        "SUITE_TRUSTED_USER_IDS",
        "SUITE_URL",
        "SUITE_RUNTIME_ID",
        "SUITE_RUNTIME_TOKEN",
        "SUITE_ALLOWED_USERS",
        "SUITE_ALLOW_ALL_USERS",
        "SUITE_HOME_CHANNEL",
        "BURROW_ALLOWED_USERS",
    ):
        monkeypatch.delenv(name, raising=False)
    with StubLLM(["model-a", "model-b"], scripts) as llm:
        config_path = home / "config.yaml"
        config_path.write_text(_config_yaml(llm.base_url, with_default=with_default) + extra_yaml)
        async with FakePhoenix() as fake:
            fake.replies["reply"] = ("ok", {})
            monkeypatch.setenv("BURROW_URL", fake.url)
            monkeypatch.setenv("BURROW_RUNTIME_ID", "rt-in-loop")
            monkeypatch.setenv("BURROW_RUNTIME_TOKEN", TOKEN)
            monkeypatch.setenv("BURROW_TRUSTED_USER_IDS", OWNER)
            # Everyone may talk to the agent; trust (commands, owner framing) is
            # the separate, narrower BURROW_TRUSTED_USER_IDS.
            monkeypatch.setenv("BURROW_ALLOW_ALL_USERS", "true")
            monkeypatch.setenv("BURROW_HOME_CHANNEL", DM)
            register(_Ctx())
            platform = Platform("burrow")
            pconfig = PlatformConfig(
                enabled=True, extra={"url": fake.url, "runtime_id": "rt-in-loop"}
            )
            # The test home's streaming block, read the way GatewayConfig.from_dict
            # reads it (the rig builds GatewayConfig itself, not from the file).
            streaming = (yaml.safe_load(config_path.read_text()) or {}).get("streaming") or {}
            runner = GatewayRunner(
                GatewayConfig(
                    platforms={platform: pconfig},
                    sessions_dir=home / "sessions",
                    streaming=StreamingConfig.from_dict(streaming),
                )
            )
            assert Path(runner.config.sessions_dir).is_relative_to(tmp_path)
            adapter = adapter_cls(pconfig)
            runner.adapters[platform] = adapter
            # As the gateway wires every adapter (gateway/run_adapters.py).
            adapter.set_message_handler(runner._primary_message_handler())
            assert await adapter.connect()
            await fake.push(
                "spaces_manifest",
                {
                    "spaces": [
                        {"id": DM, "kind": "dm", "name": "DM one"},
                        {"id": DM2, "kind": "dm", "name": "DM two"},
                    ]
                },
            )
            rig = Rig(runner=runner, adapter=adapter, fake=fake, llm=llm, config_path=config_path)
            try:
                yield rig
            finally:
                await rig.idle()
                await adapter.disconnect()
                runner._shutdown_executor(drain_timeout=5.0)


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch):
        yield r


@pytest.fixture
async def rig_no_default(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, with_default=False):
        yield r


async def _session_title(runner: Any, session_id: str) -> str | None:
    """The session's title through whichever API the pinned Hermes has
    (fdec926e: the session DB facade; 1.0: the persistence layer). The API
    present decides, never a version string."""
    persistence = getattr(runner, "persistence", None)
    if persistence is not None:
        return await persistence.aio.sessions.get_title(session_id)
    return await runner._session_db.get_session_title(session_id)


def _is_confirm_prompt(text: str) -> bool:
    low = text.lower()
    return "approve" in low and "cancel" in low and "always" not in low


def _wrapped(text: str) -> bool:
    return text.startswith(f'<{TAG} nonce="')


async def _warm(rig: Rig, space: str = DM) -> tuple[str, int]:
    """One owner turn so the chat has a session and history."""
    replies = await rig.say("hello", space=space)
    assert any(r.startswith("stub reply") for r in replies), replies
    sid = rig.session_id(space)
    assert sid
    return sid, len(rig.llm.agent_turns())


# ── /new from the owner: confirm, approve, fresh session ─────────────────


async def test_owner_new_asks_then_approve_starts_a_fresh_session(rig):
    sha = rig.config_sha()
    sid, turns = await _warm(rig)

    prompt = await rig.say("/new")
    assert len(prompt) == 1 and _is_confirm_prompt(prompt[0]), prompt
    assert rig.session_id() == sid  # nothing happens before approve

    done = await rig.say("approve")
    assert done and not any(_is_confirm_prompt(r) for r in done)
    new_sid = rig.session_id()
    assert new_sid and new_sid != sid
    # No model call for /new or approve themselves.
    assert len(rig.llm.agent_turns()) == turns

    await rig.say("hello again")
    (req,) = rig.llm.turns("hello again")
    # The next turn carries no earlier user/assistant turns.
    assert len(conversation(req)) == 1
    assert "hello again" in last_user_text(req)
    assert rig.config_sha() == sha
    assert "destructive_slash_confirm" not in rig.config_path.read_text()
    # The runtime token never reaches the model.
    assert not any(TOKEN in repr(r) for r in rig.llm.requests)


async def test_owner_slash_approve_and_cancel(rig):
    sid, _ = await _warm(rig)
    assert _is_confirm_prompt((await rig.say("/reset"))[0])
    cancelled = await rig.say("cancel")
    assert cancelled
    assert rig.session_id() == sid
    assert _is_confirm_prompt((await rig.say("/new"))[0])
    await rig.say("/approve")
    assert rig.session_id() != sid


@pytest.mark.parametrize("text", ["/new --global", "/reset --yes"])
async def test_new_and_reset_read_the_rest_of_the_line_as_a_name(rig, text):
    """``/new`` and ``/reset`` pass any one-line text through as the session
    name. A flag-looking name must not skip the confirm, must change nothing
    before approve, and must write nothing to config.yaml."""
    sha = rig.config_sha()
    sid, turns = await _warm(rig)

    prompt = await rig.say(text)
    assert len(prompt) == 1 and _is_confirm_prompt(prompt[0]), prompt
    assert rig.session_id() == sid
    assert rig.config_sha() == sha

    await rig.say("approve")
    new_sid = rig.session_id()
    assert new_sid and new_sid != sid
    assert len(rig.llm.agent_turns()) == turns
    assert rig.config_sha() == sha
    # Hermes titled the new session with the text: a name, not a flag.
    assert await _session_title(rig.runner, new_sid) == text.split(maxsplit=1)[1]


async def test_owner_always_does_not_resolve_the_confirm(rig):
    sha = rig.config_sha()
    sid, _ = await _warm(rig)
    assert _is_confirm_prompt((await rig.say("/new"))[0])
    replies = await rig.say("always")
    assert rig.session_id() == sid
    # "always" was conversation: it reached the model as owner text.
    assert rig.llm.turns("always")
    assert any(r.startswith("stub reply") for r in replies)
    assert rig.config_sha() == sha
    assert "destructive_slash_confirm" not in rig.config_path.read_text()


@pytest.mark.parametrize("who", NON_OWNERS)
async def test_non_owner_approve_does_not_resolve_the_owner_confirm(rig, who):
    sid, _ = await _warm(rig)
    assert _is_confirm_prompt((await rig.say("/new"))[0])
    marker = f"approve-from-{who}"
    # The exact word first, then a marked copy so the model request can be read.
    await rig.say("approve", who=who)
    assert rig.session_id() == sid
    await rig.say(f"approve {marker}", who=who)
    (req,) = rig.llm.turns(marker)
    assert _wrapped(last_user_text(req))
    assert rig.session_id() == sid
    # The owner's confirm is still pending and still works.
    await rig.say("approve")
    assert rig.session_id() != sid


# ── /model from the owner: this chat only, config.yaml untouched ─────────


async def test_owner_model_switch_is_per_chat_and_never_persists(rig):
    sha = rig.config_sha()
    await _warm(rig)
    await _warm(rig, space=DM2)
    assert {r["model"] for r in rig.llm.agent_turns()} == {"model-a"}

    listing = await rig.say("/model")
    assert listing and not any(r.startswith("stub reply") for r in listing)

    switched = await rig.say("/model model-b")
    assert switched and not any(r.startswith("stub reply") for r in switched)
    assert rig.config_sha() == sha

    await rig.say("after switch one")
    (req,) = rig.llm.turns("after switch one")
    assert req["model"] == "model-b"

    await rig.say("other chat", space=DM2)
    (other,) = rig.llm.turns("other chat")
    assert other["model"] == "model-a"
    assert rig.config_sha() == sha


async def test_model_switch_without_a_default_does_not_persist(rig_no_default):
    """Hermes persists the first pick when config.yaml has neither
    model.default nor model.provider; the relayed switch is forced
    session-scoped, so the file never moves."""
    from hermes_cli.config import load_config
    from hermes_cli.model_switch import resolve_persist_behavior

    rig = rig_no_default
    # Positive control: on this config Hermes's own rule WOULD persist the
    # switch the owner sends (plain, and with the --provider it names), so the
    # unchanged bytes below are the adapter's doing, not Hermes declining.
    # The rule reads THIS rig's config.yaml, not a default.
    assert load_config()["model"]["base_url"] == rig.llm.base_url
    assert resolve_persist_behavior(False, False) is True
    assert resolve_persist_behavior(False, False, explicit_provider="custom") is True
    sha = rig.config_sha()
    # No provider in config.yaml to resolve against, so the owner names it.
    await rig.say("/model model-b --provider custom")
    await rig.say("after switch")
    (req,) = rig.llm.turns("after switch")
    assert req["model"] == "model-b"
    assert rig.config_sha() == sha


# ── non-owners: no session change, no model change, wrapped ──────────────


@pytest.mark.parametrize("who", NON_OWNERS)
async def test_non_owner_commands_change_nothing(rig, who):
    sha = rig.config_sha()
    sid, _ = await _warm(rig)
    for text in ("/new", "/model model-b", "/reset"):
        await rig.say(text, who=who)
        (req,) = [r for r in rig.llm.agent_turns() if text in last_user_text(r)][-1:]
        assert _wrapped(last_user_text(req)), last_user_text(req)[:80]
        assert rig.session_id() == sid
    await rig.say("owner after")
    (req,) = rig.llm.turns("owner after")
    assert req["model"] == "model-a"
    assert rig.session_id() == sid
    assert rig.config_sha() == sha


async def test_owner_refused_commands_stay_conversation(rig):
    sha = rig.config_sha()
    sid, _ = await _warm(rig)
    for text in ("/update", "/restart", "/model model-b --global", "please /new", "/new@bot"):
        replies = await rig.say(text)
        assert any(r.startswith("stub reply") for r in replies), (text, replies)
        assert rig.session_id() == sid
    await rig.say("owner after")
    (req,) = rig.llm.turns("owner after")
    assert req["model"] == "model-a"
    assert rig.config_sha() == sha
