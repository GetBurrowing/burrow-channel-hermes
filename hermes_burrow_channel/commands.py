"""The only Hermes /commands a Burrow message may run: an exact allowlist.

Hermes resolves a /command only on a ``MessageEvent`` whose
``allow_gateway_control`` is True, and that one flag also unlocks the clarify
text-intercept, slash-confirm replies and approvals (hermes-agent fdec926e,
gateway/platforms/event.py ``is_command``; gateway/run_inbound.py;
gateway/platforms/base.py). So the flag is never set on raw Burrow text. The
adapter first reduces a trusted owner's message to one of these commands with
:func:`gateway_command`, and sets the flag only on the reduced text:

- ``/new [name]`` and ``/reset [name]``: start a fresh session (Hermes asks
  for confirmation first);
- ``/model``: bare, it lists the configured models;
- ``/model <model-id> [--provider NAME] [--session | --once]``: switch the
  model for THIS chat only.

Anything else is ``None`` and stays conversation: a different command
(``/update``, ``/restart``, ``/approve``, ``/stop``, ...), a ``/new@bot``
suffix, text before the command, a second line, and every other ``/model``
flag (``--global``, ``--runtime``, ``--reasoning``, ``--refresh``, unknown).
An exact ``/approve`` or ``/deny`` never comes here as a command: the adapter
answers a pending dangerous-command approval with it directly, once or deny
(adapter.py ``_approval_answer``).

Why ``--session`` is appended. A plain ``/model <id>`` is session-scoped by
default, but Hermes persists it to config.yaml with ``--global``, when the
config has no ``model.default`` / ``model.provider``, or when
``model.persist_switch_by_default`` is true (hermes_cli/model_switch.py
``resolve_persist_behavior``, the same rule at fdec926e and 0d1146454c). A
switch relayed from Burrow must never rewrite the user's config.yaml, so any
``/model`` that names a model or a provider gets ``--session`` unless it
already says ``--session`` or ``--once`` (neither persists).

``/model reset`` drops the chat's override on a Hermes that has the reset
verb (1.0: ``MODEL_SWITCH_RESET_TOKEN``), which never persists and refuses
any flag, so it passes through bare. On an older Hermes ``reset`` is just a
model name, so it is treated as one and gets ``--session``.

Pure: no Hermes import. The caller says whether Hermes knows ``reset``.
"""

from __future__ import annotations

import re

ALLOWED_COMMANDS = ("/new", "/reset", "/model")

MODEL_RESET = "reset"
_SCOPE_FLAGS = ("--session", "--once")
_PROVIDER_FLAG = "--provider"

# Hermes rewrites dash look-alikes into flags before it parses them: an em or
# en dash in the arguments (gateway/platforms/event.py ``get_command_args``)
# and a lone figure/en/em/horizontal dash before a flag word
# (hermes_cli/model_switch.py ``parse_model_flags_detailed``). Normalise the
# same way first, so an em-dash ``global`` is refused as ``--global`` and the
# text Hermes sees is the text checked here.
_HERMES_DASH_FLAG = re.compile("[‒–—―](provider|reasoning|global|session|refresh|once|runtime)")


def _normalise_dashes(args: str) -> str:
    args = args.replace("——", "--").replace("—", "--").replace("–", "-")
    return _HERMES_DASH_FLAG.sub(r"--\1", args)


def _model_command(args: str, *, model_reset: bool) -> str | None:
    tokens = _normalise_dashes(args).split()
    if not tokens:
        return "/model"
    target: str | None = None
    provider: str | None = None
    scope: str | None = None
    it = iter(tokens)
    for tok in it:
        if tok == _PROVIDER_FLAG:
            value = next(it, None)
            if provider is not None or value is None or value.startswith("-"):
                return None
            provider = value
        elif tok in _SCOPE_FLAGS:
            if scope is not None:
                return None
            scope = tok
        elif tok.startswith("-"):
            return None  # --global, --runtime, --reasoning, --refresh, anything unknown
        elif target is None:
            target = tok
        else:
            return None  # one model id, never free text
    if model_reset and target is not None and target.lower() == MODEL_RESET:
        # Hermes 1.0 refuses ``reset`` with any flag; bare it never persists.
        return f"/model {target}" if provider is None and scope is None else None
    parts = ["/model"]
    if target is not None:
        parts.append(target)
    if provider is not None:
        parts += [_PROVIDER_FLAG, provider]
    parts.append(scope or "--session")
    return " ".join(parts)


def gateway_command(body: str | None, *, model_reset: bool = False) -> str | None:
    """The allowlisted Hermes command ``body`` is, as the text to hand Hermes,
    or None when it is anything else.

    ``model_reset``: True when the running Hermes treats ``/model reset`` as
    its reset verb (see the module docstring)."""
    text = (body or "").strip()
    if not text or len(text.splitlines()) != 1:
        return None
    # Split exactly as Hermes does (``text.lstrip().split(maxsplit=1)``).
    head, *tail = text.split(maxsplit=1)
    command = head.lower()
    if command not in ALLOWED_COMMANDS:
        return None
    rest = tail[0].strip() if tail else ""
    if command == "/model":
        return _model_command(rest, model_reset=model_reset)
    return f"{command} {rest}" if rest else command
