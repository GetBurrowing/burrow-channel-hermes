"""A hermetic OpenAI-compatible model server for the gateway-in-the-loop tests.

Binds 127.0.0.1 only, port chosen by the OS, in a background thread (Hermes
calls the model from worker threads with a synchronous client). Every chat
request is recorded whole, so a test can read which ``model`` a turn asked for
and exactly which messages it sent. Replies are canned; streaming and
non-streaming requests are both answered.

Scripted turns: ``scripts[marker]`` is a list of steps for an agent turn
whose last user message contains ``marker``. Step i answers the request that
carries i tool results after that user message: ``Tools([(name, args), ..])``
asks for those tool calls, ``Text(s)`` answers with ``s`` (streamed in a few
deltas when the request streams; ``delay_s`` holds it back that long first).
Past the end, the last step repeats.
``Cut(s)`` streams ``s`` in a few deltas and then resets the connection with no
finish chunk, as a dropped model connection does; every later request for that
marker (Hermes's retries) is refused with HTTP 400, so Hermes gives up.

A user message containing ``[[terminal: <command>]]`` is answered with a
``terminal`` tool call running ``<command>``, one call per marker, so a test
can make Hermes flag a dangerous command; the follow-up request, which ends
with the tool result, gets the canned text reply.
"""

from __future__ import annotations

import json
import re
import socket
import struct
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_TERMINAL = re.compile(r"\[\[terminal: (.+?)\]\]")


@dataclass(frozen=True)
class Text:
    text: str
    # Extra seconds this step waits before answering (a slow model turn).
    delay_s: float = 0.0


@dataclass(frozen=True)
class Tools:
    calls: list[tuple[str, dict[str, Any]]]
    # Answer text the same assistant message carries before its tool calls
    # (text -> tool -> text); streamed as deltas first when non-empty.
    text: str = ""


@dataclass(frozen=True)
class Cut:
    text: str


Step = Text | Tools | Cut


def _split(text: str, parts: int = 3) -> list[str]:
    """``text`` cut into up to ``parts`` contiguous deltas."""
    size = max(1, -(-len(text) // parts))
    return [text[i : i + size] for i in range(0, len(text), size)] or [""]


class StubLLM:
    # Seconds between streamed deltas, so the gateway sees each one separately.
    DELTA_GAP_S = 0.15
    # Seconds a scripted agent request waits before answering, like a real
    # model's latency (0 keeps the canned replies instant).
    LATENCY_S = 0.0

    def __init__(self, models: list[str], scripts: dict[str, list[Step]] | None = None) -> None:
        self.models = list(models)
        self.scripts: dict[str, list[Step]] = dict(scripts or {})
        self.requests: list[dict[str, Any]] = []
        # Markers whose Cut step already dropped a connection.
        self.cut_markers: set[str | None] = set()
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ── lifecycle ────────────────────────────────────────────────────────

    def __enter__(self) -> StubLLM:
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:  # keep test output clean
                pass

            def _json(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path.rstrip("/").endswith("/models"):
                    self._json(
                        200,
                        {
                            "object": "list",
                            "data": [
                                {"id": m, "object": "model", "owned_by": "stub"}
                                for m in stub.models
                            ],
                        },
                    )
                else:
                    self._json(404, {"error": {"message": "not found"}})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    body = {}
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    self._json(404, {"error": {"message": "not found"}})
                    return
                with stub._lock:
                    stub.requests.append(body)
                    n = len(stub.requests)
                if "tools" in body and stub._owning_marker(body) in stub.cut_markers:
                    # A retry or continuation of a turn whose stream was cut.
                    self._json(400, {"error": {"message": "stub: refused after a cut"}})
                    return
                step = stub._scripted(body, n) if "tools" in body else None
                if isinstance(step, Cut):
                    with stub._lock:
                        stub.cut_markers.add(stub._owning_marker(body))
                    self._stream_cut(body.get("model") or "", step.text)
                    return
                if step is not None and stub.LATENCY_S:
                    time.sleep(stub.LATENCY_S)
                if isinstance(step, Text) and step.delay_s:
                    time.sleep(step.delay_s)
                text = f"stub reply {n}"
                model = body.get("model") or ""
                calls = _tool_calls(step, n) if isinstance(step, Tools) else []
                if step is None:
                    calls = _terminal_calls(body, n)
                if calls:
                    lead = step.text if isinstance(step, Tools) else ""
                    if body.get("stream"):
                        self._stream_tools(model, calls, lead)
                    else:
                        self._json(200, _tool_completion(model, calls, lead))
                    return
                if isinstance(step, Text):
                    text = step.text
                if body.get("stream"):
                    # Only a scripted answer is cut into deltas (canned replies stay one).
                    self._stream(model, text, parts=3 if isinstance(step, Text) else 1)
                else:
                    self._json(200, _completion(model, text))

            def _sse(self, chunk: dict[str, Any]) -> None:
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()

            def _stream_tools(
                self, model: str, tool_calls: list[dict[str, Any]], lead: str = ""
            ) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                base = {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                }
                for i, part in enumerate(_split(lead, 3) if lead else []):
                    if i:
                        time.sleep(stub.DELTA_GAP_S)
                    delta = {"role": "assistant", "content": part}
                    self._sse(
                        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
                    )
                if lead:
                    time.sleep(stub.DELTA_GAP_S)
                calls = [{"index": i, **call} for i, call in enumerate(tool_calls)]
                for delta, finish in (
                    ({"role": "assistant", "content": None, "tool_calls": calls}, None),
                    ({}, "tool_calls"),
                ):
                    self._sse(
                        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    )
                usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
                self._sse({**base, "choices": [], "usage": usage})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

            def _stream_cut(self, model: str, text: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                base = {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                }
                for i, part in enumerate(_split(text, 3)):
                    if i:
                        time.sleep(stub.DELTA_GAP_S)
                    delta = {"role": "assistant", "content": part}
                    self._sse(
                        {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
                    )
                time.sleep(stub.DELTA_GAP_S)
                # A reset, not a clean close: no finish chunk, no [DONE].
                self.connection.setsockopt(
                    socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                )
                self.connection.close()
                self.close_connection = True

            def _stream(self, model: str, text: str, parts: int = 1) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                base = {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": model,
                }
                deltas = [
                    ({"role": "assistant", "content": part}, None) for part in _split(text, parts)
                ]
                for i, (delta, finish) in enumerate([*deltas, ({}, "stop")]):
                    if i:
                        time.sleep(stub.DELTA_GAP_S)
                    chunk = {
                        **base,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                    }
                    self._sse(chunk)
                usage = {
                    **base,
                    "choices": [],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
                self.wfile.write(f"data: {json.dumps(usage)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        assert self._server is not None
        self._server.shutdown()
        self._server.server_close()

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def _owning_marker(self, body: dict[str, Any]) -> str | None:
        """The script marker of the latest user message that names one. Hermes's
        continuation prompt after a cut stream is a user message with no marker,
        so it still belongs to the cut turn."""
        users = [m for m in body.get("messages") or [] if m.get("role") == "user"]
        for message in reversed(users):
            text = _text(message.get("content"))
            for marker in self.scripts:
                if marker in text:
                    return marker
        return None

    def _scripted(self, body: dict[str, Any], n: int) -> Step | None:
        """The scripted step for this agent request, or None (canned reply)."""
        user = last_user_text(body)
        for marker, steps in self.scripts.items():
            if marker in user and steps:
                return steps[min(_tool_rounds(body), len(steps) - 1)]
        return None

    # ── reading what the gateway sent ────────────────────────────────────

    def agent_turns(self) -> list[dict[str, Any]]:
        """The recorded agent-loop requests (they carry ``tools``), never a
        side request such as title generation."""
        with self._lock:
            return [r for r in self.requests if "tools" in r]

    def turns(self, marker: str) -> list[dict[str, Any]]:
        """The agent-loop requests whose LAST user message contains ``marker``."""
        return [r for r in self.agent_turns() if marker in last_user_text(r)]


def _completion(model: str, text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-stub",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _tool_calls(step: Tools, n: int) -> list[dict[str, Any]]:
    return [
        {
            "id": f"call_{n}_{i}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        for i, (name, args) in enumerate(step.calls)
    ]


def _terminal_calls(body: dict[str, Any], n: int) -> list[dict[str, Any]]:
    """The ``terminal`` tool calls the LAST message asks for, when it is a user
    message; none otherwise (a tool result, or plain conversation)."""
    messages = body.get("messages") or []
    if "tools" not in body or not messages or messages[-1].get("role") != "user":
        return []
    return [
        {
            "id": f"call_stub_{n}_{i}",
            "type": "function",
            "function": {"name": "terminal", "arguments": json.dumps({"command": command})},
        }
        for i, command in enumerate(_TERMINAL.findall(_text(messages[-1].get("content"))))
    ]


def _tool_completion(model: str, calls: list[dict[str, Any]], lead: str = "") -> dict[str, Any]:
    return {
        "id": "chatcmpl-stub",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": lead or None,
                    "tool_calls": calls,
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _tool_rounds(request: dict[str, Any]) -> int:
    """How many assistant tool-call rounds follow the last user message."""
    messages = request.get("messages") or []
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    return sum(
        1 for m in messages[last_user + 1 :] if m.get("role") == "assistant" and m.get("tool_calls")
    )


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def last_user_text(request: dict[str, Any]) -> str:
    users = [m for m in request.get("messages") or [] if m.get("role") == "user"]
    return _text(users[-1].get("content")) if users else ""


def conversation(request: dict[str, Any]) -> list[tuple[str, str]]:
    """The user/assistant turns a request carried, system prompt excluded."""
    return [
        (m["role"], _text(m.get("content")))
        for m in request.get("messages") or []
        if m.get("role") in ("user", "assistant")
    ]
