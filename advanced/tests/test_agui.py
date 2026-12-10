"""AG-UI backend: event ordering, state reconstruction, follow-up chat, errors.

The investigation runs the real ``solve_case`` against the real mock Evidence Gateway tools
(``evidence_mock.server.build_server``) through an in-process ``mcp.Client``, on a tiny world.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from ag_ui.core import RunAgentInput
from mcp import Client

from advanced.agui.backend import AguiAgent, build_app
from evidence_mock.server import EvidenceService
from evidence_mock.server import build_server as build_evidence_server
from evidence_mock.world import WORLD_VERSION, World
from student_agent.contracts import Contracts
from student_agent.resilience import ResilientGateway, RetryPolicy

ROOT = Path(__file__).resolve().parents[2]
CASE = {"case_id": "CASE_A", "channel": "chat", "received_at": "2018-05-01T10:00:00Z",
        "customer_id": "c1", "referenced_order_ids": ["o1"],
        "customer_message": "My order o1 was canceled but I was still charged R$ 12.00."}
WORKFLOW_EVENTS = {"case_received", "task_assigned", "handoff", "verification_completed",
                   "case_finalized"}


def tiny_world() -> dict[str, Any]:
    return {
        "world_version": WORLD_VERSION,
        "orders": {"o1": {"order_id": "o1", "customer_id": "c1", "order_status": "canceled"}},
        "items": {"o1": [{"item_id": "o1#1", "product_id": "p1", "seller_id": "s1",
                          "price": 10.0, "freight_value": 2.0}]},
        "payments": {"o1": [{"payment_reference": "pay1", "authorization_id": "auth1",
                             "payment_value": 12.0, "status": "captured"}]},
        "shipments": {}, "refunds": {},
        "sellers": {"s1": {"seller_id": "s1"}}, "customers": {"c1": {"customer_id": "c1"}},
        "products": {"p1": {"product_id": "p1"}},
        "policies": {"refund": {"canceled_or_unavailable_after_payment":
                                "Refund the full amount captured for the order.",
                                "refund_line_entity": "order_id"}},
        "case_scopes": {"CASE_A": {"order_ids": ["o1"]}},
    }


class InProcessSource:
    """EvidenceSource over an in-process MCP client, mapping tool errors like mcp_gateway.py."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def list_tools(self) -> list[str]:
        return sorted(t.name for t in (await self._client.list_tools()).tools)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        result = await self._client.call_tool(tool_name, {"case_id": case_id, **arguments})
        if result.is_error:
            text = " ".join(getattr(b, "text", "") for b in result.content)
            raise RuntimeError(f"MCP tool {tool_name} failed: {text}")
        return result.structured_content


def make_agent(tmp_path: Path, *, fault_rate: float = 0.0, solver: Any = None,
               broken_gateway: bool = False) -> AguiAgent:
    service = EvidenceService(World(tiny_world()), tmp_path / "audit.jsonl",
                              fault_rate=fault_rate, seed=7)

    @asynccontextmanager
    async def factory() -> AsyncIterator[ResilientGateway]:
        if broken_gateway:
            raise ConnectionError("All connection attempts failed")
        async with Client(build_evidence_server(service)) as client:
            yield ResilientGateway(InProcessSource(client),
                                   RetryPolicy(max_attempts=6, base_delay=0.0, jitter=0.0))

    kwargs = {"solver": solver} if solver else {}
    return AguiAgent(lambda case_id: dict(CASE), factory, tmp_path / "agui-trace.jsonl",
                     Contracts(ROOT / "contracts" / "schemas"), **kwargs)


def run_input(text: str, thread: str = "t1", **props: Any) -> RunAgentInput:
    return RunAgentInput.model_validate({
        "threadId": thread, "runId": f"r_{text[:8]}", "state": {}, "tools": [], "context": [],
        "forwardedProps": props, "messages": [{"id": "m1", "role": "user", "content": text}]})


def collect(agent: AguiAgent, inp: RunAgentInput) -> list[dict[str, Any]]:
    async def body() -> list[dict[str, Any]]:
        return [json.loads(e.model_dump_json(by_alias=True, exclude_none=True))
                async for e in agent.run(inp)]
    return asyncio.run(body())


def check_order(events: list[dict[str, Any]]) -> None:
    """All AG-UI ordering rules of the exercise."""
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert types[-1] in {"RUN_FINISHED", "RUN_ERROR"}
    assert sum(t in {"RUN_FINISHED", "RUN_ERROR"} for t in types) == 1  # nothing after the end
    open_msg: str | None = None
    calls: dict[str, list[str]] = {}
    steps: dict[str, int] = {}
    for e in events:
        t = e["type"]
        if t == "TEXT_MESSAGE_START":
            assert open_msg is None
            open_msg = e["messageId"]
            seen_content = False
        elif t == "TEXT_MESSAGE_CONTENT":
            assert e["messageId"] == open_msg
            seen_content = True
        elif t == "TEXT_MESSAGE_END":
            assert e["messageId"] == open_msg and seen_content
            open_msg = None
        elif t.startswith("TOOL_CALL_"):
            calls.setdefault(e["toolCallId"], []).append(t.removeprefix("TOOL_CALL_"))
        elif t == "STEP_STARTED":
            steps[e["stepName"]] = steps.get(e["stepName"], 0) + 1
        elif t == "STEP_FINISHED":
            assert steps.get(e["stepName"], 0) > 0, f"finished before start: {e['stepName']}"
            steps[e["stepName"]] -= 1
    assert open_msg is None
    assert all(seq == ["START", "ARGS", "END", "RESULT"] for seq in calls.values()), calls
    assert all(v == 0 for v in steps.values()), steps


def apply_patch(doc: Any, ops: list[dict[str, Any]]) -> Any:
    for op in ops:
        *parents, last = op["path"].split("/")[1:]
        target = doc
        for part in parents:
            target = target[int(part)] if isinstance(target, list) else target[part]
        if isinstance(target, list):
            index = len(target) if last == "-" else int(last)
            if op["op"] == "add":
                target.insert(index, op["value"])
            else:
                target[index] = op["value"]
        else:
            target[last] = op["value"]
    return doc


def test_investigation_follows_event_order(tmp_path: Path) -> None:
    events = collect(make_agent(tmp_path), run_input("CASE_A", action="investigate",
                                                     case_id="CASE_A"))
    check_order(events)
    types = [e["type"] for e in events]
    assert types[-1] == "RUN_FINISHED"
    assert types.count("TOOL_CALL_START") == 4      # order, refunds, payments, policy
    assert "STEP_STARTED" in types and "TEXT_MESSAGE_CONTENT" in types
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert all(set(r) <= {"status", "evidence_ref", "domain", "found", "retries"} for r in results)
    assert all("data" not in r for r in results)     # only a summary, never the evidence data
    # demo trace is written apart from the graded trace
    lines = (tmp_path / "agui-trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert {json.loads(x)["event_type"] for x in lines} >= WORKFLOW_EVENTS


def test_state_snapshot_plus_deltas_rebuild_final_state(tmp_path: Path) -> None:
    events = collect(make_agent(tmp_path), run_input("CASE_A"))  # case id as the message
    state: Any = None
    for e in events:
        if e["type"] == "STATE_SNAPSHOT":
            state = e["snapshot"]
        elif e["type"] == "STATE_DELTA":
            state = apply_patch(state, e["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "CASE_A"
    assert state["output"]["assessment"]["primary_issue"] == "canceled_order_paid"
    assert state["output"]["financial_resolution"]["recommended_refund_brl"] == 12.0
    assert {t["event_type"] for t in state["timeline"]} >= WORKFLOW_EVENTS
    assert len(state["tool_calls"]) == 4


def test_follow_up_question_uses_the_same_thread_output(tmp_path: Path) -> None:
    agent = make_agent(tmp_path)
    collect(agent, run_input("CASE_A", thread="t-chat", action="investigate", case_id="CASE_A"))
    refund = collect(agent, run_input("Hoàn bao nhiêu tiền?", thread="t-chat", action="chat"))
    check_order(refund)
    text = "".join(e["delta"] for e in refund if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "12.00 BRL" in text and "CANCELED_ORDER_REFUND" in text
    who = collect(agent, run_input("Ai chịu trách nhiệm?", thread="t-chat", action="chat"))
    assert "platform" in "".join(e["delta"] for e in who if e["type"] == "TEXT_MESSAGE_CONTENT")
    evidence = collect(agent, run_input("bằng chứng nào?", thread="t-chat", action="chat"))
    ev_text = "".join(e["delta"] for e in evidence if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "payment-agent/get_payments" in ev_text and "ev_MOCK_" in ev_text
    other = collect(agent, run_input("Hoàn bao nhiêu?", thread="another", action="chat"))
    assert "Chưa có kết quả" in "".join(
        e["delta"] for e in other if e["type"] == "TEXT_MESSAGE_CONTENT")


def test_retries_are_visible_and_the_run_still_finishes(tmp_path: Path) -> None:
    events = collect(make_agent(tmp_path, fault_rate=0.5),
                     run_input("CASE_A", action="investigate", case_id="CASE_A"))
    check_order(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    results = [json.loads(e["content"]) for e in events if e["type"] == "TOOL_CALL_RESULT"]
    assert sum(r["retries"] for r in results) > 0
    assert all(r["status"] == "ok" for r in results)


@pytest.mark.parametrize("kind", ["not_implemented", "gateway_down", "bad_case_id"])
def test_failures_end_with_run_error(tmp_path: Path, kind: str) -> None:
    async def not_implemented(case: Any, gateway: Any, trace: Any) -> dict[str, Any]:
        trace.emit(case_id=case["case_id"], event_type="task_assigned", actor="coordinator",
                   target="order-agent", decision_code="LOOKUP_ORDER")
        raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")

    agent = make_agent(tmp_path, solver=not_implemented if kind == "not_implemented" else None,
                       broken_gateway=kind == "gateway_down")
    case_id = "../etc" if kind == "bad_case_id" else "CASE_A"
    events = collect(agent, run_input(case_id, action="investigate", case_id=case_id))
    check_order(events)
    assert events[-1]["type"] == "RUN_ERROR"
    expected = {"not_implemented": "NotImplementedError", "gateway_down": "ConnectionError",
                "bad_case_id": "invalid case_id"}[kind]
    assert expected in events[-1]["message"]


def test_http_endpoint_streams_sse(tmp_path: Path) -> None:
    pytest.importorskip("httpx")
    from starlette.testclient import TestClient

    client = TestClient(build_app(make_agent(tmp_path)))
    body = run_input("CASE_A", action="investigate", case_id="CASE_A").model_dump(
        by_alias=True, mode="json")
    response = client.post("/agui", json=body)
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [json.loads(line[5:]) for line in response.text.splitlines()
              if line.startswith("data:")]
    check_order(events)
    assert events[-1]["type"] == "RUN_FINISHED"
    assert client.get("/").text.lstrip().startswith("<!DOCTYPE html>")
