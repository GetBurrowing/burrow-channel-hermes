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
- the owner's ``always`` does not resolve the confirm and writes nothing;
- a dangerous command (a real ``terminal`` call Hermes flags): owner
  ``/approve`` runs it once and the identical command asks again; ``/deny``
  and ``deny`` do not run it; ``/approve always``, ``/approve session`` and
  every other non-exact ``/approve`` resolve nothing, the approval times out
  and config.yaml's bytes never change; non-owners' ``/approve`` resolves
  nothing; with a /new confirm also pending, ``approve`` answers neither.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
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
from hermes_burrow_channel.adapter import (
    APPROVAL_FOOTER_DENY_ONLY,
    BurrowAdapter,
    _command_preview,
    register,
)
from hermes_burrow_channel.envelope import TAG

OWNER = "86149c7d-0000-7000-8000-00000000c0de"
OTHER = "86149c7d-0000-7000-8000-00000000beef"
OWNER_NAME = "Owner Person"
TOKEN = "tok-in-loop-SENTINEL"
DM = "sp-dm-one"
DM2 = "sp-dm-two"
TURN_TIMEOUT = 45.0
APPROVAL_TIMEOUT = 6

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


def _config_yaml(base_url: str, *, with_default: bool, approval_timeout: int | None = None) -> str:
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
        # Manual approvals: a flagged command always asks a human (the shipped
        # default, smart, first asks a guardian model). A short timeout so a
        # refused answer is seen to time out.
        + (
            f"approvals:\n  mode: manual\n  timeout: {approval_timeout}\n"
            if approval_timeout
            else ""
        )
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

    async def send(self, text: str, who: str = "owner", space: str = DM) -> None:
        """Deliver one message from ``who`` and return at once."""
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

    async def ask(self, text: str, until, who: str = "owner", space: str = DM) -> list[str]:
        """Deliver one message and wait (not for idle: a turn blocked on an
        approval stays active) until a reply satisfies ``until``."""
        before = len(self.replies())
        await self.send(text, who=who, space=space)
        await self.fake.wait_for(
            lambda: any(until(r) for r in self.replies()[before:]), timeout=TURN_TIMEOUT
        )
        return self.replies()[before:]

    async def say(self, text: str, who: str = "owner", space: str = DM) -> list[str]:
        """Deliver one message from ``who`` and return the replies it produced."""
        before = len(self.replies())
        await self.send(text, who=who, space=space)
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
    approval_timeout: int | None = None,
):
    """A real GatewayRunner on a throwaway home. ``extra_yaml`` is appended to
    that TEST home's config.yaml before the runner starts (a fixture, e.g.
    ``streaming.enabled: true``); ``scripts`` is StubLLM's scripted turns;
    ``approval_timeout`` turns on manual approvals with that timeout."""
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
        config_path.write_text(
            _config_yaml(llm.base_url, with_default=with_default, approval_timeout=approval_timeout)
            + extra_yaml
        )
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
async def rig_approvals(tmp_path, monkeypatch):
    async for r in _rig(tmp_path, monkeypatch, approval_timeout=APPROVAL_TIMEOUT):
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


# ── dangerous-command approval: owner /approve (once) and /deny ──────────


def _is_approval_prompt(text: str) -> bool:
    return "`/approve` to run it once" in text or "This one cannot be approved" in text


def _flag(victim: Path) -> str:
    """An owner message whose turn makes ONE terminal call Hermes flags
    (``rm -r`` on an absolute path: "delete in root path")."""
    return f"[[terminal: rm -r {victim}]]"


def _victim(tmp_path: Path, name: str = "victim") -> Path:
    victim = tmp_path / name
    victim.mkdir(exist_ok=True)
    return victim


def _approved(victim: Path, suffix: str = "") -> str:
    return f"Approved once: `{_command_preview(f'rm -r {victim}{suffix}')}`"


def _denied(victim: Path, suffix: str = "") -> str:
    return f"Denied: `{_command_preview(f'rm -r {victim}{suffix}')}` will not run."


async def _timed_out(rig: Rig) -> None:
    """Wait out the approval deadline and the turn it blocked."""
    await asyncio.sleep(APPROVAL_TIMEOUT + 1)
    await rig.idle()
    await asyncio.sleep(0.3)


async def test_owner_approve_runs_once_and_the_next_one_asks_again(rig_approvals, tmp_path):
    rig = rig_approvals
    sha = rig.config_sha()
    victim = _victim(tmp_path)
    prompt = await rig.ask(_flag(victim), _is_approval_prompt)
    (text,) = [r for r in prompt if _is_approval_prompt(r)]
    assert str(victim) in text
    # Only once and deny are offered.
    assert "/approve session" not in text and "/approve always" not in text
    assert victim.exists()  # nothing runs before the answer

    done = await rig.say("/approve")
    assert done[0] == _approved(victim), done
    assert not victim.exists()

    # The SAME flagged command again: approve-once granted nothing beyond that
    # one run, so Hermes asks again (session scope would run it unasked).
    victim.mkdir()
    again = await rig.ask(_flag(victim), _is_approval_prompt)
    assert any(_is_approval_prompt(r) for r in again), again
    assert victim.exists()
    await rig.say("/deny")
    assert victim.exists()
    assert rig.config_sha() == sha


@pytest.mark.parametrize("word", ["/deny", "deny"])
async def test_owner_deny_does_not_run_it(rig_approvals, tmp_path, word):
    rig = rig_approvals
    sha = rig.config_sha()
    victim = _victim(tmp_path)
    await rig.ask(_flag(victim), _is_approval_prompt)
    done = await rig.say(word)
    assert done[0] == _denied(victim), done
    assert victim.exists()
    assert rig.config_sha() == sha


async def test_owner_bare_approve_runs_it_once(rig_approvals, tmp_path):
    """Hermes's own flow takes the bare word ``approve`` as an answer."""
    rig = rig_approvals
    victim = _victim(tmp_path)
    await rig.ask(_flag(victim), _is_approval_prompt)
    done = await rig.say("approve")
    assert done[0] == _approved(victim), done
    assert not victim.exists()


REFUSED_APPROVALS = [
    "/approve always",
    "/approve session",
    "/approve once",
    "/approve all",
    "/approve \u2014always",
    "/approve\nalways",
    "ok /approve",
]


@pytest.mark.parametrize("text", REFUSED_APPROVALS)
async def test_owner_approve_with_anything_more_is_refused(rig_approvals, tmp_path, text):
    """``/approve always`` would write command_allowlist into config.yaml and
    ``/approve session`` would wave the pattern through for the session. Every
    ``/approve`` that is not exact resolves nothing: the approval times out,
    the command does not run, config.yaml's bytes never move, and the same
    command asks again afterwards."""
    rig = rig_approvals
    sha = rig.config_sha()
    victim = _victim(tmp_path)
    await rig.ask(_flag(victim), _is_approval_prompt)
    before = len(rig.replies())
    await rig.send(text)
    await _timed_out(rig)
    assert victim.exists()
    after = rig.replies()[before:]
    assert any("timed out" in r for r in after), after
    assert not any(r.startswith("Approved") for r in after)
    assert rig.config_sha() == sha
    assert "command_allowlist" not in rig.config_path.read_text()
    # Not a command to Hermes: it reached the model as owner conversation
    # (owner framing, not the untrusted envelope) once the turn ended.
    (req,) = rig.llm.turns(text)
    assert not _wrapped(last_user_text(req))
    # No session or permanent grant: the same command asks again.
    again = await rig.ask(_flag(victim), _is_approval_prompt)
    assert any(_is_approval_prompt(r) for r in again), again
    await rig.say("/deny")
    assert victim.exists()
    assert rig.config_sha() == sha


@pytest.mark.parametrize("who", NON_OWNERS)
async def test_non_owner_approve_does_not_resolve_it(rig_approvals, tmp_path, who):
    rig = rig_approvals
    sha = rig.config_sha()
    victim = _victim(tmp_path)
    await rig.ask(_flag(victim), _is_approval_prompt)
    before = len(rig.replies())
    await rig.send("/approve", who=who)
    await rig.send("approve", who=who)
    await _timed_out(rig)
    assert victim.exists()
    after = rig.replies()[before:]
    assert any("timed out" in r for r in after), after
    assert not any(r.startswith("Approved") for r in after)
    assert rig.config_sha() == sha


async def test_approve_with_a_new_confirm_pending_answers_the_confirm(rig_approvals, tmp_path):
    """With only the /new confirm pending, ``/approve`` answers it (as Hermes's
    own confirm does) and runs nothing else."""
    rig = rig_approvals
    sid, _ = await _warm(rig)
    assert _is_confirm_prompt((await rig.say("/new"))[0])
    await rig.say("/approve")
    assert rig.session_id() != sid
    assert not rig.adapter._approvals


async def test_approve_with_both_prompts_pending_answers_neither(rig_approvals, tmp_path):
    """A /new confirm and a flagged command waiting in the same chat:
    ``approve`` and ``/approve`` answer NEITHER (the owner is told to clear one
    first), so an approve meant for /new never runs the command. ``cancel``
    answers only the confirm and ``/deny`` only the command."""
    rig = rig_approvals
    sid, _ = await _warm(rig)
    victim = _victim(tmp_path)
    assert _is_confirm_prompt((await rig.say("/new"))[0])
    await rig.ask(_flag(victim), _is_approval_prompt)
    assert rig.adapter._live_confirm(DM) is not None
    assert rig.adapter._live_approval(DM) is not None
    for word in ("approve", "/approve"):
        (notice,) = await rig.ask(word, lambda r: r.startswith("Two confirmations"))
        assert victim.exists()
        assert rig.session_id() == sid
    await rig.ask("cancel", lambda r: True)
    assert rig.session_id() == sid
    done = await rig.say("/approve")
    assert done[0] == _approved(victim), done
    assert not victim.exists()
    assert rig.session_id() == sid


# Longer than Hermes's command preview budget (``_EA_CMD_BUDGET``, 3000 chars
# on both pinned trees): the prompt shows a cut preview.
LONG_TAIL = " ; true # " + "x" * 3200


async def test_a_command_too_long_to_show_whole_cannot_be_approved(rig_approvals, tmp_path):
    """fdec926e still offers Approve on a cut preview, where an appended
    ``; curl ... | sh`` would sit unseen. A command not shown whole in the
    prompt offers only /deny, and the owner's /approve does not run it."""
    rig = rig_approvals
    victim = _victim(tmp_path)
    command = f"rm -r {victim}{LONG_TAIL}"
    prompt = await rig.ask(f"[[terminal: {command}]]", _is_approval_prompt)
    (text,) = [r for r in prompt if _is_approval_prompt(r)]
    assert command not in text  # the preview really is cut
    assert "/deny" in text and "`/approve`" not in text
    refused = await rig.ask("/approve", lambda r: r == APPROVAL_FOOTER_DENY_ONLY)
    assert APPROVAL_FOOTER_DENY_ONLY in refused
    assert victim.exists()
    done = await rig.say("/deny")
    assert done[0] == _denied(victim, LONG_TAIL), done
    assert victim.exists()


async def test_the_reply_names_the_command_each_answer_resolved(rig_approvals, tmp_path):
    """One turn, two flagged commands (Hermes runs terminal calls one at a
    time): each reply names the command that answer resolved."""
    rig = rig_approvals
    first, second = _victim(tmp_path, "first"), _victim(tmp_path, "second")
    assert _approved(first) != _approved(second)  # the previews tell them apart
    await rig.ask(f"[[terminal: rm -r {first}]] [[terminal: rm -r {second}]]", _is_approval_prompt)
    done = await rig.ask("/approve", lambda r: r.startswith("Approved once"))
    assert _approved(first) in done, done
    await rig.fake.wait_for(
        lambda: sum(_is_approval_prompt(r) for r in rig.replies()) >= 2, timeout=TURN_TIMEOUT
    )
    done = await rig.say("/deny")
    assert done[0] == _denied(second), done
    assert not first.exists() and second.exists()


def _gateway_wait():
    """Hermes's blocking approval wait, wherever this Hermes keeps it."""
    try:
        from approval import gateway_wait
    except ImportError:
        from tools import approval_gateway_wait as gateway_wait
    return gateway_wait


async def test_two_pending_approvals_each_reply_names_the_one_resolved(rig_approvals, tmp_path):
    """Two approvals pending in one session AT ONCE, through Hermes's real
    queue and wait (fdec926e's resolver takes the oldest entry when no request
    is named). Each answer's reply names the command that answer resolved, and
    each waiter gets exactly that answer."""
    rig = rig_approvals
    loop = asyncio.get_running_loop()
    key = rig.session_key()
    takes_request_id = "request_id" in inspect.signature(rig.adapter.send_exec_approval).parameters
    commands = {"a": f"rm -r {tmp_path / 'aaa'}", "b": f"rm -r {tmp_path / 'bbb'}"}
    assert _command_preview(commands["a"]) != _command_preview(commands["b"])

    def notify(data: dict) -> None:
        extra = {"request_id": data.get("request_id")} if takes_request_id else {}
        coro = rig.adapter.send_exec_approval(
            chat_id=DM,
            command=data["command"],
            session_key=key,
            description="delete in root path",
            **extra,
        )
        asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=15)

    def wait(name: str) -> dict:
        return _gateway_wait()._await_gateway_decision(
            key, notify, {"command": commands[name], "pattern_key": f"test-{name}"}
        )

    results: dict[str, dict] = {}

    async def start(name: str) -> asyncio.Future:
        before = sum(_is_approval_prompt(r) for r in rig.replies())
        fut = loop.run_in_executor(None, lambda: results.setdefault(name, wait(name)))
        await rig.fake.wait_for(
            lambda: sum(_is_approval_prompt(r) for r in rig.replies()) > before,
            timeout=TURN_TIMEOUT,
        )
        return fut

    fa = await start("a")
    fb = await start("b")
    assert len(rig.adapter._approvals[DM]) == 2
    denied = await rig.ask("/deny", lambda r: r.startswith("Denied"))
    assert f"Denied: `{_command_preview(commands['a'])}` will not run." in denied, denied
    approved = await rig.ask("/approve", lambda r: r.startswith("Approved"))
    assert f"Approved once: `{_command_preview(commands['b'])}`" in approved, approved
    await asyncio.wait_for(asyncio.gather(fa, fb), TURN_TIMEOUT)
    assert results["a"]["choice"] == "deny"
    assert results["b"]["choice"] == "once"
