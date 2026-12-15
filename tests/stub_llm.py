"""A hermetic OpenAI-compatible model server for the gateway-in-the-loop tests.

Binds 127.0.0.1 only, port chosen by the OS, in a background thread (Hermes
calls the model from worker threads with a synchronous client). Every chat
request is recorded whole, so a test can read which ``model`` a turn asked for
and exactly which messages it sent. Replies are canned; streaming and
non-streaming requests are both answered.

A user message containing ``[[terminal: <command>]]`` is answered with a
``terminal`` tool call running ``<command>``, one call per marker, so a test
can make Hermes flag a dangerous command; the follow-up request, which ends
with the tool result, gets the canned text reply.
"""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_TERMINAL = re.compile(r"\[\[terminal: (.+?)\]\]")


class StubLLM:
    def __init__(self, models: list[str]) -> None:
        self.models = list(models)
        self.requests: list[dict[str, Any]] = []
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
                text = f"stub reply {n}"
                model = body.get("model") or ""
                calls = _tool_calls(body, n)
                if body.get("stream"):
                    self._stream(model, text, calls)
                else:
                    self._json(200, _completion(model, text, calls))

            def _stream(self, model: str, text: str, calls: list[dict[str, Any]]) -> None:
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
                steps = (
                    (
                        (
                            {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [{"index": i, **c} for i, c in enumerate(calls)],
                            },
                            None,
                        ),
                        ({}, "tool_calls"),
                    )
                    if calls
                    else (({"role": "assistant", "content": text}, None), ({}, "stop"))
                )
                for delta, finish in steps:
                    chunk = {
                        **base,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                    }
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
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

    # ── reading what the gateway sent ────────────────────────────────────

    def agent_turns(self) -> list[dict[str, Any]]:
        """The recorded agent-loop requests (they carry ``tools``), never a
        side request such as title generation."""
        with self._lock:
            return [r for r in self.requests if "tools" in r]

    def turns(self, marker: str) -> list[dict[str, Any]]:
        """The agent-loop requests whose LAST user message contains ``marker``."""
        return [r for r in self.agent_turns() if marker in last_user_text(r)]


def _tool_calls(body: dict[str, Any], n: int) -> list[dict[str, Any]]:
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


def _completion(model: str, text: str, calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = (
        {"role": "assistant", "content": None, "tool_calls": calls}
        if calls
        else {"role": "assistant", "content": text}
    )
    return {
        "id": "chatcmpl-stub",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if calls else "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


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
