"""Multi-agent complaint investigation (Day 24, L3A).

Coordinator -> specialist agents (order, payment, shipment, refund, policy) -> verifier.
Every fact used in a conclusion comes from an MCP evidence envelope obtained in *this* case;
the customer's message is only used to route the investigation, never as a fact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

# Claim categories read from the customer message (routing only, never evidence).
CLAIM_DUPLICATE = "DUPLICATE_CHARGE_CLAIM"
CLAIM_OVERCHARGE = "OVERCHARGE_CLAIM"
CLAIM_PAYMENT = "PAYMENT_CLAIM"
CLAIM_LATE = "LATE_DELIVERY_CLAIM"
CLAIM_NOT_RECEIVED = "NOT_RECEIVED_CLAIM"
CLAIM_REFUND = "REFUND_CLAIM"
CLAIM_CANCELED = "CANCELED_CHARGED_CLAIM"
CLAIM_UNAVAILABLE = "UNAVAILABLE_CLAIM"
CLAIM_UNKNOWN = "UNKNOWN_CLAIM"

_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (CLAIM_UNAVAILABLE, ("unavailable", "out of stock")),
    (CLAIM_REFUND, ("haven't received my refund", "where is the refund", "refund for canceled")),
    (CLAIM_CANCELED, ("canceled", "cancelled")),
    (CLAIM_DUPLICATE, ("twice", "double charge", "more than one charge", "several payments")),
    (CLAIM_OVERCHARGE, ("charged more", "does not match", "amount taken")),
    (CLAIM_NOT_RECEIVED, ("never received", "not received", "didn't receive")),
    (CLAIM_LATE, ("late", "after the promised", "delay")),
    (CLAIM_PAYMENT, ("payment", "charge", "paid")),
)
PAYMENT_CLAIMS = {CLAIM_DUPLICATE, CLAIM_OVERCHARGE, CLAIM_PAYMENT}
DELIVERY_CLAIMS = {CLAIM_LATE, CLAIM_NOT_RECEIVED}

ORDER_ID = re.compile(r"\b[0-9a-f]{32}\b")
MONEY_EPS = 0.01
HIGH, MEDIUM, LOW, DEGRADED = 0.95, 0.85, 0.3, 0.2


def classify_claim(message: str) -> str:
    """Keyword rules: first matching category wins (ordered from most to least specific)."""
    text = message.lower()
    for code, words in _RULES:
        if any(word in text for word in words):
            return code
    return CLAIM_UNKNOWN


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def _money(value: float) -> float:
    return round(float(value), 2)


@dataclass
class Investigation:
    """Shared state of one case: received evidence and the draft conclusion."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received: dict[str, str] = field(default_factory=dict)  # evidence_ref -> tool
    cited: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)  # tools that failed after retries

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    # --- trace helpers ------------------------------------------------------------------
    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, **attributes: Any) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code,
                        attributes=attributes or None)

    # --- evidence access (the only way an agent sees data) -------------------------------
    async def fetch(self, agent: str, tool: str, **arguments: str) -> dict[str, Any] | None:
        """Call one MCP tool for this case; ``None`` when the source stayed unreachable."""
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **arguments)
        if not outcome.ok or outcome.evidence is None:
            self.unavailable.append(tool)
            self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                            target="coordinator", decision_code="SOURCE_UNAVAILABLE",
                            tool_name=tool,
                            attributes={"error_kind": str(outcome.error_kind)})
            return None
        evidence = outcome.evidence
        ref = evidence["evidence_ref"]
        self.received[ref] = tool
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence

    def cite(self, *evidences: dict[str, Any] | None) -> None:
        for evidence in evidences:
            if evidence is not None and evidence["evidence_ref"] not in self.cited:
                self.cited.append(evidence["evidence_ref"])


# --- specialist agents ----------------------------------------------------------------------
async def order_agent(inv: Investigation, order_id: str) -> dict[str, Any] | None:
    inv.assign("order-agent", "LOOKUP_ORDER")
    order = await inv.fetch("order-agent", "get_order", order_id=order_id)
    if order is None:
        return None
    found = order["data"].get("found", True)
    inv.handoff("order-agent", "ORDER_FOUND" if found else "ORDER_NOT_FOUND",
                order_status=order["data"].get("order_status"))
    return order


async def items_agent(inv: Investigation, order_id: str) -> dict[str, Any] | None:
    inv.assign("order-agent", "LOOKUP_ITEMS")
    items = await inv.fetch("order-agent", "get_order_items", order_id=order_id)
    if items is not None:
        inv.handoff("order-agent", "ITEMS_FOUND" if items["data"].get("items") else "NO_ITEMS",
                    item_count=len(items["data"].get("items", [])))
    return items


async def payment_agent(inv: Investigation, order_id: str) -> dict[str, Any] | None:
    inv.assign("payment-agent", "CHECK_PAYMENTS")
    payments = await inv.fetch("payment-agent", "get_payments", order_id=order_id)
    if payments is not None:
        captured = [p for p in payments["data"].get("payments", []) if _is_captured(p)]
        inv.handoff("payment-agent", "PAYMENTS_FOUND" if captured else "NO_CAPTURES",
                    captures=len(captured),
                    captured_total=_money(sum(p["payment_value"] for p in captured)))
    return payments


async def shipment_agent(inv: Investigation, order_id: str) -> dict[str, Any] | None:
    inv.assign("shipment-agent", "CHECK_SHIPMENT")
    shipment = await inv.fetch("shipment-agent", "get_shipment", order_id=order_id)
    if shipment is not None:
        found = shipment["data"].get("found", True)
        inv.handoff("shipment-agent", "SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND")
    return shipment


async def refund_agent(inv: Investigation, order_id: str) -> dict[str, Any] | None:
    inv.assign("refund-agent", "CHECK_REFUNDS")
    refunds = await inv.fetch("refund-agent", "get_refunds", order_id=order_id)
    if refunds is not None:
        rows = refunds["data"].get("refunds", [])
        inv.handoff("refund-agent", "REFUNDS_FOUND" if rows else "NO_REFUNDS",
                    refund_count=len(rows))
    return refunds


async def policy_agent(inv: Investigation, topic: str, rule: str) -> dict[str, Any] | None:
    inv.assign("policy-agent", f"POLICY_{topic.upper()}")
    policy = await inv.fetch("policy-agent", "get_policy", topic=topic)
    if policy is not None:
        inv.trace.emit(case_id=inv.cid, event_type="policy_decided", actor="policy-agent",
                       decision_code=rule, evidence_refs=[policy["evidence_ref"]])
        inv.handoff("policy-agent", rule)
    return policy


# --- reasoning helpers ------------------------------------------------------------------------
def _is_captured(payment: dict[str, Any]) -> bool:
    return str(payment.get("status", "captured")).lower() == "captured"


def _captures(payments: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [p for p in payments["data"].get("payments", []) if _is_captured(p)]
    return sorted(rows, key=lambda p: (p.get("payment_sequential") or 0, p["payment_reference"]))


def _items_total(items: dict[str, Any]) -> float:
    return _money(sum(i["price"] + i["freight_value"] for i in items["data"].get("items", [])))


def _freight_total(items: dict[str, Any]) -> float:
    return _money(sum(i["freight_value"] for i in items["data"].get("items", [])))


def _duplicate_captures(captures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Captures repeating an earlier one with the same authorization_id and amount."""
    seen: set[tuple[str, float]] = set()
    duplicates = []
    for payment in captures:
        key = (payment.get("authorization_id") or "", _money(payment["payment_value"]))
        if key[0] and key in seen:
            duplicates.append(payment)
        seen.add(key)
    return duplicates


def _output(
    inv: Investigation,
    *,
    issue: str,
    status: str,
    confidence: float,
    causes: list[str],
    parties: list[tuple[str, str | None]],
    lines: list[tuple[str, float, str | None]] | None = None,
    actions: list[str] | None = None,
    entities: dict[str, list[str]] | None = None,
    conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    entities = entities or {}
    refund_lines = [{"reason_code": code, "amount_brl": _money(amount), "entity_id": entity}
                    for code, amount, entity in lines or []]
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": inv.cid,
        "assessment": {"primary_issue": issue, "case_status": status,
                       "confidence": round(confidence, 2)},
        "affected_entities": {
            key: list(dict.fromkeys(v for v in entities.get(key, []) if v))[:20]
            for key in ("order_ids", "item_ids", "seller_ids", "payment_references",
                        "shipment_ids")
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": c, "rank": n} for n, c in enumerate(causes, 1)][:5],
            "responsible_parties": [{"party_type": t, "party_id": p} for t, p in parties][:5],
        },
        "evidence_refs": list(inv.cited)[:30],
        "data_conflicts": conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _money(sum(line["amount_brl"] for line in refund_lines)),
            "refund_lines": refund_lines,
        },
        "resolution_actions": list(dict.fromkeys(actions or [])),
    }


def _insufficient(inv: Investigation, cause: str, order_id: str | None,
                  confidence: float = LOW) -> dict[str, Any]:
    return _output(
        inv, issue="insufficient_evidence", status="needs_investigation", confidence=confidence,
        causes=[cause], parties=[("unknown", None)],
        actions=["REQUEST_CUSTOMER_INFORMATION", "ESCALATE_TO_MANUAL_REVIEW"],
        entities={"order_ids": [order_id] if order_id and inv.cited else []},
    )


# --- investigation branches ---------------------------------------------------------------
async def _investigate_refund_flow(
    inv: Investigation, order: dict[str, Any], order_id: str, status: str
) -> dict[str, Any]:
    """Canceled / unavailable orders: was the money taken, and is a refund under way?"""
    refunds = await refund_agent(inv, order_id)
    if refunds is None:
        inv.cite(order)
        return _insufficient(inv, "REFUND_SOURCE_UNAVAILABLE", order_id, DEGRADED)
    rows = refunds["data"].get("refunds", [])
    received_at = _ts(inv.case.get("received_at"))

    failed = [r for r in rows if str(r.get("status")).lower() == "failed"]
    pending = [r for r in rows if str(r.get("status")).lower() == "pending"]
    if failed:
        policy = await policy_agent(inv, "refund_sla", "REISSUE_FAILED_REFUND")
        inv.cite(order, refunds, policy)
        return _output(
            inv, issue="refund_failed", status="action_required",
            confidence=HIGH if policy else MEDIUM - 0.15,
            causes=["REFUND_FAILED_AT_PAYMENT_PROVIDER"],
            parties=[("payment_provider", None)],
            lines=[("REFUND_REISSUE", r["amount"], r["refund_id"]) for r in failed],
            actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
            entities={"order_ids": [order_id],
                      "payment_references": [r.get("payment_reference") for r in failed]},
        )
    if pending:
        policy = await policy_agent(inv, "refund_sla", "PENDING_WITHIN_SLA")
        inv.cite(order, refunds, policy)
        overdue = [r for r in pending
                   if received_at and _ts(r.get("expected_by"))
                   and received_at > _ts(r["expected_by"])]  # type: ignore[operator]
        if overdue:  # past the SLA: no rule in policy covers it, escalate instead of guessing
            return _output(
                inv, issue="refund_pending", status="needs_investigation", confidence=0.6,
                causes=["REFUND_PENDING_PAST_SLA"], parties=[("platform", None)],
                actions=["ESCALATE_TO_MANUAL_REVIEW"],
                entities={"order_ids": [order_id],
                          "payment_references": [r.get("payment_reference") for r in pending]},
            )
        return _output(
            inv, issue="refund_pending", status="no_action",
            confidence=HIGH if policy else MEDIUM - 0.15,
            causes=["REFUND_IN_PROGRESS_WITHIN_SLA"], parties=[],
            actions=["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"],
            entities={"order_ids": [order_id],
                      "payment_references": [r.get("payment_reference") for r in pending]},
        )

    # No refund under way: compare what was captured with what was refunded already.
    payments = await payment_agent(inv, order_id)
    items = await items_agent(inv, order_id) if status == "unavailable" else None
    if payments is None:
        inv.cite(order)
        return _insufficient(inv, "PAYMENT_SOURCE_UNAVAILABLE", order_id, DEGRADED)
    captures = _captures(payments)
    captured = _money(sum(p["payment_value"] for p in captures))
    refunded = _money(sum(r.get("amount", 0) for r in rows
                          if str(r.get("status")).lower() in {"completed", "succeeded", "paid"}))
    if captured - refunded <= MONEY_EPS:  # nothing (left) to give back: claim not supported
        inv.cite(order, payments, refunds)
        return _output(
            inv, issue="unsupported_claim", status="no_action", confidence=MEDIUM,
            causes=["NO_OUTSTANDING_CAPTURE"], parties=[],
            actions=["INFORM_CUSTOMER_NO_CHARGE_OUTSTANDING"],
            entities={"order_ids": [order_id],
                      "payment_references": [p["payment_reference"] for p in captures]},
        )
    policy = await policy_agent(inv, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    item_rows = items["data"].get("items", []) if items else []
    sellers = [i["seller_id"] for i in item_rows]
    if status == "unavailable":
        issue, cause, reason = ("unavailable_order_paid", "ITEM_UNAVAILABLE_AFTER_PAYMENT",
                                "UNAVAILABLE_ORDER_REFUND")
        parties = [("seller", s) for s in dict.fromkeys(sellers)] or [("platform", None)]
        inv.cite(order, items, payments, policy)
    else:
        issue, cause, reason = ("canceled_order_paid", "ORDER_CANCELED_AFTER_PAYMENT",
                                "CANCELED_ORDER_REFUND")
        parties = [("platform", None)]
        inv.cite(order, payments, policy)
    return _output(
        inv, issue=issue, status="action_required",
        confidence=HIGH if policy else MEDIUM - 0.15,
        causes=[cause], parties=parties,
        lines=[(reason, captured - refunded, order_id)],
        actions=["REFUND_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"],
        entities={"order_ids": [order_id],
                  "item_ids": [i["item_id"] for i in item_rows],
                  "seller_ids": sellers,
                  "payment_references": [p["payment_reference"] for p in captures]},
    )


async def _investigate_payments(
    inv: Investigation, order: dict[str, Any], order_id: str
) -> dict[str, Any]:
    """Several captures / wrong amount: duplicate vs overcharge vs valid split payment."""
    items = await items_agent(inv, order_id)
    payments = await payment_agent(inv, order_id)
    if items is None or payments is None:
        inv.cite(order, payments)
        return _insufficient(inv, "PAYMENT_SOURCE_UNAVAILABLE", order_id, DEGRADED)
    captures = _captures(payments)
    expected = _items_total(items)
    captured = _money(sum(p["payment_value"] for p in captures))
    duplicates = _duplicate_captures(captures)
    entities = {"order_ids": [order_id],
                "item_ids": [i["item_id"] for i in items["data"].get("items", [])],
                "seller_ids": [i["seller_id"] for i in items["data"].get("items", [])],
                "payment_references": [p["payment_reference"] for p in captures]}

    if duplicates:
        policy = await policy_agent(inv, "payments", "REFUND_DUPLICATE_CAPTURE")
        inv.cite(order, items, payments, policy)
        return _output(
            inv, issue="duplicate_charge", status="action_required",
            confidence=HIGH if policy else MEDIUM - 0.15,
            causes=["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"],
            parties=[("payment_provider", None)],
            lines=[("DUPLICATE_CAPTURE_REFUND", p["payment_value"], p["payment_reference"])
                   for p in duplicates],
            actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"], entities=entities,
        )
    if captured - expected > MONEY_EPS:
        policy = await policy_agent(inv, "payments", "REFUND_OVERCHARGE_DIFFERENCE")
        inv.cite(order, items, payments, policy)
        return _output(
            inv, issue="payment_mismatch", status="action_required",
            confidence=HIGH if policy else MEDIUM - 0.15,
            causes=["CAPTURED_ABOVE_ITEMS_PLUS_FREIGHT"], parties=[("platform", None)],
            lines=[("OVERCHARGE_REFUND", captured - expected, order_id)],
            actions=["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"], entities=entities,
        )
    if abs(captured - expected) <= MONEY_EPS and len(captures) > 1:
        policy = await policy_agent(inv, "payments", "SPLIT_PAYMENT_VALID")
        inv.cite(order, items, payments, policy)
        return _output(
            inv, issue="valid_split_payment", status="no_action",
            confidence=HIGH if policy else MEDIUM - 0.15,
            causes=["SPLIT_PAYMENT_SUM_MATCHES_ORDER"], parties=[],
            actions=["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"], entities=entities,
        )
    if abs(captured - expected) <= MONEY_EPS:  # one capture of exactly the order value
        policy = await policy_agent(inv, "payments", "SINGLE_CAPTURE_MATCHES_ORDER")
        inv.cite(order, items, payments, policy)
        return _output(
            inv, issue="unsupported_claim", status="no_action", confidence=MEDIUM,
            causes=["PAYMENT_MATCHES_ORDER_TOTAL"], parties=[],
            actions=["INFORM_CUSTOMER_CLAIM_NOT_SUPPORTED"], entities=entities,
        )
    # Captured less than the order value: no policy covers it, do not guess.
    inv.cite(order, items, payments)
    return _output(
        inv, issue="insufficient_evidence", status="needs_investigation", confidence=LOW,
        causes=["CAPTURED_BELOW_ORDER_TOTAL"], parties=[("unknown", None)],
        actions=["ESCALATE_TO_MANUAL_REVIEW"], entities=entities,
    )


async def _investigate_delivery(
    inv: Investigation, order: dict[str, Any], order_id: str
) -> dict[str, Any]:
    """Late / not received: carrier tracking vs promise date, then who caused the delay."""
    data = order["data"]
    shipment = await shipment_agent(inv, order_id)
    ship = shipment["data"] if shipment and shipment["data"].get("found", True) else {}
    conflicts: list[dict[str, Any]] = []
    policies: list[dict[str, Any] | None] = []

    order_delivered = data.get("order_delivered_customer_date")
    ship_delivered = ship.get("delivered_at")
    delivered = ship_delivered or order_delivered
    if ship_delivered and order_delivered and _ts(ship_delivered) != _ts(order_delivered):
        sources = await policy_agent(inv, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE")
        policies.append(sources)
        conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})
        delivered = ship_delivered
    estimated = ship.get("estimated_delivery_date") or data.get("order_estimated_delivery_date")

    if shipment is None and not order_delivered:
        inv.cite(order)
        return _insufficient(inv, "SHIPMENT_SOURCE_UNAVAILABLE", order_id, DEGRADED)
    if not delivered or not estimated:
        # Not delivered (yet): "never received" cannot be confirmed or refuted from evidence.
        inv.cite(order, shipment)
        return _output(
            inv, issue="insufficient_evidence", status="needs_investigation", confidence=LOW,
            causes=["NO_DELIVERY_RECORD"], parties=[("unknown", None)],
            actions=["OPEN_CARRIER_INVESTIGATION", "ESCALATE_TO_MANUAL_REVIEW"],
            entities={"order_ids": [order_id], "shipment_ids": [ship.get("shipment_id")]},
            conflicts=conflicts,
        )

    late_days = (_ts(delivered).date() - _ts(estimated).date()).days  # type: ignore[union-attr]
    late_policy = await policy_agent(inv, "late_delivery",
                                     "LATE_REFUND_FREIGHT" if late_days > 0 else "ON_TIME")
    policies.insert(0, late_policy)
    base_conf = HIGH if late_policy else MEDIUM - 0.15

    if late_days <= 0:  # delivered on/before the promised calendar day: claim contradicted
        inv.cite(order, shipment, *policies)
        return _output(
            inv, issue="unsupported_claim", status="no_action", confidence=base_conf,
            causes=["DELIVERED_ON_OR_BEFORE_ESTIMATE"], parties=[],
            actions=["INFORM_CUSTOMER_DELIVERY_RECORD"],
            entities={"order_ids": [order_id], "shipment_ids": [ship.get("shipment_id")]},
            conflicts=conflicts,
        )

    items = await items_agent(inv, order_id)
    item_rows = items["data"].get("items", []) if items else []
    limits = [_ts(i.get("shipping_limit_date")) for i in item_rows if i.get("shipping_limit_date")]
    limit = max(limits) if limits else _ts(ship.get("shipping_limit_date"))
    handed = _ts(ship.get("handed_to_carrier_at") or data.get("order_delivered_carrier_date"))
    if items is None or limit is None or handed is None:
        base_conf -= 0.25  # responsibility decided on partial evidence
    seller_late = bool(limit and handed and handed > limit)
    carrier = ship.get("carrier_id")
    if seller_late:
        issue, cause = "late_delivery_seller", "SELLER_HANDED_OVER_AFTER_SHIPPING_LIMIT"
        parties = [("seller", s) for s in dict.fromkeys(i["seller_id"] for i in item_rows)]
        parties = parties or [("seller", None)]
    else:
        issue, cause = "late_delivery_logistics", "CARRIER_DELIVERED_AFTER_ESTIMATE"
        parties = [("logistics_provider", carrier)]
    inv.cite(order, items, shipment, *policies)
    freight = _freight_total(items) if items else 0.0
    return _output(
        inv, issue=issue, status="action_required", confidence=base_conf,
        causes=[cause], parties=parties,
        lines=[("LATE_DELIVERY_FREIGHT_REFUND", freight, order_id)] if freight else [],
        actions=["REFUND_FREIGHT", "NOTIFY_CUSTOMER"] if freight
        else ["ESCALATE_TO_MANUAL_REVIEW"],
        entities={"order_ids": [order_id],
                  "item_ids": [i["item_id"] for i in item_rows],
                  "seller_ids": [i["seller_id"] for i in item_rows],
                  "shipment_ids": [ship.get("shipment_id")]},
        conflicts=conflicts,
    )


# --- verifier -----------------------------------------------------------------------------------
def verify(inv: Investigation, output: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Cross-check the draft; a failed invariant downgrades the conclusion, never 'fixes' it."""
    assessment = output["assessment"]
    money = output["financial_resolution"]
    problems: list[str] = []
    total = _money(sum(line["amount_brl"] for line in money["refund_lines"]))
    if abs(total - money["recommended_refund_brl"]) > 0.005:
        problems.append("REFUND_LINES_MISMATCH")
    if any(ref not in inv.received for ref in output["evidence_refs"]):
        problems.append("UNKNOWN_EVIDENCE_REF")
    if assessment["primary_issue"] != "insufficient_evidence" and not output["evidence_refs"]:
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    if assessment["case_status"] == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not output["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if assessment["primary_issue"] == "insufficient_evidence" and (
        money["recommended_refund_brl"] > 0 or assessment["confidence"] > 0.5
    ):
        problems.append("INSUFFICIENT_EVIDENCE_OVERCONFIDENT")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    order_ids = output["affected_entities"]["order_ids"]
    if any(o not in inv.case.get("referenced_order_ids", []) for o in order_ids):
        problems.append("ENTITY_OUT_OF_SCOPE")
    for party in output["root_cause_analysis"]["responsible_parties"]:
        if party["party_type"] == "seller" and party["party_id"] and \
                party["party_id"] not in output["affected_entities"]["seller_ids"]:
            problems.append("SELLER_NOT_IN_EVIDENCE")

    if not problems:
        return output, "PASS"
    inv.cited = [ref for ref in inv.cited if ref in inv.received]
    order_id = order_ids[0] if order_ids else None
    downgraded = _insufficient(inv, "VERIFIER_" + problems[0], order_id, DEGRADED)
    return downgraded, "DOWNGRADED_" + problems[0]


# --- coordinator --------------------------------------------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator: route the complaint to specialists, assemble, then verify."""
    inv = Investigation(case, gateway, trace)
    claim = classify_claim(case.get("customer_message", ""))
    referenced = case.get("referenced_order_ids") or ORDER_ID.findall(
        case.get("customer_message", ""))[:1]
    order_id = referenced[0] if referenced else None

    if order_id is None:
        output = _insufficient(inv, "NO_ORDER_REFERENCED", None)
    else:
        order = await order_agent(inv, order_id)
        if order is None:  # source unreachable after retries: degrade, do not guess
            output = _insufficient(inv, "ORDER_SOURCE_UNAVAILABLE", order_id, DEGRADED)
        elif not order["data"].get("found", True):  # evidence of absence
            inv.cite(order)
            output = _insufficient(inv, "ORDER_NOT_FOUND", order_id)
        else:
            status = str(order["data"].get("order_status", "")).lower()
            if status in {"canceled", "cancelled", "unavailable"}:
                output = await _investigate_refund_flow(inv, order, order_id, status)
            elif claim in DELIVERY_CLAIMS:
                output = await _investigate_delivery(inv, order, order_id)
            elif claim in PAYMENT_CLAIMS:
                output = await _investigate_payments(inv, order, order_id)
            else:  # unclear claim on an active order: payments first, then delivery
                output = await _investigate_payments(inv, order, order_id)
                if output["assessment"]["primary_issue"] in {"unsupported_claim",
                                                             "valid_split_payment"}:
                    inv.cited.clear()
                    output = await _investigate_delivery(inv, order, order_id)

    trace.emit(case_id=inv.cid, event_type="task_assigned", actor="coordinator",
               target="verifier", decision_code="VERIFY_DRAFT",
               attributes={"claim": claim,
                           "draft_issue": output["assessment"]["primary_issue"]})
    output, verdict = verify(inv, output)
    trace.emit(case_id=inv.cid, event_type="verification_completed", actor="verifier",
               target="coordinator", decision_code=verdict,
               evidence_refs=output["evidence_refs"][:20] or None,
               attributes={"primary_issue": output["assessment"]["primary_issue"],
                           "degraded_sources": len(inv.unavailable)})
    return output
