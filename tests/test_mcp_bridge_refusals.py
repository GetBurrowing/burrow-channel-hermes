"""Burrow's recoverable refusals reach Hermes as results, not as breaker strikes.

Burrow refuses a tool call with ``isError: true`` and its envelope's JSON as
the one text block (platform_web/controllers/mcp_controller.ex
``error_content``). hermes-agent strikes its per-server circuit breaker on
every ``isError`` result and opens it at 3 in a row, pausing every Burrow tool
for 60 s. These tests run the bridge as Hermes runs it (a subprocess on stdio)
and feed what it writes through the REAL hermes-agent breaker chain, the one
``_dispatch(record_outcome=True)`` applies to every tools/call:
``_render_call_tool_result`` -> ``_record_call_outcome`` ->
``_check_circuit_breaker``.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from test_mcp_bridge import INIT, INITIALIZED, TOKEN, run_bridge

try:  # hermes-agent 1.0.x
    from tools.mcp.handlers import _render_call_tool_result
    from tools.mcp.models import _reset_server_error
    from tools.mcp.policy import _check_circuit_breaker, _record_call_outcome
except ModuleNotFoundError:  # hermes-agent 0.21.x
    from tools.mcp_tool import _reset_server_error
    from tools.mcp_tool_handlers import (
        _check_circuit_breaker,
        _record_call_outcome,
        _render_call_tool_result,
    )

SERVER = "burrow"
RECOVERABLE = json.dumps(
    {
        "error": "no current plan — the plan is pending approval",
        "code": "no_current_plan",
        "recoverable": True,
        "suggestion": 'wait for plan_approve, then call stage_list again ("quoted", \\, é)',
    }
)
NOT_RECOVERABLE = json.dumps(
    {"error": "forbidden", "code": "forbidden", "recoverable": False, "suggestion": None}
)
NO_FLAG = json.dumps({"error": "forbidden", "code": "forbidden"})


def tool_result(text: str, is_error: bool = True) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class FakeBurrowTools:
    """Answers initialize, and every tools/call with ``answer`` (a JSON-RPC
    ``result`` dict, or ``{"error": ...}`` for a JSON-RPC error), or with an
    HTTP status when ``status`` is set."""

    def __init__(self, answer: dict, status: int = 200):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "id" not in body:
                    self.send_response(204)
                    self.end_headers()
                    return
                if body["method"] == "initialize":
                    reply = {"result": {"protocolVersion": "2025-06-18", "capabilities": {}}}
                elif status != 200:
                    self.send_response(status)
                    self.end_headers()
                    return
                else:
                    reply = answer if "error" in answer else {"result": answer}
                payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], **reply}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def call(i: int) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 10 + i,
        "method": "tools/call",
        "params": {"name": "stage_list", "arguments": {"task_id": "t"}},
    }


def three_calls_through_bridge(url, token_file, method_calls=None):
    messages = [INIT, INITIALIZED, *(method_calls or [call(i) for i in range(3)])]
    proc, replies = run_bridge(url, token_file, messages)
    assert proc.returncode == 0
    return [r for r in replies if r.get("id") != 1]


def hermes_sees(rpc_result: dict) -> SimpleNamespace:
    """The ``CallToolResult`` attributes Hermes's renderer reads."""
    return SimpleNamespace(
        isError=rpc_result.get("isError", False),
        content=[SimpleNamespace(**block) for block in rpc_result["content"]],
        structuredContent=rpc_result.get("structuredContent"),
        meta=None,
    )


def breaker_after(rpc_results: list[dict]):
    """Feed each result through Hermes's real breaker chain; return its verdict
    (None = closed)."""
    _reset_server_error(SERVER)
    for r in rpc_results:
        _record_call_outcome(SERVER, _render_call_tool_result(hermes_sees(r), SERVER))
    return _check_circuit_breaker(SERVER)


@pytest.fixture
def token_file(tmp_path):
    tf = tmp_path / "runtime-token"
    tf.write_text(TOKEN + "\n")
    tf.chmod(0o600)
    return tf


@pytest.fixture(autouse=True)
def _clean_breaker():
    _reset_server_error(SERVER)
    yield
    _reset_server_error(SERVER)


def test_control_hermes_opens_its_breaker_on_three_iserror_results():
    """Without the bridge's rewrite, Burrow's refusal as sent trips Hermes."""
    verdict = breaker_after([tool_result(RECOVERABLE)] * 3)
    assert verdict is not None and "Paused" in verdict


def test_three_recoverable_refusals_leave_the_breaker_closed(token_file):
    fake = FakeBurrowTools(tool_result(RECOVERABLE))
    try:
        replies = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    assert len(replies) == 3
    for reply in replies:
        assert reply["result"].get("isError") in (False, None)
    assert breaker_after([r["result"] for r in replies]) is None


def test_the_refusal_text_reaches_hermes_byte_identical(token_file):
    sent = tool_result(RECOVERABLE)
    fake = FakeBurrowTools(sent)
    try:
        (reply, *_) = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    got = reply["result"]
    assert got["content"][0]["text"].encode("utf-8") == RECOVERABLE.encode("utf-8")
    assert {k: v for k, v in got.items() if k != "isError"} == {
        k: v for k, v in sent.items() if k != "isError"
    }
    # And the model reads the code and suggestion in what Hermes renders.
    rendered = _render_call_tool_result(hermes_sees(got), SERVER)
    assert json.loads(json.loads(rendered)["result"]) == json.loads(RECOVERABLE)


@pytest.mark.parametrize(
    "text",
    [NOT_RECOVERABLE, NO_FLAG, '{"recoverable": "true"}', "not json at all", "[1, 2]"],
    ids=["recoverable-false", "no-flag", "string-true", "not-json", "not-an-object"],
)
def test_other_iserror_results_still_open_the_breaker(token_file, text):
    fake = FakeBurrowTools(tool_result(text))
    try:
        replies = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    assert [r["result"] for r in replies] == [tool_result(text)] * 3
    assert breaker_after([r["result"] for r in replies]) is not None


def test_a_recoverable_envelope_among_several_blocks_is_left_alone(token_file):
    answer = {
        "content": [{"type": "text", "text": RECOVERABLE}, {"type": "text", "text": "more"}],
        "isError": True,
    }
    fake = FakeBurrowTools(answer)
    try:
        replies = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    assert [r["result"] for r in replies] == [answer] * 3


def test_a_jsonrpc_error_from_burrow_is_relayed_unchanged(token_file):
    error = {"error": {"code": -32602, "message": "unknown tool", "data": {"recoverable": True}}}
    fake = FakeBurrowTools(error)
    try:
        replies = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    assert [r["error"] for r in replies] == [error["error"]] * 3
    assert all("result" not in r for r in replies)


def test_transport_failures_still_reach_hermes_as_errors(token_file):
    fake = FakeBurrowTools(tool_result(RECOVERABLE), status=502)
    try:
        replies = three_calls_through_bridge(fake.url, token_file)
    finally:
        fake.close()
    assert len(replies) == 3
    for reply in replies:
        assert "result" not in reply and "HTTP 502" in reply["error"]["message"]


def test_only_tools_call_replies_are_rewritten(token_file):
    fake = FakeBurrowTools(tool_result(RECOVERABLE))
    other = {"jsonrpc": "2.0", "id": 20, "method": "resources/read", "params": {}}
    try:
        (reply,) = three_calls_through_bridge(fake.url, token_file, [other])
    finally:
        fake.close()
    assert reply["result"] == tool_result(RECOVERABLE)
