"""In-process tests for the case-review MCP Apps server (`from mcp import Client`)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from advanced.case_review.server import UI_URI, build_server

LINKED = "ev_MOCK_linkedlinkedlinkedlinked01"
UNLINKED = "ev_MOCK_unlinkedunlinkedunlinked02"


def _output(case_id: str, refs: list[str], **assessment: Any) -> dict[str, Any]:
    return {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {"primary_issue": "late_delivery_logistics",
                       "case_status": "action_required", "confidence": 0.95, **assessment},
        "affected_entities": {"order_ids": ["o1"], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": ["shp_1"]},
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CARRIER_DELIVERED_AFTER_ESTIMATE", "rank": 1}],
            "responsible_parties": [{"party_type": "logistics_provider", "party_id": "carrier_x"}],
        },
        "evidence_refs": refs,
        "data_conflicts": [{"field": "delivered_at", "sources": ["order", "shipment"],
                            "selected_source": "shipment",
                            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"}],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 14.1,
                                 "refund_lines": [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                                                   "amount_brl": 14.1, "entity_id": "o1"}]},
        "resolution_actions": ["REFUND_FREIGHT"],
    }


def _event(case_id: str, event_type: str, actor: str, n: int, **extra: Any) -> dict[str, Any]:
    return {"schema_version": "day24-trace-event-v1", "event_id": f"evt_test_{n:012d}",
            "case_id": case_id, "event_type": event_type,
            "occurred_at": f"2026-12-10T10:00:{n:02d}Z", "actor": actor, **extra}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()
    (tmp_path / "outputs" / "CASE_001.json").write_text(
        json.dumps(_output("CASE_001", [LINKED, UNLINKED])), encoding="utf-8")
    (tmp_path / "outputs" / "CASE_002.json").write_text(
        json.dumps(_output("CASE_002", [], primary_issue="insufficient_evidence",
                           case_status="needs_investigation", confidence=0.3)),
        encoding="utf-8")
    events = [
        _event("CASE_001", "case_received", "coordinator", 1),
        _event("CASE_001", "task_assigned", "coordinator", 2, target="shipment-agent",
               decision_code="CHECK_SHIPMENT"),
        _event("CASE_001", "tool_result_consumed", "shipment-agent", 3,
               tool_name="get_shipment", evidence_refs=[LINKED]),
        _event("CASE_001", "handoff", "shipment-agent", 4, target="coordinator",
               decision_code="SHIPMENT_FOUND"),
        _event("CASE_002", "case_received", "coordinator", 5),
        _event("CASE_001", "verification_completed", "verifier", 6, decision_code="PASS"),
        _event("CASE_001", "case_finalized", "coordinator", 7),
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return tmp_path


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _ui_meta(tool: Any) -> dict[str, Any]:
    meta = tool.meta or {}
    return meta.get("ui", {})


def test_tools_carry_ui_metadata(root: Path) -> None:
    async def body() -> dict[str, Any]:
        async with Client(build_server(root)) as client:
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = run(body())
    assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(tools)
    assert _ui_meta(tools["review_case"])["resourceUri"] == UI_URI
    assert _ui_meta(tools["flag_case"])["visibility"] == ["app"]
    assert _ui_meta(tools["flag_case"])["resourceUri"] == UI_URI


def test_ui_resource_is_mcp_app_html(root: Path) -> None:
    async def body() -> Any:
        async with Client(build_server(root)) as client:
            return await client.read_resource(UI_URI)

    contents = run(body()).contents
    assert len(contents) == 1
    assert contents[0].mime_type == "text/html;profile=mcp-app"
    html = contents[0].text
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "ui/initialize" in html and "ui/notifications/size-changed" in html
    assert "event.source !== window.parent" in html
    assert "innerHTML" not in html          # render with textContent only
    assert "<script src" not in html        # self-contained, no CDN


def test_review_case_links_evidence_and_detects_unlinked(root: Path) -> None:
    async def body() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("review_case", {"case_id": "CASE_001"})

    result = run(body())
    assert not result.is_error
    data = result.structured_content
    assert data["assessment"]["primary_issue"] == "late_delivery_logistics"
    assert data["financial_resolution"]["refund_lines"][0]["amount_brl"] == 14.1
    assert data["responsible_parties"][0]["party_type"] == "logistics_provider"
    assert data["data_conflicts"][0]["selected_source"] == "shipment"
    # timeline: only this case's events, in trace order
    assert [t["event_type"] for t in data["timeline"]] == [
        "case_received", "task_assigned", "tool_result_consumed", "handoff",
        "verification_completed", "case_finalized"]
    by_ref = {e["evidence_ref"]: e for e in data["evidence"]}
    assert by_ref[LINKED]["consumed_by"] == ["shipment-agent"]
    assert by_ref[LINKED]["tools"] == ["get_shipment"]
    assert by_ref[UNLINKED]["linked"] is False
    assert by_ref[UNLINKED]["consumed_by"] == ["không liên kết"]
    assert data["unlinked_evidence_refs"] == [UNLINKED]
    assert "UNLINKED_EVIDENCE" in data["review"]["reasons"]
    assert "DATA_CONFLICT" in data["review"]["reasons"]
    # text fallback for hosts without MCP Apps
    text = result.content[0].text
    assert "CASE_001" in text and "không liên kết" in text


@pytest.mark.parametrize("bad", ["../secrets", "..\\secrets", "case_001", "CASE_001/../../x",
                                 "", "A"])
def test_bad_case_id_is_rejected(root: Path, bad: str) -> None:
    (root / "secrets.json").write_text("{}", encoding="utf-8")

    async def body() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("review_case", {"case_id": bad})

    result = run(body())
    assert result.is_error
    assert "invalid case_id" in result.content[0].text


def test_flag_case_is_idempotent_and_never_touches_outputs(root: Path) -> None:
    before = (root / "outputs" / "CASE_001.json").read_bytes()

    async def body() -> list[Any]:
        async with Client(build_server(root)) as client:
            first = await client.call_tool(
                "flag_case", {"case_id": "CASE_001", "reason_code": "WRONG_REFUND_AMOUNT"})
            second = await client.call_tool(
                "flag_case", {"case_id": "CASE_001", "reason_code": "WRONG_REFUND_AMOUNT"})
            other = await client.call_tool(
                "flag_case", {"case_id": "CASE_001", "reason_code": "MISSING_EVIDENCE"})
            flagged = await client.call_tool("list_flagged", {})
            review = await client.call_tool("review_case", {"case_id": "CASE_001"})
            return [first, second, other, flagged, review]

    first, second, other, flagged, review = run(body())
    assert first.structured_content["created"] is True
    assert second.structured_content["created"] is False
    assert other.structured_content["created"] is True
    lines = (root / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert flagged.structured_content["count"] == 2
    assert {f["reason_code"] for f in review.structured_content["flags"]} == {
        "WRONG_REFUND_AMOUNT", "MISSING_EVIDENCE"}
    assert (root / "outputs" / "CASE_001.json").read_bytes() == before


@pytest.mark.parametrize("args", [
    {"case_id": "CASE_001", "reason_code": "lowercase"},
    {"case_id": "CASE_001", "reason_code": "X"},
    {"case_id": "../secrets", "reason_code": "WRONG_REFUND_AMOUNT"},
    {"case_id": "CASE_404", "reason_code": "WRONG_REFUND_AMOUNT"},
])
def test_flag_case_validates_input(root: Path, args: dict[str, str]) -> None:
    async def body() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("flag_case", args)

    assert run(body()).is_error
    assert not (root / "review" / "flags.jsonl").exists()


def test_list_cases_for_model(root: Path) -> None:
    async def body() -> Any:
        async with Client(build_server(root)) as client:
            return await client.call_tool("list_cases", {})

    data = run(body()).structured_content
    assert data["count"] == 2
    rows = {r["case_id"]: r for r in data["cases"]}
    assert rows["CASE_001"]["needs_human_review"] is True   # data conflict
    assert rows["CASE_002"]["needs_human_review"] is True   # confidence 0.3
