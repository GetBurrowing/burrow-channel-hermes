"""Every Burrow MessageEvent passes Hermes 1.0's native admission.

Hermes 1.0 (hermes-agent 0d1146454c, gateway/session_envelope.py:45-53) takes a
closed metadata contract: empty metadata, or WhatsApp keys on WhatsApp. Anything
else is refused as invalid_params (clause ``metadata``), so a non-empty
``event.metadata`` from this adapter drops every Burrow message on the floor.
Hermes 0.21 (fdec926e) has no session_envelope and admits any metadata, so empty
metadata is the one shape both releases accept.

Events are built through the REAL adapter. The vendored rule
(tests/hermes_1_0_admission.py) runs on every Hermes; the real
``_native_metadata`` runs too when the checkout has it (the 1.0.x leg), along
with a drift guard that the two agree.
"""

import itertools
from dataclasses import replace

import hermes_1_0_admission as vendored
import pytest
from conftest import FAST
from gateway.config import PlatformConfig
from gateway.platform_registry import PlatformEntry, platform_registry

from hermes_burrow_channel import adapter as adapter_mod
from hermes_burrow_channel.adapter import BurrowAdapter, register
from hermes_burrow_channel.envelope import TAG

try:
    import gateway.session_envelope as session_envelope
except ModuleNotFoundError as exc:  # hermes-agent < 1.0 has no session_envelope
    if exc.name != "gateway.session_envelope":
        raise
    session_envelope = None

OWNER = "86149c7d-0000-7000-8000-000000000001"
OTHER = "86149c7d-0000-7000-8000-000000000002"

needs_real_rule = pytest.mark.skipif(
    session_envelope is None, reason="this hermes-agent has no gateway/session_envelope.py"
)


class _Ctx:
    def register_platform(self, **kwargs):
        entry = PlatformEntry(source="plugin", plugin_name="burrow-platform", **kwargs)
        platform_registry.register(entry)
        return entry


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter_mod, "_ENV_TOKEN", None)
    monkeypatch.delenv("SUITE_RUNTIME_TOKEN_FILE", raising=False)
    monkeypatch.delenv("SUITE_TRUSTED_USER_IDS", raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("SUITE_URL", "wss://burrow.example.com/runtime/ws")
    monkeypatch.setenv("SUITE_RUNTIME_ID", "rt-admission")
    monkeypatch.setenv("SUITE_RUNTIME_TOKEN", "tok-admission-SENTINEL")
    monkeypatch.setenv("SUITE_TRUSTED_USER_IDS", OWNER)
    register(_Ctx())


def make_adapter() -> BurrowAdapter:
    a = BurrowAdapter(
        PlatformConfig(enabled=True, extra={"url": "wss://burrow.example.com/runtime/ws", **FAST})
    )
    a._on_spaces_manifest([{"id": "sp-dm", "name": "Pat", "kind": "dm"}])
    return a


_ids = itertools.count()


def chat(space_id="sp-group", content="hello", author="Pat", **message):
    return {
        "signal": {
            "reason": "mention",
            "space_id": space_id,
            "message_id": f"m-admit-{next(_ids)}",
            "task_id": "t-admit",
            "agent_id": "agent-self",
        },
        "message": {"content": content, "author": author, "author_id": "u-pat", **message},
    }


def wrapped(text: str) -> bool:
    return text.startswith(f"<{TAG} ")


def owner_framed(text: str) -> bool:
    return text.startswith("[Burrow message from your owner ")


def _mention(a):
    event = a.build_event(chat())
    assert event.source.chat_type == "group" and wrapped(event.text)
    return event


def _dm(a):
    event = a.build_event(chat(space_id="sp-dm"))
    assert event.source.chat_type == "dm" and wrapped(event.text)
    return event


def _dispatch(a):
    event = a.build_event(
        {
            "signal": {
                "reason": "system_event",
                "responsibility_key": "execution",
                "task_id": "t-admit",
                "prompt": "Run stage 1.",
                "metadata": {"space_id": "sp-exec", "task_id": "t-admit"},
            }
        }
    )
    assert event.source.chat_id == "sp-exec"
    assert event.text.startswith("[Burrow system dispatch (") and TAG not in event.text
    return event


def _trusted(a):
    event = a.build_event(chat(author_type="user", author_user_id=OWNER))
    assert owner_framed(event.text) and TAG not in event.text
    return event


def _untrusted(a):
    event = a.build_event(chat(author_type="user", author_user_id=OTHER))
    assert wrapped(event.text) and not owner_framed(event.text)
    return event


BUILDERS = {
    "mention": _mention,
    "dm": _dm,
    "task_dispatch": _dispatch,
    "trusted_owner": _trusted,
    "untrusted": _untrusted,
}


@pytest.fixture(params=sorted(BUILDERS))
def event(request):
    return BUILDERS[request.param](make_adapter())


def test_vendored_hermes_1_0_rule_admits_every_burrow_event(event):
    assert vendored.admits(event), event.metadata


@needs_real_rule
def test_real_hermes_1_0_rule_admits_every_burrow_event(event):
    assert session_envelope._native_metadata(event) is not None, event.metadata


# Positive control: any one burrow_* key is refused, so the tests above can go red.
@pytest.mark.parametrize(
    "extra",
    [
        {"burrow_space_id": "sp-group"},
        {"burrow_task_id": "t-admit"},
        {"burrow_trusted_author": False},
        {"burrow_trusted_author": True},
    ],
)
def test_any_burrow_key_is_refused(event, extra):
    mutated = replace(event, metadata={**(event.metadata or {}), **extra})
    assert not vendored.admits(mutated)
    if session_envelope is not None:
        assert session_envelope._native_metadata(mutated) is None


CONTROLS = {
    "empty": ({}, True),
    "burrow_key_on_burrow": ({"burrow_space_id": "x"}, False),
    "whatsapp_keys_on_burrow": (
        {"whatsapp_native_type": "text", "whatsapp_from_owner": True},
        False,
    ),
}


@needs_real_rule
@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_vendored_rule_matches_the_real_one_on_controls(name):
    """Drift guard: if Hermes changes its gate, the vendored copy is stale."""
    metadata, expected = CONTROLS[name]
    base = make_adapter().build_event(chat())
    control = replace(base, metadata=metadata)
    real = session_envelope._native_metadata(control) is not None
    assert vendored.admits(control) is real is expected, name


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_vendored_rule_on_controls(name):
    metadata, expected = CONTROLS[name]
    control = replace(make_adapter().build_event(chat()), metadata=metadata)
    assert vendored.admits(control) is expected, name
