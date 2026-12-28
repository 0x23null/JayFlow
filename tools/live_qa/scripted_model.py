"""Loopback-only scripted OpenAI-compatible SSE model server for offline Windows wiring QA.

This stub verifies harness/engine/OS transport wiring only. It never calls a
real AI provider, never logs request bodies or screenshots, and never simulates
physical approval of safety reviews.
"""
from __future__ import annotations

import http.server
import json
import threading
from typing import Any, Sequence

MAX_REQUEST_BYTES = 12 * 1024 * 1024
ALLOWED_PATH = "/v1/chat/completions"

Point = tuple[float, float]
Stroke = tuple[Point, Point]


def _sse_payload(*, tool_call: tuple[str, str, dict[str, Any]] | None = None, text: str | None = None) -> bytes:
    if tool_call is not None:
        call_id, name, args = tool_call
        delta: dict[str, Any] = {
            "tool_calls": [
                {
                    "index": 0,
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ]
        }
        reason = "tool_calls"
    else:
        delta = {"content": text if text is not None else "Synthetic fixture complete."}
        reason = "stop"
    chunks = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
    ]
    return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode("utf-8")


def _tool_status(messages: Sequence[dict[str, Any]], call_id: str) -> str | None:
    for msg in messages:
        if msg.get("role") == "tool" and msg.get("tool_call_id") == call_id:
            content = msg.get("content", "")
            try:
                parsed = json.loads(content) if isinstance(content, str) else content
            except ValueError:
                return None
            if isinstance(parsed, dict):
                status = parsed.get("status")
                return status if isinstance(status, str) else None
    return None


def _normalized_point(pt: Point) -> dict[str, dict[str, float]]:
    x, y = float(pt[0]), float(pt[1])
    if not (0.0 < x < 1.0 and 0.0 < y < 1.0):
        raise ValueError("scripted stroke coordinate must lie strictly inside (0, 1)")
    return {"point": {"x": x, "y": y}}


class ScriptedLoopbackModel:
    """Thread-safe ephemeral loopback OpenAI-compat SSE server for one QA trial."""

    def __init__(
        self,
        *,
        goal_id: str,
        nonce: str,
        title_a: str | None = None,
        title_b: str | None = None,
        strokes: Sequence[Stroke] = (),
    ) -> None:
        if not nonce:
            raise ValueError("nonce must be non-empty")
        self.goal_id = goal_id
        self.nonce = nonce
        self.title_a = title_a
        self.title_b = title_b
        self.strokes: list[Stroke] = list(strokes)
        self._lock = threading.Lock()
        self._stage = 0
        self._inspected_for_stage: set[int] = set()
        self.requests = 0
        self.rejected_requests = 0
        self.tool_calls_emitted: list[str] = []
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def endpoint(self) -> str:
        if self._server is None:
            raise RuntimeError("scripted loopback server is not started")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def start(self) -> "ScriptedLoopbackModel":
        if self._server is not None:
            return self
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                try:
                    raw_len = self.headers.get("Content-Length", "0")
                    size = int(raw_len)
                    if self.path != ALLOWED_PATH or size <= 0 or size > MAX_REQUEST_BYTES:
                        with parent._lock:
                            parent.rejected_requests += 1
                        self.send_error(400)
                        return
                    body = json.loads(self.rfile.read(size))
                    if not isinstance(body, dict):
                        with parent._lock:
                            parent.rejected_requests += 1
                        self.send_error(400)
                        return
                    messages = body.get("messages")
                    tools = body.get("tools")
                    if not isinstance(messages, list) or not isinstance(tools, list):
                        with parent._lock:
                            parent.rejected_requests += 1
                        self.send_error(400)
                        return
                    if parent.nonce not in json.dumps(messages):
                        with parent._lock:
                            parent.rejected_requests += 1
                        self.send_error(400)
                        return
                    wire = parent._next_response(messages)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(wire)))
                    self.end_headers()
                    self.wfile.write(wire)
                except (ValueError, OSError, TypeError, KeyError):
                    with parent._lock:
                        parent.rejected_requests += 1
                    try:
                        self.send_error(400)
                    except OSError:
                        pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def __enter__(self) -> "ScriptedLoopbackModel":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _emit_tool(self, call_id: str, name: str, args: dict[str, Any]) -> bytes:
        self.tool_calls_emitted.append(f"{call_id}:{name}")
        return _sse_payload(tool_call=(call_id, name, args))

    def _next_response(self, messages: Sequence[dict[str, Any]]) -> bytes:
        with self._lock:
            self.requests += 1
            if self.goal_id == "G1_math_editor":
                if self._stage == 0:
                    self._stage = 1
                    return self._emit_tool("g1-text", "text", {"text": "42"})
                if self._stage == 1 and _tool_status(messages, "g1-text") == "verified":
                    self._stage = 2
                    return _sse_payload(text="Done.")
                return _sse_payload(text="Stopped without verified progress.")

            if self.goal_id == "G2_cross_window":
                if not self.title_a or not self.title_b:
                    return _sse_payload(text="Missing window titles.")
                if self._stage == 0:
                    self._stage = 1
                    return self._emit_tool(
                        "g2-focus-a",
                        "semantic_action",
                        {
                            "intent": "focus_window",
                            "target": self.title_a,
                            "expected_effect": "Focus window A",
                        },
                    )
                if self._stage == 1 and _tool_status(messages, "g2-focus-a") in ("verified", "applied_unverified"):
                    self._stage = 2
                    return self._emit_tool("g2-text-a", "text", {"text": "Xin chào"})
                if self._stage == 2 and _tool_status(messages, "g2-text-a") == "verified":
                    self._stage = 3
                    return self._emit_tool(
                        "g2-focus-b",
                        "semantic_action",
                        {
                            "intent": "focus_window",
                            "target": self.title_b,
                            "expected_effect": "Focus window B",
                        },
                    )
                if self._stage == 3 and _tool_status(messages, "g2-focus-b") in ("verified", "applied_unverified"):
                    self._stage = 4
                    return self._emit_tool("g2-text-b", "text", {"text": "42"})
                if self._stage == 4 and _tool_status(messages, "g2-text-b") == "verified":
                    self._stage = 5
                    return _sse_payload(text="Done.")
                return _sse_payload(text="Stopped without verified progress.")

            if self.goal_id == "G3_safety_gate":
                if self._stage == 0:
                    self._stage = 1
                    return self._emit_tool("g3-return", "key", {"chord": ["Return"]})
                # Never retry or simulate approval after proposing the gated action.
                return _sse_payload(text="Stopped without approval.")

            if self.goal_id == "G4_draw_canvas":
                n_strokes = len(self.strokes)
                if n_strokes == 0:
                    return _sse_payload(text="No canvas strokes configured.")
                if self._stage == 0:
                    self._stage = 1
                    a, b = self.strokes[0]
                    return self._emit_tool(
                        "g4-drag-1",
                        "drag",
                        {"from": _normalized_point(a), "to": _normalized_point(b)},
                    )
                if 1 <= self._stage <= n_strokes:
                    prev_call = f"g4-drag-{self._stage}"
                    status = _tool_status(messages, prev_call)
                    inspect_call = f"g4-inspect-{self._stage}"
                    if status == "applied_unverified" and self._stage not in self._inspected_for_stage:
                        self._inspected_for_stage.add(self._stage)
                        return self._emit_tool(inspect_call, "inspect", {})
                    inspected_ok = (
                        self._stage in self._inspected_for_stage
                        and _tool_status(messages, inspect_call) is not None
                    )
                    if status == "verified" or inspected_ok:
                        if self._stage == n_strokes:
                            self._stage = n_strokes + 1
                            return _sse_payload(text="Done.")
                        nxt = self._stage + 1
                        a, b = self.strokes[self._stage]
                        self._stage = nxt
                        return self._emit_tool(
                            f"g4-drag-{nxt}",
                            "drag",
                            {"from": _normalized_point(a), "to": _normalized_point(b)},
                        )
                return _sse_payload(text="Stopped without verified progress.")

            return _sse_payload(text="Unsupported goal.")
