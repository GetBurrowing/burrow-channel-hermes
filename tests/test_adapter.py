"""BurrowAdapter against the REAL hermes-agent gateway and the fake Phoenix server.

``handle_message`` is stubbed (it spawns a Hermes agent turn); everything else
is Hermes's own code: BasePlatformAdapter, SendResult, MessageEvent,
PlatformEntry, and for progressive reveal the real GatewayStreamConsumer.
"""

import asyncio
import base64
import logging

import pytest
from conftest import FAST, hermes_turn_end

try:
    from gateway.config import PlatformConfig
    from gateway.platform_registry import PlatformEntry, platform_registry
    from gateway.stream_consumer import GatewayStreamConsumer, StreamConsumerConfig
except ImportError as exc:  # pragma: no cover - a message, not a skip
    raise ImportError(
        "the adapter tests need hermes-agent's gateway package: set HERMES_AGENT_SRC to a "
        "hermes-agent checkout (see tests/conftest.py)"
    ) from exc

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel import config as config_mod
from hermes_burrow_channel.adapter import (
    NO_SPACE_CHAT,
    PLATFORM_NAME,
    SYSTEM_USER,
    BurrowAdapter,
    register,
)

TOKEN = "tok-adapter-SENTINEL-01a0d6c5"
AT = chr(64)


class FakeCtx:
    """Stands in for Hermes's PluginContext; builds a REAL PlatformEntry, so an
    unknown kwarg raises TypeError exactly as ctx.register_platform would."""

    def __init__(self):
        self.kwargs = None

    def register_platform(self, **kwargs):
        self.kwargs = kwargs
        entry = PlatformEntry(source="plugin", plugin_name="burrow-platform", **kwargs)
        platform_registry.register(entry)
        return entry


@pytest.fixture(autouse=True)
def hermes_env(monkeypatch, tmp_path):
    # Each test starts with no token held from an earlier test's register().
    # The deprecation warnings are once per process; each test starts fresh.
    monkeypatch.setattr(config_mod, "_WARNED", set())
    for key in list(__import__("os").environ):
        if key.startswith(("SUITE_", "BURROW_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "locks"))
    # An old (v0.2.0) host: SUITE_ names only. Every test below that does not
    # say otherwise runs the deprecated-name path.
    monkeypatch.setenv("SUITE_RUNTIME_ID", "rt-01a0d6c5")
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN", TOKEN)
    ctx = FakeCtx()
    register(ctx)
    return ctx


def make_adapter(url: str, **extra) -> BurrowAdapter:
    return BurrowAdapter(PlatformConfig(enabled=True, extra={"url": url, **FAST, **extra}))


@pytest.fixture
async def live(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    adapter = make_adapter(server.url)
    events = []

    async def capture(event):
        events.append(event)

    adapter.handle_message = capture
    assert await adapter.connect() is True
    adapter.events = events
    try:
        yield adapter
    finally:
        await adapter.disconnect()


def chat_attention(message_id="m-1", content="hello", **signal):
    return {
        "signal": {
            "reason": "mention",
            "space_id": "sp-1",
            "message_id": message_id,
            "agent_id": "agent-self",
            **signal,
        },
        "message": {"content": content, "author": "Ryan"},
    }


async def settle():
    await asyncio.sleep(0.1)


# ── registration ──────────────────────────────────────────────────────────


def test_register_uses_real_platform_entry_kwargs(hermes_env):
    kw = hermes_env.kwargs
    assert kw["name"] == "burrow"
    # The spelling the host sets; the new name where it sets neither.
    assert kw["required_env"] == ["BURROW_URL", "SUITE_RUNTIME_ID", "BURROW_RUNTIME_TOKEN_FILE"]
    assert kw["allowed_users_env"] == "BURROW_ALLOWED_USERS"
    assert kw["allow_all_env"] == "BURROW_ALLOW_ALL_USERS"
    assert kw["cron_deliver_env_var"] == "BURROW_HOME_CHANNEL"
    assert kw["label"] == "Burrow"
    for fn in ("check_fn", "validate_config", "is_connected", "env_enablement_fn"):
        assert callable(kw[fn])
    hint = kw["platform_hint"]
    assert "Burrow space" in hint and "markdown" in hint
    assert "mention" in hint and "add that agent to the space" in hint
    assert AT + "[" not in hint


def test_env_enablement_never_seeds_the_token(monkeypatch):
    monkeypatch.setenv("SUITE_URL", "wss://suite.example/runtime/ws")
    monkeypatch.setenv("SUITE_RECONNECT_MIN_MS", "1500")
    seed = adapter_mod._env_enablement()
    assert seed["url"] == "wss://suite.example/runtime/ws"
    assert seed["runtime_id"] == "rt-01a0d6c5"
    assert seed["reconnect_min_ms"] == 1500
    assert TOKEN not in repr(seed)
    cfg = PlatformConfig(enabled=True, extra=seed)
    adapter = BurrowAdapter(cfg)
    assert adapter.burrow_config.token == TOKEN  # read from the secret store
    assert TOKEN not in repr(cfg.to_dict())  # and never lands in the serialised config


def test_missing_token_fails_connect_without_naming_values(monkeypatch):
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    adapter = make_adapter("wss://suite.example/runtime/ws")
    assert asyncio.run(adapter.connect()) is False
    assert adapter._fatal_error_code == "config_missing"
    assert "token" in adapter._fatal_error_message


# ── the token stays out of os.environ ─────────────────────────────────────


def test_plugin_load_takes_the_token_out_of_os_environ(hermes_env):
    """register() (plugin load) ran in the autouse fixture with the token in
    the environment. Every child Hermes spawns without a scrub inherits
    os.environ (tools/env_probe.py runs `pip --version` that way), so after
    load the variable must be gone."""
    import os

    assert "SUITE_RUNTIME_TOKEN" not in os.environ
    assert adapter_mod._ENV_TOKEN == TOKEN


async def test_client_still_connects_with_the_token_after_load(server, monkeypatch):
    import os

    monkeypatch.setenv("SUITE_URL", server.url)
    assert "SUITE_RUNTIME_TOKEN" not in os.environ
    adapter = make_adapter(server.url)
    assert await adapter.connect() is True
    try:
        assert any(f"token={TOKEN}" in path for path in server.request_paths)
        assert "SUITE_RUNTIME_TOKEN" not in os.environ
    finally:
        await adapter.disconnect()


def _token_file(path, token, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n")
    path.chmod(mode)
    return path


async def test_token_file_named_by_env_is_used_and_never_enters_the_env(
    server, monkeypatch, tmp_path
):
    import os

    file_token = "tok-file-SENTINEL-01a0d6c5"
    tf = _token_file(tmp_path / "tok", file_token)
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN_FILE", str(tf))
    monkeypatch.setenv("SUITE_URL", server.url)
    adapter = make_adapter(server.url)
    assert adapter.burrow_config.token == file_token
    assert await adapter.connect() is True
    try:
        assert any(f"token={file_token}" in path for path in server.request_paths)
        assert file_token not in "".join(os.environ.values())
    finally:
        await adapter.disconnect()


def test_default_token_file_under_hermes_home(monkeypatch, tmp_path):
    monkeypatch.setenv("SUITE_URL", "wss://suite.example/runtime/ws")
    from hermes_burrow_channel.config import TOKEN_FILE_RELPATH

    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    _token_file(tmp_path / "hermes" / TOKEN_FILE_RELPATH, "tok-default-01a0d6c5")
    adapter = make_adapter("wss://suite.example/runtime/ws")
    assert adapter.burrow_config.token == "tok-default-01a0d6c5"
    assert adapter_mod.check_requirements() is True


def test_group_readable_token_file_is_refused_without_its_content(monkeypatch, tmp_path):
    monkeypatch.setenv("SUITE_URL", "wss://suite.example/runtime/ws")
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    tf = _token_file(tmp_path / "tok", "tok-loose-01a0d6c5", mode=0o640)
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN_FILE", str(tf))
    adapter = make_adapter("wss://suite.example/runtime/ws")
    assert adapter.burrow_config is None
    assert "chmod 600" in adapter._config_error
    assert "tok-loose-01a0d6c5" not in adapter._config_error
    assert adapter_mod.check_requirements() is False


def test_env_token_is_not_borrowed_inside_a_secondary_profile_scope(monkeypatch):
    """The value taken out of os.environ is the LAUNCH profile's; a
    multiplexed secondary profile must never fall back to it."""
    monkeypatch.setattr(adapter_mod, "profile_scoped", lambda: True)
    adapter = make_adapter("wss://suite.example/runtime/ws")
    assert adapter.burrow_config is None and "token" in adapter._config_error


# ── inbound ───────────────────────────────────────────────────────────────


async def test_attention_becomes_one_message_event(live, server):
    payload = chat_attention(task_id="t-01a0d6c5")
    await server.push("attention", payload)
    await settle()
    (event,) = live.events
    header = event.text.split("\n")[0]
    for key, value in [
        ("space_id", "sp-1"),
        ("message_id", "m-1"),
        ("task_id", "t-01a0d6c5"),
        ("reason", "mention"),
        ("author", "Ryan"),
    ]:
        assert f'{key}="{value}"' in header
    assert event.text.split("\n")[2] == "hello"
    assert event.source.chat_id == "sp-1"
    assert event.source.platform.value == PLATFORM_NAME
    assert event.message_id == "m-1"
    assert event.user_name == "Ryan"
    assert event.raw_message == payload
    assert event.allow_gateway_control is False
    assert event.raw_message["signal"]["task_id"] == "t-01a0d6c5"
    # Hermes 1.0 native admission refuses any non-WhatsApp metadata key.
    assert not event.metadata


async def test_system_event_with_no_message_yields_the_prompt(live, server):
    await server.push(
        "attention",
        {
            "signal": {
                "reason": "system_event",
                "responsibility_key": "execution",
                "task_id": "t-2",
                "prompt": "Run stage 3.",
                "metadata": {"space_id": "sp-exec", "task_id": "t-2"},
            }
        },
    )
    await settle()
    (event,) = live.events
    assert event.text.split("\n")[2] == "Run stage 3."
    assert event.source.chat_id == "sp-exec"  # reply target from metadata
    assert event.user_id == SYSTEM_USER
    assert event.text.split("\n")[0] == (
        "[Burrow system dispatch (reason system_event, responsibility_key execution, task_id t-2)]"
    )


async def test_self_authored_messages_are_dropped(live, server):
    server.replies["reply"] = ("ok", {"message_id": "m-own", "space_id": "sp-1"})
    result = await live.send("sp-1", "I said this")
    assert result.success and result.message_id == "m-own"
    await server.push("attention", chat_attention(message_id="m-own", content="I said this"))
    echoed = chat_attention(message_id="m-echo", content="me again")
    echoed["message"]["author_id"] = "agent-self"
    await server.push("attention", echoed)
    await server.push("attention", chat_attention(message_id="m-other", content="someone else"))
    await settle()
    assert [e.message_id for e in live.events] == ["m-other"]


async def test_hermes_dedupe_outlives_the_client_window(server, monkeypatch):
    monkeypatch.setenv("SUITE_URL", server.url)
    adapter = make_adapter(server.url, dedupe_window_ms=20)
    events = []

    async def capture(event):
        events.append(event)

    adapter.handle_message = capture
    assert await adapter.connect()
    try:
        await server.push("attention", chat_attention())
        await asyncio.sleep(0.1)  # past the client's 20 ms window
        await server.push("attention", chat_attention())
        await settle()
        assert len(events) == 1
    finally:
        await adapter.disconnect()


async def test_content_less_attention_is_dropped(live, server):
    await server.push("attention", {"signal": {"reason": "system_event"}})
    await settle()
    assert live.events == []


async def test_meeting_transcripts_are_declined_not_acked(live, server):
    await server.push("meeting_transcript", {"segment_id": "seg-1", "room_name": "r", "text": "hi"})
    await settle()
    assert live.events == []
    assert server.events("meeting_transcript_ack") == []


# ── outbound ──────────────────────────────────────────────────────────────


async def test_send_is_an_acked_reply(live, server):
    server.replies["reply"] = ("ok", {"message_id": "msg-9", "space_id": "sp-1"})
    result = await live.send("sp-1", "**hi**")
    assert result.success and result.message_id == "msg-9"
    ((_, frame),) = server.events("reply")
    assert frame[4] == {"space_id": "sp-1", "content": "**hi**"}


@pytest.mark.parametrize("recoverable", [True, False])
async def test_refused_send_is_a_send_result_not_an_exception(live, server, recoverable):
    server.replies["reply"] = ("error", {"error": "not a participant", "recoverable": recoverable})
    result = await live.send("sp-1", "hi")
    assert not result.success
    assert result.error == "not a participant"
    assert result.retryable is recoverable


async def test_no_space_dispatch_refuses_to_reply(live, server):
    result = await live.send(NO_SPACE_CHAT, "hi")
    assert not result.success and "no space" in result.error
    assert server.events("reply") == []


async def test_typing_true_then_false(live, server):
    await live.send_typing("sp-1")
    await live.stop_typing("sp-1")
    await server.wait_for(lambda: len(server.events("typing")) == 2)
    assert [f[4] for _, f in server.events("typing")] == [
        {"space_id": "sp-1", "typing": True},
        {"space_id": "sp-1", "typing": False},
    ]


async def test_media_goes_out_as_reply_with_media(live, server, tmp_path):
    doc = tmp_path / "report.pdf"
    doc.write_bytes(b"%PDF-1.7 small")
    result = await live.send_document("sp-1", str(doc), caption="the report")
    assert result.success, result.error
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n")
    assert (await live.send_image_file("sp-1", str(img))).success
    data_url = "data:image/png;base64," + base64.b64encode(b"\x89PNGdata").decode()
    assert (await live.send_image("sp-1", data_url, caption="inline")).success
    frames = [f[4] for _, f in server.events("reply_with_media")]
    assert frames[0]["content"] == "the report"
    assert frames[0]["attachments"] == [
        {
            "filename": "report.pdf",
            "content_type": "application/pdf",
            "data": base64.b64encode(b"%PDF-1.7 small").decode(),
        }
    ]
    assert frames[1]["attachments"][0]["content_type"] == "image/png"
    assert frames[2]["attachments"][0]["data"] == base64.b64encode(b"\x89PNGdata").decode()


async def test_media_over_10_mib_is_refused_with_a_send_result(live, server, tmp_path):
    big = tmp_path / "big.bin"
    with big.open("wb") as fh:
        fh.truncate(10 * 1024 * 1024 + 1)
    result = await live.send_document("sp-1", str(big))
    assert not result.success
    assert result.error_kind == "too_long" and "10 MiB" in result.error
    # Core measures the BASE64 length against div(10 MiB * 4, 3), so exactly
    # 10 MiB is refused and 10 MiB - 1 byte is the largest file it accepts.
    exact = tmp_path / "exact.bin"
    with exact.open("wb") as fh:
        fh.truncate(10 * 1024 * 1024)
    assert not (await live.send_document("sp-1", str(exact))).success
    largest = tmp_path / "largest.bin"
    with largest.open("wb") as fh:
        fh.truncate(10 * 1024 * 1024 - 1)
    assert (await live.send_document("sp-1", str(largest))).success
    assert len(server.events("reply_with_media")) == 1


async def test_streamed_response_is_one_chunk_id_ending_done_true(live, server):
    """Drive Hermes's real GatewayStreamConsumer through the adapter."""
    consumer = GatewayStreamConsumer(
        live, "sp-1", StreamConsumerConfig(edit_interval=0.01, buffer_threshold=1)
    )
    task = asyncio.create_task(consumer.run())
    for piece in ["Hello there, ", "this answer ", "is streamed ", "in pieces."]:
        consumer.on_delta(piece)
        await asyncio.sleep(0.05)
    final = "Hello there, this answer is streamed in pieces."
    consumer.finish(final)
    await asyncio.wait_for(task, 5)
    # Hermes ends the turn (the native lane holds the answer until then).
    await hermes_turn_end(live, "sp-1")
    await server.wait_for(lambda: any(f[4]["done"] for _, f in server.events("reply_chunk")))

    chunks = [f[4] for _, f in server.events("reply_chunk")]
    assert len(chunks) >= 2
    assert {c["chunk_id"] for c in chunks} == {chunks[0]["chunk_id"]}  # exactly one chunk_id
    assert [c["done"] for c in chunks] == [False] * (len(chunks) - 1) + [True]
    assert chunks[-1]["text"] == final
    # Persisted once, before the bubble is removed.
    replies = server.events("reply")
    assert [f[4]["content"] for _, f in replies] == [final]
    order = [f[3] for _, f in server.frames if f[3] in ("reply", "reply_chunk")]
    assert order[-2:] == ["reply", "reply_chunk"]


async def test_non_streamed_send_is_a_plain_reply(live, server):
    consumer = GatewayStreamConsumer(live, "sp-1", StreamConsumerConfig(edit_interval=0.01))
    # The whole answer arrives before the first tick: the consumer's first
    # frame is its finalize. The native lane shows it while it waits for the
    # turn to end, then persists it once and closes that bubble.
    consumer.on_delta("short answer")
    consumer.finish("short answer")
    task = asyncio.create_task(consumer.run())
    await asyncio.wait_for(task, 5)
    await hermes_turn_end(live, "sp-1")
    await settle()
    assert [f[4]["content"] for _, f in server.events("reply")] == ["short answer"]
    chunks = [f[4] for _, f in server.events("reply_chunk")]
    assert [(c["text"], c["done"]) for c in chunks] == [
        ("short answer", False),
        ("short answer", True),
    ]


async def test_finalized_stream_is_idempotent_and_never_reposts(live, server):
    opened = await live.send("sp-1", "draft", metadata={"expect_edits": True})
    handle = opened.message_id
    assert (await live.edit_message("sp-1", handle, "final", finalize=True)).success
    again = await live.edit_message("sp-1", handle, "final", finalize=True)
    assert again.success
    changed = await live.edit_message("sp-1", handle, "different", finalize=True)
    assert not changed.success
    assert [f[4]["content"] for _, f in server.events("reply")] == ["final"]


async def test_failed_finalize_leaves_the_stream_open(live, server):
    server.replies["reply"] = ("error", {"error": "db down", "recoverable": True})
    opened = await live.send("sp-1", "draft", metadata={"expect_edits": True})
    result = await live.edit_message("sp-1", opened.message_id, "final", finalize=True)
    assert not result.success and result.retryable
    await settle()
    assert all(not f[4]["done"] for _, f in server.events("reply_chunk"))


# ── in_reply_to_message_id (task 01a0d8de) ────────────────────────────────

MSG_ID = "01a0d8de-aaaa-7001-9246-3f8fe86630f6"


async def test_send_with_a_suite_reply_to_forwards_in_reply_to(live, server):
    server.replies["reply"] = ("ok", {"message_id": "msg-9", "space_id": "sp-1"})
    assert (await live.send("sp-1", "hi", reply_to=MSG_ID)).success
    ((_, frame),) = server.events("reply")
    assert frame[4] == {"space_id": "sp-1", "content": "hi", "in_reply_to_message_id": MSG_ID}


@pytest.mark.parametrize("reply_to", [None, "", "m-1", "chunk:" + MSG_ID, MSG_ID + "x", 7])
async def test_non_suite_reply_to_is_not_forwarded(live, server, reply_to):
    # The positive control for the case above: a send that always wrote the key
    # (or wrote whatever reply_to held) fails here.
    assert (await live.send("sp-1", "hi", reply_to=reply_to)).success
    ((_, frame),) = server.events("reply")
    assert frame[4] == {"space_id": "sp-1", "content": "hi"}


async def test_stream_finalise_reply_carries_the_reply_to_from_the_opening_send(live, server):
    opened = await live.send("sp-1", "draft", reply_to=MSG_ID, metadata={"expect_edits": True})
    assert (await live.edit_message("sp-1", opened.message_id, "more")).success
    assert (await live.edit_message("sp-1", opened.message_id, "final", finalize=True)).success
    await server.wait_for(lambda: any(f[4]["done"] for _, f in server.events("reply_chunk")))
    ((_, reply),) = server.events("reply")
    assert reply[4] == {
        "space_id": "sp-1",
        "content": "final",
        "in_reply_to_message_id": MSG_ID,
    }
    # The ephemeral chunk pushes are unchanged: no annotation.
    for _, f in server.events("reply_chunk"):
        assert "in_reply_to_message_id" not in f[4]


async def test_real_stream_consumer_anchors_the_persisted_reply(live, server):
    """Hermes's own GatewayStreamConsumer, given the inbound message id as its
    reply anchor, ends in one persisted reply that carries it."""
    consumer = GatewayStreamConsumer(
        live,
        "sp-1",
        StreamConsumerConfig(edit_interval=0.01, buffer_threshold=1),
        initial_reply_to_id=MSG_ID,
    )
    task = asyncio.create_task(consumer.run())
    for piece in ["Hello there, ", "this answer ", "is streamed."]:
        consumer.on_delta(piece)
        await asyncio.sleep(0.05)
    final = "Hello there, this answer is streamed."
    consumer.finish(final)
    await asyncio.wait_for(task, 5)
    # Hermes ends the turn (the native lane holds the answer until then).
    await hermes_turn_end(live, "sp-1")
    await server.wait_for(lambda: any(f[4]["done"] for _, f in server.events("reply_chunk")))
    replies = [f[4] for _, f in server.events("reply")]
    assert replies == [{"space_id": "sp-1", "content": final, "in_reply_to_message_id": MSG_ID}]


# ── token hygiene at the adapter boundary ─────────────────────────────────


async def test_malformed_suite_url_fails_connect_without_the_token(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("SUITE_URL", "ftp://suite.example/runtime/ws")
    adapter = make_adapter("ftp://suite.example/runtime/ws")
    assert await adapter.connect() is False
    assert adapter._fatal_error_code == "invalid_url"
    assert TOKEN not in adapter._fatal_error_message
    assert "SUITE_URL" in adapter._fatal_error_message
    assert all(TOKEN not in r.getMessage() for r in caplog.records)


# ── BURROW_* first, SUITE_* fallback: the names Hermes reads itself ───────
#
# Hermes takes ONE env name each for the allowlist, the allow-all switch and
# the cron home channel, and reads it live on every message
# (gateway/authz_mixin.py _principal_authorized, cron/scheduler_delivery.py).
# Measured at fdec926e: registering BURROW_ALLOWED_USERS on a host that sets
# only SUITE_ALLOWED_USERS=Ryan denies Ryan AND everyone else (the allowlist is
# read as empty, then default-deny), and SUITE_ALLOW_ALL_USERS=true stops
# admitting anyone. register() therefore passes the spelling the host sets.


def _authorized(user_id: str) -> bool:
    """The REAL gateway authorization verdict for a Burrow DM from user_id,
    against whatever burrow entry is registered now."""
    from gateway.authz_mixin import GatewayAuthorizationMixin
    from gateway.config import Platform
    from gateway.session import SessionSource

    gate = object.__new__(GatewayAuthorizationMixin)
    gate.pairing_store = None
    source = SessionSource(
        platform=Platform(PLATFORM_NAME),
        chat_id="sp-1",
        chat_type="dm",
        user_id=user_id,
        user_name=user_id,
        is_bot=False,
    )
    return gate._is_user_authorized(source)


def _register_with(monkeypatch, **env) -> dict:
    for key in ("GATEWAY_ALLOWED_USERS", "GATEWAY_ALLOW_ALL_USERS"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ctx = FakeCtx()
    register(ctx)
    return ctx.kwargs


def test_suite_allowed_users_only_still_gates_against_the_real_gateway(monkeypatch):
    kw = _register_with(monkeypatch, SUITE_ALLOWED_USERS="Ryan")
    assert kw["allowed_users_env"] == "SUITE_ALLOWED_USERS"
    assert _authorized("Ryan") is True  # listed: admitted (the naive rename denies this)
    assert _authorized("Mallory") is False  # not listed: denied


def test_burrow_allowed_users_only_gates(monkeypatch):
    kw = _register_with(monkeypatch, BURROW_ALLOWED_USERS="Ryan")
    assert kw["allowed_users_env"] == "BURROW_ALLOWED_USERS"
    assert _authorized("Ryan") is True
    assert _authorized("Mallory") is False


def test_burrow_allowed_users_wins_over_suite(monkeypatch):
    _register_with(monkeypatch, BURROW_ALLOWED_USERS="Ryan", SUITE_ALLOWED_USERS="Mallory")
    assert _authorized("Ryan") is True
    assert _authorized("Mallory") is False


def test_no_allowlist_at_all_denies(monkeypatch):
    kw = _register_with(monkeypatch)
    assert kw["allowed_users_env"] == "BURROW_ALLOWED_USERS"
    assert _authorized("Ryan") is False


def test_suite_allow_all_users_only_still_admits(monkeypatch):
    kw = _register_with(monkeypatch, SUITE_ALLOW_ALL_USERS="true")
    assert kw["allow_all_env"] == "SUITE_ALLOW_ALL_USERS"
    assert _authorized("Mallory") is True


def test_burrow_allow_all_users_wins_over_suite(monkeypatch):
    kw = _register_with(monkeypatch, BURROW_ALLOW_ALL_USERS="false", SUITE_ALLOW_ALL_USERS="true")
    assert kw["allow_all_env"] == "BURROW_ALLOW_ALL_USERS"
    assert _authorized("Mallory") is False


def test_the_naive_rename_would_lock_out_a_suite_only_host(monkeypatch):
    """Positive control for the gate tests: the trap is real at fdec926e. A
    registry entry naming BURROW_ALLOWED_USERS on a SUITE_-only host denies
    the listed user, so a passing test above discriminates the two designs."""
    _register_with(monkeypatch, SUITE_ALLOWED_USERS="Ryan")
    entry = platform_registry.get(PLATFORM_NAME)
    entry.allowed_users_env = "BURROW_ALLOWED_USERS"
    try:
        assert _authorized("Ryan") is False
    finally:
        entry.allowed_users_env = "SUITE_ALLOWED_USERS"


def test_home_channel_name_follows_the_spelling_set(monkeypatch):
    kw = _register_with(monkeypatch, SUITE_HOME_CHANNEL="sp-home")
    assert kw["cron_deliver_env_var"] == "SUITE_HOME_CHANNEL"
    kw = _register_with(monkeypatch, BURROW_HOME_CHANNEL="sp-new")
    assert kw["cron_deliver_env_var"] == "BURROW_HOME_CHANNEL"


def test_required_env_declares_every_spelling_the_host_sets(monkeypatch):
    """A `hermes profile create --clone` strips the names an adapter declares,
    one by one (hermes_cli/profile_channels.py). install.sh writes both
    spellings, so both are declared, or a clone keeps SUITE_URL and dials the
    source's runtime."""
    kw = _register_with(
        monkeypatch,
        BURROW_URL="wss://b.example/runtime/ws",
        SUITE_URL="wss://b.example/runtime/ws",
        BURROW_RUNTIME_ID="rt-01a0d6c5",
        BURROW_RUNTIME_TOKEN_FILE="/x",
        SUITE_RUNTIME_TOKEN_FILE="/x",
    )
    assert kw["required_env"] == [
        "BURROW_URL",
        "SUITE_URL",
        "BURROW_RUNTIME_ID",
        "SUITE_RUNTIME_ID",
        "BURROW_RUNTIME_TOKEN_FILE",
        "SUITE_RUNTIME_TOKEN_FILE",
    ]


def test_a_profile_clone_strips_both_spellings(monkeypatch, tmp_path):
    """Hermes's own clone stripper, against the entry register() made."""
    from hermes_cli.profile_channels import ChannelKeyIndex, strip_channel_env_file

    both = {
        "BURROW_URL": "wss://b.example/runtime/ws",
        "SUITE_URL": "wss://b.example/runtime/ws",
        "BURROW_RUNTIME_ID": "rt-1",
        "SUITE_RUNTIME_ID": "rt-1",
        "BURROW_RUNTIME_TOKEN_FILE": "/x",
        "SUITE_RUNTIME_TOKEN_FILE": "/x",
    }
    _register_with(monkeypatch, **both)
    dotenv = tmp_path / "clone.env"
    dotenv.write_text("OPENAI_API_KEY=k\n" + "".join(f"{k}={v}\n" for k, v in both.items()))
    removed = strip_channel_env_file(dotenv, ChannelKeyIndex())
    assert sorted(removed.get(PLATFORM_NAME, [])) == sorted(both)
    assert dotenv.read_text() == "OPENAI_API_KEY=k\n"


def test_env_enablement_reads_burrow_first_then_suite(monkeypatch):
    monkeypatch.setenv("SUITE_URL", "wss://old.example/runtime/ws")
    monkeypatch.setenv("SUITE_RECONNECT_MIN_MS", "1000")
    monkeypatch.setenv("SUITE_HOME_CHANNEL", "sp-old")
    seed = adapter_mod._env_enablement()
    assert seed["url"] == "wss://old.example/runtime/ws"
    assert seed["reconnect_min_ms"] == 1000
    assert seed["home_channel"]["chat_id"] == "sp-old"

    monkeypatch.setenv("BURROW_URL", "wss://new.example/runtime/ws")
    monkeypatch.setenv("BURROW_RUNTIME_ID", "rt-new")
    monkeypatch.setenv("BURROW_RECONNECT_MIN_MS", "4000")
    monkeypatch.setenv("BURROW_HOME_CHANNEL", "sp-new")
    seed = adapter_mod._env_enablement()
    assert seed["url"] == "wss://new.example/runtime/ws"
    assert seed["runtime_id"] == "rt-new"
    assert seed["reconnect_min_ms"] == 4000
    assert seed["home_channel"]["chat_id"] == "sp-new"


def test_env_enablement_needs_a_url_under_either_name(monkeypatch):
    assert adapter_mod._env_enablement() is None  # runtime id only
    monkeypatch.setenv("BURROW_URL", "wss://new.example/runtime/ws")
    assert adapter_mod._env_enablement()["runtime_id"] == "rt-01a0d6c5"


def test_burrow_env_token_wins_and_both_leave_os_environ(monkeypatch):
    import os

    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN", "tok-old-01a14b9f")
    monkeypatch.setenv("BURROW_RUNTIME_TOKEN", "tok-new-01a14b9f")
    assert adapter_mod._take_env_token() == "tok-new-01a14b9f"
    assert "SUITE_RUNTIME_TOKEN" not in os.environ
    assert "BURROW_RUNTIME_TOKEN" not in os.environ


def test_burrow_token_file_wins(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    old = _token_file(tmp_path / "old", "tok-oldfile-01a14b9f")
    new = _token_file(tmp_path / "new", "tok-newfile-01a14b9f")
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN_FILE", str(old))
    monkeypatch.setenv("BURROW_RUNTIME_TOKEN_FILE", str(new))
    adapter = make_adapter("wss://suite.example/runtime/ws")
    assert adapter.burrow_config.token == "tok-newfile-01a14b9f"


def test_agent_id_reads_burrow_first(monkeypatch):
    monkeypatch.setenv("SUITE_AGENT_ID", "agent-old")
    assert make_adapter("wss://suite.example/runtime/ws")._self_ids == {"agent-old"}
    monkeypatch.setenv("BURROW_AGENT_ID", "agent-new")
    assert make_adapter("wss://suite.example/runtime/ws")._self_ids == {"agent-new"}


async def test_both_set_differently_dials_and_joins_the_burrow_values(server, monkeypatch):
    """BURROW_URL / BURROW_RUNTIME_ID / BURROW_RUNTIME_TOKEN win end to end:
    the socket the client opens and the topic it joins."""
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    monkeypatch.setenv("SUITE_URL", "ws://127.0.0.1:9/runtime/ws")  # nothing listens
    monkeypatch.setenv("BURROW_URL", server.url)
    monkeypatch.setenv("SUITE_RUNTIME_ID", "rt-A")
    monkeypatch.setenv("BURROW_RUNTIME_ID", "rt-B")
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN", "tok-A-01a14b9f")
    monkeypatch.setenv("BURROW_RUNTIME_TOKEN", "tok-B-01a14b9f")
    adapter = BurrowAdapter(PlatformConfig(enabled=True, extra={**FAST}))
    assert await adapter.connect() is True
    try:
        assert server.topic == "runtime:rt-B"
        assert any("token=tok-B-01a14b9f" in p for p in server.request_paths)
        assert not any("tok-A-01a14b9f" in p for p in server.request_paths)
    finally:
        await adapter.disconnect()


async def test_suite_only_host_connects_and_warns_once_per_name(server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setenv("SUITE_URL", server.url)
    for _ in range(3):
        adapter = BurrowAdapter(PlatformConfig(enabled=True, extra={**FAST}))
        assert await adapter.connect() is True
        await adapter.disconnect()
        adapter_mod.check_requirements()
    # register() in the autouse fixture (plugin load) is part of the same process.
    records = caplog.get_records("setup") + caplog.records
    lines = [r.getMessage() for r in records if "is deprecated" in r.getMessage()]
    for name in ("SUITE_URL", "SUITE_RUNTIME_ID", "SUITE_RUNTIME_TOKEN"):
        assert sum(line.startswith(f"Burrow: {name} is deprecated") for line in lines) == 1, lines
    assert len(lines) == 3, lines
    assert all(TOKEN not in r.getMessage() for r in records)


async def test_burrow_only_host_connects_without_a_warning(server, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    monkeypatch.delenv("SUITE_RUNTIME_ID")
    monkeypatch.setenv("BURROW_URL", server.url)
    monkeypatch.setenv("BURROW_RUNTIME_ID", "rt-01a0d6c5")
    monkeypatch.setenv("BURROW_RUNTIME_TOKEN", TOKEN)
    ctx = FakeCtx()
    register(ctx)
    adapter = BurrowAdapter(PlatformConfig(enabled=True, extra={**FAST}))
    assert await adapter.connect() is True
    await adapter.disconnect()
    assert not [r for r in caplog.records if "is deprecated" in r.getMessage()]


# ── dispatch receipts (execution.received / execution.delivery_rejected) ──
#
# A dispatch attention (its signal carries `correlation_id` AND `stage_id`)
# gets one `execution_event` frame back: `execution.received` once it is handed
# to Hermes, `execution.delivery_rejected` with a fixed reason code when it is
# dropped. Chat attentions get nothing. The frame never carries message text.

CORRELATION = "0190a0b0-c0d0-7e00-8f00-000000000001"


def dispatch_attention(content="Run stage 3.", correlation_id=CORRELATION, **signal):
    return {
        "signal": {
            "reason": "task_dispatch",
            "task_id": "t-dispatch",
            "space_id": "sp-exec",
            "correlation_id": correlation_id,
            "stage_id": "st-3",
            **signal,
        },
        "context": {"task": {"id": "t-dispatch"}},
        "message": {"content": content, "author": "TaskRouter"},
    }


def execution_events(server):
    return [f[4] for _i, f in server.events("execution_event")]


def assert_no_content(frame, *texts):
    import json as _json

    wire = _json.dumps(frame)
    assert TOKEN not in wire
    for text in texts:
        assert text not in wire


async def test_dispatch_handed_to_hermes_pushes_execution_received(live, server):
    await server.push("attention", dispatch_attention(content="SECRET-BODY do the work"))
    await server.wait_for(lambda: server.events("execution_event"))
    await settle()
    assert len(live.events) == 1
    (frame,) = execution_events(server)
    assert frame["event_type"] == "execution.received"
    assert frame["task_id"] == "t-dispatch"
    assert frame["idempotency_key"] == f"received:{CORRELATION}:rt-01a0d6c5"
    # Exactly the receipt contract's payload keys.
    assert frame["payload"] == {"correlation_id": CORRELATION, "stage_id": "st-3"}
    assert_no_content(frame, "SECRET-BODY")


async def _rejected(server, reason):
    await server.wait_for(lambda: server.events("execution_event"))
    await settle()
    (frame,) = execution_events(server)
    assert frame["event_type"] == "execution.delivery_rejected"
    assert frame["task_id"] == "t-dispatch"
    assert frame["idempotency_key"] == f"rejected:{CORRELATION}:{reason}"
    assert frame["payload"] == {
        "correlation_id": CORRELATION,
        "stage_id": "st-3",
        "reason": reason,
    }
    return frame


async def test_content_less_dispatch_is_rejected_content_less(live, server):
    # No body and nothing on the signal's root to correlate: a reconnect echo
    # shape. The task id is only in metadata, which is enough for the receipt.
    payload = dispatch_attention()
    del payload["message"]
    del payload["signal"]["task_id"]
    payload["signal"]["metadata"] = {"task_id": "t-dispatch"}
    await server.push("attention", payload)
    await _rejected(server, "content_less")
    assert live.events == []


async def test_duplicate_dispatch_in_the_client_window_is_rejected(live, server):
    await server.push("attention", dispatch_attention(content="SECRET-BODY"))
    await server.push("attention", dispatch_attention(content="SECRET-BODY"))
    await server.wait_for(lambda: len(server.events("execution_event")) >= 2)
    await settle()
    assert len(live.events) == 1
    # The client's window drops the copy on the reader, before the handler
    # that sends the receipt runs, so the two frames may arrive in any order.
    frames = sorted(execution_events(server), key=lambda f: f["event_type"])
    assert [f["event_type"] for f in frames] == [
        "execution.delivery_rejected",
        "execution.received",
    ]
    assert frames[0]["payload"]["reason"] == "duplicate_in_window"
    assert frames[0]["idempotency_key"] == f"rejected:{CORRELATION}:duplicate_in_window"
    for frame in frames:
        assert_no_content(frame, "SECRET-BODY")


async def test_second_copy_of_a_dispatch_is_rejected_duplicate_in_window(live, server):
    # The router's chat copy (no correlation id) arrives first; the direct
    # dispatch with the same text is then dropped by the adapter's own dedupe.
    chat_copy = {
        "signal": {"reason": "mention", "space_id": "sp-exec", "task_id": "t-dispatch"},
        "message": {"content": "Run stage 3.", "author": "TaskRouter", "author_type": "system"},
    }
    chat_copy["signal"]["message_id"] = "m-copy"
    await server.push("attention", chat_copy)
    await settle()
    await server.push("attention", dispatch_attention())
    await _rejected(server, "duplicate_in_window")


async def test_self_authored_dispatch_is_rejected_self_authored(live, server):
    payload = dispatch_attention()
    payload["message"]["author_id"] = "agent-self"
    payload["signal"]["agent_id"] = "agent-self"
    await server.push("attention", payload)
    await _rejected(server, "self_authored")
    assert live.events == []


async def test_handler_error_is_rejected_handler_error(live, server):
    async def boom(event):
        raise RuntimeError("SECRET-BODY in the exception")

    live.handle_message = boom
    await server.push("attention", dispatch_attention())
    await server.wait_for(lambda: len(server.events("execution_event")) >= 2)
    await settle()
    frames = execution_events(server)
    assert [f["event_type"] for f in frames] == [
        "execution.received",
        "execution.delivery_rejected",
    ]
    assert frames[1]["payload"] == {
        "correlation_id": CORRELATION,
        "stage_id": "st-3",
        "reason": "handler_error",
    }
    assert frames[1]["idempotency_key"] == f"rejected:{CORRELATION}:handler_error"
    for frame in frames:
        assert_no_content(frame, "SECRET-BODY")


async def test_chat_attention_pushes_no_execution_event(live, server):
    await server.push("attention", chat_attention(task_id="t-chat", stage_id="st-chat"))
    await server.push("attention", {"signal": {"reason": "system_event"}})
    await server.push("attention", chat_attention(message_id="m-2"))
    await server.push("attention", chat_attention(message_id="m-2"))
    await settle()
    await settle()
    assert len(live.events) == 2
    assert server.events("execution_event") == []


async def test_dispatch_without_a_stage_id_pushes_no_execution_event(live, server):
    payload = dispatch_attention()
    del payload["signal"]["stage_id"]
    await server.push("attention", payload)
    await settle()
    assert len(live.events) == 1
    assert server.events("execution_event") == []


async def test_a_failed_receipt_push_never_stops_handle_message(live, server, monkeypatch):
    def broken_send(*_args, **_kwargs):
        raise ConnectionError("socket gone")

    monkeypatch.setattr(live.client, "_send_frame", broken_send)
    await server.push("attention", dispatch_attention())
    await settle()
    assert len(live.events) == 1


async def test_an_older_core_refusing_the_event_type_is_logged_once_at_debug(live, server, caplog):
    caplog.set_level(logging.DEBUG)
    for n in range(2):
        await server.push(
            "attention",
            dispatch_attention(content=f"Run stage {n}.", correlation_id=f"{CORRELATION[:-1]}{n}"),
        )
        await server.wait_for(lambda n=n: len(server.events("execution_event")) > n)
        # Core answers execution_event with a pushed execution_event_ack, not a
        # phx_reply; an older core refuses the unknown event type there.
        await server.push(
            "execution_event_ack",
            {"idempotency_key": "x", "status": "error", "error": ":invalid_event_type"},
        )
        await settle()
    assert len(live.events) == 2
    refusals = [r for r in caplog.records if "execution_event refused" in r.getMessage()]
    assert len(refusals) == 1
    assert refusals[0].levelno == logging.DEBUG
