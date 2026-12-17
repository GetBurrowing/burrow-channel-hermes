"""The command lane: a trusted owner may run /new, /reset and /model, nothing else.

``allow_gateway_control=True`` is set only on an event the adapter has reduced
to an exact allowlisted command (hermes_burrow_channel/commands.py) from a
trusted author (``is_trusted_author``: server-set ``author_type == "user"`` and
``author_user_id`` in BURROW_TRUSTED_USER_IDS). Every other event keeps the
flag False and today's framing.

The events are the REAL Hermes ``MessageEvent`` (HERMES_AGENT_SRC), and a
relayed /model is checked with Hermes's OWN ``parse_model_switch_args``: it
must come out session-scoped, never global, so it can never rewrite
config.yaml.
"""

import itertools
import re

import pytest
from conftest import FAST
from gateway.config import PlatformConfig
from gateway.platform_registry import PlatformEntry, platform_registry
from hermes_cli.commands import resolve_command
from hermes_cli.model_switch import parse_model_switch_args

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.adapter import BurrowAdapter, hermes_has_model_reset, register
from hermes_burrow_channel.commands import gateway_command
from hermes_burrow_channel.envelope import TAG

OWNER = "86149c7d-0000-7000-8000-00000000c0de"
OTHER = "86149c7d-0000-7000-8000-00000000beef"
OWNER_NAME = "Owner Person"

# The API present decides the branch, never a version string.
HAS_RESET_VERB = hermes_has_model_reset()


class _Ctx:
    """Registers a REAL PlatformEntry, so this file runs on its own."""

    def register_platform(self, **kwargs):
        entry = PlatformEntry(source="plugin", plugin_name="burrow-platform", **kwargs)
        platform_registry.register(entry)
        return entry


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    for name in (
        "BURROW_RUNTIME_TOKEN_FILE",
        "SUITE_RUNTIME_TOKEN_FILE",
        "BURROW_TRUSTED_USER_IDS",
        "SUITE_TRUSTED_USER_IDS",
        "SUITE_URL",
        "SUITE_RUNTIME_ID",
        "SUITE_RUNTIME_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("BURROW_URL", "wss://burrow.example/runtime/ws")
    monkeypatch.setenv("BURROW_RUNTIME_ID", "rt-commands")
    monkeypatch.setenv("BURROW_RUNTIME_TOKEN", "tok-commands-SENTINEL")
    monkeypatch.setenv("BURROW_TRUSTED_USER_IDS", OWNER)
    register(_Ctx())


@pytest.fixture
def adapter() -> BurrowAdapter:
    return BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": "wss://burrow.example/runtime/ws", **FAST})
    )


_ids = itertools.count()


def chat(content, author=OWNER_NAME, **message):
    # A fresh message_id per call: the adapter dedupes on it.
    return {
        "signal": {
            "reason": "mention",
            "space_id": "sp-dm",
            "message_id": f"m-cmd-{next(_ids)}",
            "agent_id": "agent-self",
        },
        "message": {"content": content, "author": author, **message},
    }


def owner(content):
    return chat(content, author_type="user", author_user_id=OWNER)


NONCE_OPEN = re.compile(rf'^<{TAG} nonce="([0-9a-f]{{32}})"')


def wrapped_with_nonce(text: str) -> bool:
    m = NONCE_OPEN.match(text)
    return bool(m) and text.rstrip().endswith(f'</{TAG} nonce="{m.group(1)}">')


def owner_framed(text: str) -> bool:
    return text.startswith("[Burrow message from your owner ")


def command_name(event) -> str:
    name = event.get_command()
    assert name is not None
    return resolve_command(name).name


# ── allowed: a trusted owner's exact command ─────────────────────────────


@pytest.mark.parametrize(
    "body, expected_text, expected_command",
    [
        ("/new", "/new", "new"),
        ("/reset", "/reset", "new"),  # Hermes's alias of /new
        ("/new name", "/new name", "new"),
        ("  /new name  ", "/new name", "new"),
        ("/model", "/model", "model"),
        ("/model some-id", "/model some-id --session", "model"),
        ("/model some-id --provider p", "/model some-id --provider p --session", "model"),
        ("/model some-id --session", "/model some-id --session", "model"),
        ("/model some-id --once", "/model some-id --once", "model"),
        ("/model --provider p", "/model --provider p --session", "model"),
        ("/model vendor/some-id", "/model vendor/some-id --session", "model"),
    ],
)
def test_owner_command_runs(adapter, body, expected_text, expected_command):
    event = adapter.build_event(owner(body))
    assert event.allow_gateway_control is True
    assert event.is_command()
    assert event.text == expected_text
    assert command_name(event) == expected_command
    # Hermes 1.0's native admission refuses any metadata key.
    assert not event.metadata
    assert event.user_id is not None and event.source.chat_id == "sp-dm"


@pytest.mark.parametrize(
    "body",
    [
        "/model some-id",
        "/model some-id --provider p",
        "/model --provider p",
        "/model some-id --once",
        "/model reset",
    ],
)
def test_relayed_model_switch_is_never_global(adapter, body):
    """Hermes's own parser on the event's own args: session (or one turn), never
    global, and no parse error, so Hermes reaches resolve_persist_behavior with
    an explicit opt-out of persisting."""
    event = adapter.build_event(owner(body))
    assert event.allow_gateway_control is True
    request = parse_model_switch_args(event.get_command_args().strip())
    assert request.errors == ()
    assert request.is_global is False
    if body == "/model reset" and HAS_RESET_VERB:
        # Hermes 1.0's reset verb drops the override, never persists, and
        # refuses any flag, so it is relayed bare.
        assert request.is_reset is True
        assert event.text == "/model reset"
    elif body.endswith("--once"):
        assert request.is_once is True
    else:
        assert request.is_session is True


def test_model_reset_on_a_hermes_without_the_reset_verb_is_session_scoped():
    """Pure: before Hermes 1.0 ``reset`` is a model name, so it gets --session."""
    assert gateway_command("/model reset", model_reset=False) == "/model reset --session"
    assert gateway_command("/model reset", model_reset=True) == "/model reset"
    # 1.0 refuses reset with flags; never relay that combination.
    assert gateway_command("/model reset --session", model_reset=True) is None
    assert gateway_command("/model reset --provider p", model_reset=True) is None


def test_bare_model_lists_models(adapter):
    event = adapter.build_event(owner("/model"))
    request = parse_model_switch_args(event.get_command_args().strip())
    assert not request.target and not request.explicit_provider and request.errors == ()


# ── refused: stays conversation, flag False ──────────────────────────────

OWNER_REFUSED = [
    "/update",
    "/restart",
    "/approve",
    "/always",
    "/stop",
    "/model x --global",
    "/model --runtime codex_app_server",
    "/model x --reasoning high",
    "/model x --refresh",
    "/model x --unknown",
    "/model x —global",  # em dash: Hermes reads it as --global
    "/model x –global",
    "/model x --provider",
    "/model x --provider --global",
    "/model x --session --once",
    "/model x y",
    "/new\n/update",
    "/new\r\n/update",
    "/new@bot",
    "please /new",
    "/newx",
    "//new",
    "new",
]


@pytest.mark.parametrize("body", OWNER_REFUSED)
def test_owner_other_text_stays_conversation(adapter, body):
    event = adapter.build_event(owner(body))
    assert event.allow_gateway_control is False
    assert not event.is_command()
    assert event.get_command() is None
    assert owner_framed(event.text)
    assert gateway_command(body) is None
    assert gateway_command(body, model_reset=True) is None


def test_owner_update_is_not_a_command(adapter):
    """Named for the allowlist mutation probe: an always-true allowlist fails here."""
    event = adapter.build_event(owner("/update"))
    assert event.allow_gateway_control is False
    assert event.get_command() is None


NON_OWNERS = {
    "untrusted_user": {"author_type": "user", "author_user_id": OTHER},
    "agent_author": {"author_type": "agent", "author_agent_id": OWNER},
    "agent_author_with_user_id": {"author_type": "agent", "author_user_id": OWNER},
    "no_author_user_id": {"author_type": "user"},
    "no_identity_fields": {},
}


@pytest.mark.parametrize("who", sorted(NON_OWNERS))
@pytest.mark.parametrize("body", ["/new", "/reset", "/model x", "/model"])
def test_non_owner_commands_stay_wrapped(adapter, who, body):
    event = adapter.build_event(chat(body, **NON_OWNERS[who]))
    assert event.allow_gateway_control is False
    assert event.get_command() is None
    assert wrapped_with_nonce(event.text)
    assert not owner_framed(event.text)


@pytest.mark.parametrize("body", ["/new", "/model x"])
def test_same_named_user_gets_no_command(adapter, body):
    """The owner's exact display name with a different server-set user id.
    Named for the trust mutation probe: a display-name compare fails here.
    The real owner speaks first, so an adapter that learned the owner's name
    from a verified message and then trusted the name would be caught too."""
    assert adapter.build_event(owner("hello")).allow_gateway_control is False
    event = adapter.build_event(
        chat(body, author=OWNER_NAME, author_type="user", author_user_id=OTHER)
    )
    assert event.allow_gateway_control is False
    assert event.get_command() is None
    assert wrapped_with_nonce(event.text)


def test_no_trusted_list_means_no_commands(monkeypatch):
    monkeypatch.delenv("BURROW_TRUSTED_USER_IDS")
    a = BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": "wss://burrow.example/runtime/ws", **FAST})
    )
    event = a.build_event(owner("/new"))
    assert event.allow_gateway_control is False
    assert wrapped_with_nonce(event.text)


def test_system_event_is_never_a_command(adapter):
    event = adapter.build_event({"signal": {"reason": "system_event", "prompt": "/new"}})
    assert event.allow_gateway_control is False
    assert event.get_command() is None
    assert event.text.startswith("[Burrow system dispatch (") and event.text.endswith("\n/new")


def test_owner_plain_text_is_unchanged(adapter):
    event = adapter.build_event(owner("hello there"))
    assert event.allow_gateway_control is False
    assert owner_framed(event.text) and event.text.endswith("\nhello there")


# ── the /new confirm: approve or cancel from the owner, nothing else ─────


class _FakeSlashConfirm:
    """Stands in for Hermes's slash_confirm module: records every resolve."""

    DEFAULT_TIMEOUT_SECONDS = 300

    def __init__(self):
        self.calls = []

    async def resolve(self, session_key, confirm_id, choice):
        self.calls.append((session_key, confirm_id, choice))
        return f"resolved {choice}"


class _FakeClient:
    joined = True

    def __init__(self):
        self.sent = []

    async def send_reply(self, space_id, content, extras=None):
        self.sent.append((space_id, content))
        return {"message_id": f"m-sent-{len(self.sent)}"}


@pytest.fixture
def confirm(adapter, monkeypatch):
    """An adapter that has rendered a confirm in sp-dm, with the resolver and
    the gateway hand-off recorded instead of run."""
    fake = _FakeSlashConfirm()
    monkeypatch.setattr(adapter_mod, "slash_confirm_module", lambda: fake)
    adapter.client = _FakeClient()
    handled = []

    async def handle_message(event):
        handled.append(event)

    adapter.handle_message = handle_message
    return adapter, fake, handled


async def _render(adapter):
    result = await adapter.send_slash_confirm(
        chat_id="sp-dm", title="/new", message="Hermes text", session_key="sk-1", confirm_id="7"
    )
    assert result.success
    return result


async def test_send_slash_confirm_offers_approve_and_cancel_only(confirm):
    adapter, _fake, _handled = confirm
    await _render(adapter)
    ((space, text),) = adapter.client.sent
    assert space == "sp-dm"
    assert "approve" in text and "cancel" in text
    assert "always" not in text.lower()


@pytest.mark.parametrize(
    "body, choice",
    [("approve", "once"), ("/approve", "once"), ("cancel", "cancel"), ("/cancel", "cancel")],
)
async def test_owner_answer_resolves_the_pending_confirm(confirm, body, choice):
    adapter, fake, handled = confirm
    await _render(adapter)
    await adapter._on_attention(owner(body))
    assert fake.calls == [("sk-1", "7", choice)]
    assert handled == []  # never a gateway event
    assert adapter.client.sent[-1] == ("sp-dm", f"resolved {choice}")
    # Resolved once: a second answer is plain conversation.
    await adapter._on_attention(owner(body))
    assert len(fake.calls) == 1
    (event,) = handled
    assert event.allow_gateway_control is False


async def test_owner_always_is_not_an_answer(confirm):
    adapter, fake, handled = confirm
    await _render(adapter)
    await adapter._on_attention(owner("always"))
    assert fake.calls == []
    (event,) = handled
    assert event.allow_gateway_control is False
    assert owner_framed(event.text)


@pytest.mark.parametrize("who", sorted(NON_OWNERS))
async def test_non_owner_approve_does_not_resolve(confirm, who):
    adapter, fake, handled = confirm
    await _render(adapter)
    await adapter._on_attention(chat("approve", **NON_OWNERS[who]))
    assert fake.calls == []
    (event,) = handled
    assert event.allow_gateway_control is False
    assert wrapped_with_nonce(event.text)


async def test_untrusted_approve_does_not_resolve(confirm):
    """Named for the third mutation probe: resolving without the trust check
    fails here."""
    adapter, fake, handled = confirm
    await _render(adapter)
    await adapter._on_attention(chat("approve", author_type="user", author_user_id=OTHER))
    assert fake.calls == []
    assert len(handled) == 1 and wrapped_with_nonce(handled[0].text)


async def test_same_named_user_approve_does_not_resolve(confirm):
    adapter, fake, handled = confirm
    await _render(adapter)
    await adapter._on_attention(
        chat("approve", author=OWNER_NAME, author_type="user", author_user_id=OTHER)
    )
    assert fake.calls == []
    assert wrapped_with_nonce(handled[0].text)


async def test_approve_with_no_pending_confirm_is_conversation(confirm):
    adapter, fake, handled = confirm
    await adapter._on_attention(owner("approve"))
    assert fake.calls == []
    (event,) = handled
    assert event.allow_gateway_control is False
    assert owner_framed(event.text)


async def test_a_confirm_in_another_chat_is_not_answered(confirm):
    adapter, fake, handled = confirm
    await _render(adapter)
    msg = owner("approve")
    msg["signal"]["space_id"] = "sp-other"
    await adapter._on_attention(msg)
    assert fake.calls == []
    assert len(handled) == 1


async def test_a_stale_confirm_is_dropped(confirm, monkeypatch):
    adapter, fake, handled = confirm
    await _render(adapter)
    later = adapter_mod.time.time() + _FakeSlashConfirm.DEFAULT_TIMEOUT_SECONDS + 1
    monkeypatch.setattr(adapter_mod.time, "time", lambda: later)
    await adapter._on_attention(owner("approve"))
    assert fake.calls == []
    assert len(handled) == 1 and owner_framed(handled[0].text)
    assert "sp-dm" not in adapter._confirms


async def test_build_event_returns_none_for_an_answer(confirm):
    adapter, fake, _handled = confirm
    await _render(adapter)
    assert adapter.build_event(owner("approve")) is None
    # build_event alone never resolves; _on_attention does.
    assert fake.calls == []


def test_the_resolver_import_works_on_this_hermes():
    """Both pinned Hermes trees expose a resolver (approval.slash_confirm at
    1.0, tools.slash_confirm before)."""
    module = adapter_mod.slash_confirm_module()
    assert module is not None
    assert callable(module.resolve)
    assert isinstance(module.DEFAULT_TIMEOUT_SECONDS, int | float)
