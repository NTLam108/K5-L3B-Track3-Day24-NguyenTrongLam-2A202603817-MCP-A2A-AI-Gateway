"""`case-review`: an MCP Apps server for a human to review agent outputs before submission.

Read-only over ``outputs/`` and ``traces/``; the only thing it writes is ``review/flags.jsonl``.
It never calls the Evidence Gateway and never creates or edits ``ev_...`` references.

Run:  python -m advanced.case_review --root .                  (stdio)
      python -m advanced.case_review --root . --http --port 8002   (Streamable HTTP /mcp)
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UNLINKED = "không liên kết"
HTML_PATH = Path(__file__).with_name("review.html")

# When a human should look before money moves (discussion question 2).
REVIEW_CONFIDENCE_BELOW = 0.8
REVIEW_REFUND_ABOVE_BRL = 200.0


class CaseStore:
    """File access for one repository root. Every path is built from a validated case_id."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.outputs = self.root / "outputs"
        self.trace_path = self.root / "traces" / "trace.jsonl"
        self.flags_path = self.root / "review" / "flags.jsonl"
        self._lock = threading.Lock()

    # --- validation -------------------------------------------------------------------
    @staticmethod
    def check_case_id(case_id: str) -> str:
        if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
            raise ToolError(f"invalid case_id {case_id!r}: must match {CASE_ID_PATTERN.pattern}")
        return case_id

    @staticmethod
    def check_reason_code(reason_code: str) -> str:
        if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
            raise ToolError(
                f"invalid reason_code {reason_code!r}: must match {REASON_CODE_PATTERN.pattern}"
            )
        return reason_code

    # --- reads --------------------------------------------------------------------------
    def output(self, case_id: str) -> dict[str, Any]:
        path = self.outputs / f"{self.check_case_id(case_id)}.json"
        if path.parent != self.outputs or not path.is_file():
            raise ToolError(f"no output for case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def case_ids(self) -> list[str]:
        if not self.outputs.is_dir():
            return []
        return sorted(p.stem for p in self.outputs.glob("*.json")
                      if CASE_ID_PATTERN.fullmatch(p.stem))

    def events(self, case_id: str) -> list[dict[str, Any]]:
        if not self.trace_path.is_file():
            return []
        events = []
        with self.trace_path.open(encoding="utf-8") as handle:
            for line in handle:
                if f'"{case_id}"' not in line:
                    continue
                event = json.loads(line)
                if event.get("case_id") == case_id:
                    events.append(event)
        return events

    def flags(self) -> list[dict[str, Any]]:
        if not self.flags_path.is_file():
            return []
        with self.flags_path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    # --- the one write ----------------------------------------------------------------
    def add_flag(self, case_id: str, reason_code: str) -> tuple[dict[str, Any], bool]:
        """Idempotent on (case_id, reason_code): a second call returns the first flag."""
        self.check_case_id(case_id)
        self.check_reason_code(reason_code)
        self.output(case_id)  # only existing cases can be flagged
        with self._lock:
            for flag in self.flags():
                if flag["case_id"] == case_id and flag["reason_code"] == reason_code:
                    return flag, False
            flag = {"case_id": case_id, "reason_code": reason_code,
                    "flagged_at": datetime.now(UTC).isoformat(timespec="seconds")
                    .replace("+00:00", "Z")}
            self.flags_path.parent.mkdir(parents=True, exist_ok=True)
            with self.flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(flag, ensure_ascii=False) + "\n")
            return flag, True


def review_payload(store: CaseStore, case_id: str) -> dict[str, Any]:
    """Everything the review screen shows for one case (no prompts, keys or raw evidence data)."""
    output = store.output(case_id)
    events = store.events(case_id)
    consumed_by: dict[str, list[dict[str, str]]] = {}
    for event in events:
        if event.get("event_type") != "tool_result_consumed":
            continue
        for ref in event.get("evidence_refs") or []:
            consumed_by.setdefault(ref, []).append(
                {"actor": event.get("actor", ""), "tool_name": event.get("tool_name") or ""})

    evidence = []
    for ref in output.get("evidence_refs", []):
        links = consumed_by.get(ref, [])
        evidence.append({
            "evidence_ref": ref,
            "linked": bool(links),
            "consumed_by": sorted({link["actor"] for link in links}) or [UNLINKED],
            "tools": sorted({link["tool_name"] for link in links if link["tool_name"]}),
        })

    timeline = [{
        "occurred_at": event.get("occurred_at"),
        "actor": event.get("actor"),
        "event_type": event.get("event_type"),
        "decision_code": event.get("decision_code"),
        "target": event.get("target"),
        "tool_name": event.get("tool_name"),
    } for event in events]

    assessment = output["assessment"]
    money = output["financial_resolution"]
    reasons = []
    if assessment["confidence"] < REVIEW_CONFIDENCE_BELOW:
        reasons.append("LOW_CONFIDENCE")
    if money["recommended_refund_brl"] > REVIEW_REFUND_ABOVE_BRL:
        reasons.append("HIGH_REFUND")
    if output.get("data_conflicts"):
        reasons.append("DATA_CONFLICT")
    unlinked = [item["evidence_ref"] for item in evidence if not item["linked"]]
    if unlinked:
        reasons.append("UNLINKED_EVIDENCE")

    return {
        "case_id": case_id,
        "assessment": assessment,
        "financial_resolution": {
            "currency": money["currency"],
            "recommended_refund_brl": money["recommended_refund_brl"],
            "refund_lines": money["refund_lines"],
        },
        "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
        "ranked_causes": output["root_cause_analysis"]["ranked_causes"],
        "data_conflicts": output.get("data_conflicts", []),
        "resolution_actions": output.get("resolution_actions", []),
        "timeline": timeline,
        "evidence": evidence,
        "unlinked_evidence_refs": unlinked,
        "review": {"needs_human_review": bool(reasons), "reasons": reasons},
        "flags": [f for f in store.flags() if f["case_id"] == case_id],
    }


def review_text(payload: dict[str, Any]) -> str:
    """Plain-text rendering for hosts that do not support MCP Apps."""
    a = payload["assessment"]
    money = payload["financial_resolution"]
    lines = [
        f"Case {payload['case_id']}: {a['primary_issue']} / {a['case_status']} "
        f"(confidence {a['confidence']})",
        f"Refund: {money['recommended_refund_brl']} {money['currency']} in "
        f"{len(money['refund_lines'])} line(s)",
        "Responsible: " + (", ".join(
            f"{p['party_type']}:{p['party_id'] or '-'}" for p in payload["responsible_parties"])
            or "none"),
        f"Data conflicts: {len(payload['data_conflicts'])}",
        f"Trace events: {len(payload['timeline'])}",
        "Evidence:",
    ]
    lines += [f"  {e['evidence_ref']} <- {', '.join(e['consumed_by'])}"
              for e in payload["evidence"]]
    review = payload["review"]
    lines.append("Human review: " + (", ".join(review["reasons"]) if review["needs_human_review"]
                                     else "not required"))
    return "\n".join(lines)


def build_server(root: Path | str = ".") -> MCPServer:
    store = CaseStore(Path(root))
    apps = Apps()

    @apps.tool(resource_uri=UI_URI, name="review_case",
               description="Review one case: assessment, refund lines, responsible parties, "
               "data conflicts, trace timeline and which agent consumed each evidence_ref.")
    def review_case(case_id: str) -> CallToolResult:
        payload = review_payload(store, store.check_case_id(case_id))
        return CallToolResult(content=[TextContent(type="text", text=review_text(payload))],
                              structured_content=payload)

    @apps.tool(resource_uri=UI_URI, visibility=["app"], name="flag_case",
               description="Mark a case for manual re-check (UI only). Idempotent per "
               "(case_id, reason_code); never modifies outputs/.")
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        flag, created = store.add_flag(case_id, reason_code)
        result = {"flag": flag, "created": created}
        verb = "flagged" if created else "already flagged"
        return CallToolResult(
            content=[TextContent(type="text", text=f"{case_id} {verb} as {reason_code}")],
            structured_content=result)

    apps.add_html_resource(UI_URI, HTML_PATH.read_text(encoding="utf-8"),
                           name="case-review", title="Case review",
                           description="Human review screen for one case", prefers_border=True)

    server = MCPServer("case-review", instructions="Read-only review of Day 24 agent outputs. "
                       "Call review_case(case_id) to show a case; list_cases() to browse.",
                       extensions=[apps])

    @server.tool(description="All cases with an output: primary issue, status, confidence, "
                 "refund and whether a human should review it.")
    def list_cases() -> dict[str, Any]:
        rows = []
        for case_id in store.case_ids():
            output = store.output(case_id)
            a = output["assessment"]
            refund = output["financial_resolution"]["recommended_refund_brl"]
            rows.append({
                "case_id": case_id, "primary_issue": a["primary_issue"],
                "case_status": a["case_status"], "confidence": a["confidence"],
                "refund_brl": refund,
                "needs_human_review": a["confidence"] < REVIEW_CONFIDENCE_BELOW
                or refund > REVIEW_REFUND_ABOVE_BRL or bool(output.get("data_conflicts")),
            })
        return {"count": len(rows), "cases": rows}

    @server.tool(description="Cases flagged by a reviewer in the UI (review/flags.jsonl).")
    def list_flagged() -> dict[str, Any]:
        flags = store.flags()
        return {"count": len(flags), "flags": flags}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="case-review MCP Apps server")
    parser.add_argument("--root", default=".", help="repository root with outputs/ and traces/")
    parser.add_argument("--http", action="store_true", help="serve Streamable HTTP on /mcp")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    server = build_server(args.root)
    if args.http:
        import uvicorn

        uvicorn.run(server.streamable_http_app(), host=args.host, port=args.port,
                    log_level="warning")
    else:
        server.run()


if __name__ == "__main__":
    main()
