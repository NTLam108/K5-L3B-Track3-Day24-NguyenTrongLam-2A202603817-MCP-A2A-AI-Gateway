"""AG-UI backend: stream a live `solve_case` investigation, then answer follow-up questions.

``POST /agui`` takes an AG-UI ``RunAgentInput`` and answers with SSE:

* investigate (``forwardedProps.action = "investigate"`` or the user message is a case id):
  RUN_STARTED, STATE_SNAPSHOT, then for each MCP call TOOL_CALL_START/ARGS/END/RESULT, for each
  ``task_assigned``/``handoff`` STEP_STARTED/STEP_FINISHED, for each trace event
  ``STATE_DELTA add /timeline/-``, finally ``STATE_DELTA replace /output`` + a summary message and
  RUN_FINISHED (or RUN_ERROR);
* chat: a TEXT_MESSAGE answered only from the output stored for the same ``threadId``.

``solve_case`` is not modified: the gateway and the trace writer are wrapped by observers.
The demo trace goes to ``traces/agui-trace.jsonl``, never into the graded ``traces/trace.jsonl``.

Run:  python -m advanced.agui --root . --port 8770   (needs `day24 mock-server` running)
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ag_ui.core import (
    BaseEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder

from student_agent.cases import CASE_ID_PATTERN
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.llm_gateway import LLMGateway, build_llm_gateway_from_env, json_object_validator
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

Emit = Callable[[BaseEvent], None]
Solver = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]
GatewayFactory = Callable[[], AbstractAsyncContextManager[ResilientGateway]]
CaseLoader = Callable[[str], dict[str, Any]]

TRACE_FIELDS = ("event_type", "actor", "target", "decision_code", "tool_name", "occurred_at")


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# --- observers --------------------------------------------------------------------------------
class ObservingGateway:
    """Same interface as ResilientGateway; turns every logical MCP call into TOOL_CALL_* events.

    TOOL_CALL_RESULT carries only a summary (evidence_ref, domain, found, retries), never ``data``.
    """

    def __init__(self, inner: ResilientGateway, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self.stats = inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    def _start(self, tool: str, case_id: str, arguments: dict[str, Any]) -> str:
        call_id = _id("call")
        self._emit(ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool))
        self._emit(ToolCallArgsEvent(tool_call_id=call_id,
                                     delta=json.dumps({"case_id": case_id, **arguments})))
        self._emit(ToolCallEndEvent(tool_call_id=call_id))
        return call_id

    def _finish(self, call_id: str, tool: str, arguments: dict[str, Any], retries: int,
                evidence: dict[str, Any] | None, error_kind: str | None) -> None:
        if evidence is not None:
            summary = {"status": "ok", "evidence_ref": evidence["evidence_ref"],
                       "domain": evidence.get("domain"),
                       "found": bool(evidence.get("data", {}).get("found", True)),
                       "retries": retries}
        else:
            summary = {"status": "failed", "error_kind": error_kind, "retries": retries}
        self._emit(ToolCallResultEvent(message_id=_id("msg"), tool_call_id=call_id,
                                       role="tool", content=json.dumps(summary)))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/tool_calls/-", "value": {
            "tool_call_id": call_id, "tool": tool, "args": arguments, **summary}}]))

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        call_id = self._start(tool_name, case_id, arguments)
        before = self.stats.retries
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            self._finish(call_id, tool_name, arguments, self.stats.retries - before, None,
                         str(exc.kind))
            raise
        self._finish(call_id, tool_name, arguments, self.stats.retries - before, evidence, None)
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        call_id = self._start(tool_name, case_id, arguments)
        before = self.stats.retries
        outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        self._finish(call_id, tool_name, arguments, self.stats.retries - before,
                     outcome.evidence if outcome.ok else None,
                     None if outcome.ok else str(outcome.error_kind))
        return outcome


class ObservingTrace:
    """Writes the trace as usual (to a demo file) and mirrors it as STEP_* and STATE_DELTA."""

    def __init__(self, inner: TraceWriter, emit: Emit) -> None:
        self._inner = inner
        self._emit = emit
        self.open_steps: dict[str, str] = {}  # agent -> stepName of its running task
        self.events: list[dict[str, Any]] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        self.events.append(event)
        kind, actor, target = event["event_type"], event["actor"], event.get("target")
        if kind == "task_assigned" and target:
            self.close(target)
            step = f"{target}:{event.get('decision_code') or 'TASK'}"
            self.open_steps[target] = step
            self._emit(StepStartedEvent(step_name=step))
        self._emit(StateDeltaEvent(delta=[{"op": "add", "path": "/timeline/-", "value": {
            k: event[k] for k in TRACE_FIELDS if event.get(k) is not None}}]))
        if kind == "handoff" or (kind == "verification_completed" and actor == "verifier"):
            self.close(actor)
        return event

    def close(self, agent: str) -> None:
        step = self.open_steps.pop(agent, None)
        if step:
            self._emit(StepFinishedEvent(step_name=step))

    def close_all(self) -> None:
        for agent in list(self.open_steps):
            self.close(agent)


# --- answers from the output only ------------------------------------------------------------
INTENTS = ("refund", "responsible", "evidence", "issue", "conflict", "actions")
_INTENT_RULES = (
    ("evidence", ("bằng chứng", "evidence", "ref", "chứng cứ")),
    ("responsible", ("trách nhiệm", "responsible", "lỗi của ai", "ai chịu", "who")),
    ("refund", ("hoàn", "refund", "bao nhiêu", "tiền", "brl", "how much")),
    ("conflict", ("xung đột", "conflict", "lệch", "nguồn")),
    ("actions", ("hành động", "làm gì", "action", "next")),
    ("issue", ("vấn đề", "kết luận", "issue", "vì sao", "tại sao", "why", "confidence")),
)


def intent_by_rules(question: str) -> str:
    text = question.lower()
    for intent, words in _INTENT_RULES:
        if any(word in text for word in words):
            return intent
    return "help"


def answer_from_output(intent: str, record: dict[str, Any]) -> str:
    out = record["output"]
    a = out["assessment"]
    money = out["financial_resolution"]
    if intent == "refund":
        if not money["refund_lines"]:
            return (f"Không hoàn tiền: {out['case_id']} là {a['primary_issue']} "
                    f"({a['case_status']}).")
        lines = "; ".join(f"{line['reason_code']} {line['amount_brl']:.2f} BRL "
                          f"(entity {line['entity_id']})" for line in money["refund_lines"])
        return f"Hoàn {money['recommended_refund_brl']:.2f} BRL gồm: {lines}."
    if intent == "responsible":
        parties = out["root_cause_analysis"]["responsible_parties"]
        if not parties:
            return "Không bên nào chịu trách nhiệm: evidence không cho thấy lỗi."
        who = ", ".join(p["party_type"] + (f" {p['party_id']}" if p["party_id"] else "")
                        for p in parties)
        causes = ", ".join(c["cause_code"] for c in out["root_cause_analysis"]["ranked_causes"])
        return f"Bên chịu trách nhiệm: {who}. Nguyên nhân: {causes}."
    if intent == "evidence":
        by_ref = {}
        for event in record["timeline"]:
            if event.get("event_type") == "tool_result_consumed":
                for ref in event.get("evidence_refs") or []:
                    by_ref[ref] = f"{event['actor']}/{event.get('tool_name')}"
        if not out["evidence_refs"]:
            return "Output không trích dẫn evidence nào."
        refs = "; ".join(f"{ref} ({by_ref.get(ref, 'không liên kết')})"
                         for ref in out["evidence_refs"])
        return f"{len(out['evidence_refs'])} evidence được trích dẫn: {refs}."
    if intent == "conflict":
        if not out["data_conflicts"]:
            return "Không có xung đột nguồn dữ liệu trong case này."
        return "Xung đột: " + "; ".join(
            f"{c['field']} giữa {' và '.join(c['sources'])}, chọn {c['selected_source']} "
            f"({c['resolution_code']})" for c in out["data_conflicts"]) + "."
    if intent == "actions":
        return "Hành động đề xuất: " + (", ".join(out["resolution_actions"]) or "không có") + "."
    if intent == "issue":
        return (f"Kết luận: {a['primary_issue']}, trạng thái {a['case_status']}, confidence "
                f"{a['confidence']}. Nguyên nhân: "
                + ", ".join(c["cause_code"] for c in out["root_cause_analysis"]["ranked_causes"])
                + ".")
    return ("Tôi chỉ trả lời từ kết quả điều tra của case này. Hỏi về: số tiền hoàn, ai chịu "
            "trách nhiệm, bằng chứng, xung đột nguồn, kết luận, hành động.")


def summary_text(output: dict[str, Any]) -> str:
    a = output["assessment"]
    money = output["financial_resolution"]
    responsible = output["root_cause_analysis"]["responsible_parties"]
    parties = ", ".join(p["party_type"] for p in responsible)
    return (f"Đã điều tra xong {output['case_id']}: {a['primary_issue']} ({a['case_status']}, "
            f"confidence {a['confidence']}). Hoàn {money['recommended_refund_brl']:.2f} BRL. "
            f"Chịu trách nhiệm: {parties or 'không ai'}. {len(output['evidence_refs'])} evidence, "
            f"{len(output['data_conflicts'])} xung đột nguồn.")


def _text_events(text: str) -> list[BaseEvent]:
    message_id = _id("msg")
    chunks = re.findall(r"[^.;:]+[.;:]?\s*", text) or [text]
    return ([TextMessageStartEvent(message_id=message_id, role="assistant")]
            + [TextMessageContentEvent(message_id=message_id, delta=c) for c in chunks if c]
            + [TextMessageEndEvent(message_id=message_id)])


def _error_message(exc: BaseException) -> str:
    leaves = [exc]
    while leaves and isinstance(leaves[0], BaseExceptionGroup):
        leaves = list(leaves[0].exceptions)
    leaf = leaves[0] if leaves else exc
    return f"{type(leaf).__name__}: {leaf}"[:500]


# --- the agent ------------------------------------------------------------------------------------
@dataclass
class AguiAgent:
    load_case: CaseLoader
    gateway_factory: GatewayFactory
    trace_path: Path
    contracts: Contracts
    solver: Solver = solve_case
    llm: LLMGateway | None = None
    threads: dict[str, dict[str, Any]] = field(default_factory=dict)

    async def run(self, run_input: RunAgentInput) -> AsyncIterator[BaseEvent]:
        props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
        question = ""
        for message in reversed(run_input.messages):
            if getattr(message, "role", None) == "user" and isinstance(message.content, str):
                question = message.content.strip()
                break
        case_id = str(props.get("case_id") or "").strip().upper()
        if not case_id and CASE_ID_PATTERN.fullmatch(question.upper()):
            case_id = question.upper()
        if props.get("action") == "investigate" or (case_id and props.get("action") != "chat"):
            async for event in self.investigate(run_input, case_id):
                yield event
        else:
            async for event in self.chat(run_input, question):
                yield event

    async def investigate(self, run_input: RunAgentInput, case_id: str
                          ) -> AsyncIterator[BaseEvent]:
        thread_id, run_id = run_input.thread_id, run_input.run_id
        yield RunStartedEvent(thread_id=thread_id, run_id=run_id)
        yield StateSnapshotEvent(snapshot={"status": "running", "case_id": case_id,
                                           "timeline": [], "tool_calls": [], "output": None})
        queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
        trace = ObservingTrace(TraceWriter(self.trace_path, self.contracts), queue.put_nowait)
        outcome: dict[str, Any] = {}

        async def work() -> None:
            try:
                if not CASE_ID_PATTERN.fullmatch(case_id):
                    raise ValueError(f"invalid case_id {case_id!r}")
                case = self.load_case(case_id)
                async with self.gateway_factory() as gateway:
                    observed = ObservingGateway(gateway, queue.put_nowait)
                    trace.emit(case_id=case_id, event_type="case_received", actor="coordinator")
                    try:
                        output = await self.solver(case, observed, trace)
                    finally:
                        observed.forget_case(case_id)
                    if output.get("case_id") != case_id:
                        raise ValueError("solver returned a mismatched case_id")
                    self.contracts.validate_output(output, f"output {case_id}")
                    trace.emit(case_id=case_id, event_type="case_finalized", actor="coordinator")
                    outcome["output"] = output
                    outcome["retries"] = gateway.stats.retries
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # any solver failure (incl. exception groups) -> RUN_ERROR
                outcome["error"] = _error_message(exc)
            finally:
                queue.put_nowait(None)

        task = asyncio.create_task(work())
        try:
            while (event := await queue.get()) is not None:
                yield event
            await task
            trace.close_all()
            for event in self._drain(queue):
                yield event
            if "error" in outcome:
                yield StateDeltaEvent(delta=[{"op": "replace", "path": "/status",
                                              "value": "error"}])
                yield RunErrorEvent(message=outcome["error"], code="SOLVE_CASE_FAILED")
                return
            output = outcome["output"]
            self.threads[thread_id] = {"case_id": case_id, "output": output,
                                       "timeline": trace.events}
            yield StateDeltaEvent(delta=[
                {"op": "replace", "path": "/output", "value": output},
                {"op": "replace", "path": "/status", "value": "done"},
                {"op": "add", "path": "/retries", "value": outcome["retries"]},
            ])
            for event in _text_events(summary_text(output)):
                yield event
            yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
        finally:
            if not task.done():  # client went away: stop the investigation, do not leak it
                task.cancel()

    @staticmethod
    def _drain(queue: asyncio.Queue[BaseEvent | None]) -> list[BaseEvent]:
        events = []
        while not queue.empty():
            item = queue.get_nowait()
            if item is not None:
                events.append(item)
        return events

    async def classify(self, question: str) -> str:
        fallback = intent_by_rules(question)
        if self.llm is None:
            return fallback
        result = await self.llm.complete(
            system="Classify the user's question about an investigated e-commerce complaint. "
                   'Reply with one JSON object {"intent": X}, X one of: '
                   + ", ".join(INTENTS) + ", help.",
            prompt=question,  # only the question: the model never sees case data
            validate=json_object_validator("intent"),
            fallback=lambda: {"intent": fallback},
        )
        intent = (result.parsed or {}).get("intent")
        return intent if intent in (*INTENTS, "help") else fallback

    async def chat(self, run_input: RunAgentInput, question: str) -> AsyncIterator[BaseEvent]:
        yield RunStartedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)
        record = self.threads.get(run_input.thread_id)
        if record is None:
            text = "Chưa có kết quả điều tra trong cuộc hội thoại này: hãy điều tra một case trước."
        else:
            text = answer_from_output(await self.classify(question), record)
        for event in _text_events(text):
            yield event
        yield RunFinishedEvent(thread_id=run_input.thread_id, run_id=run_input.run_id)


# --- HTTP app -----------------------------------------------------------------------------
def build_agent(root: Path) -> AguiAgent:
    root = root.resolve()
    contracts = Contracts(root / "contracts" / "schemas")

    def load_case(case_id: str) -> dict[str, Any]:
        path = root / "inputs" / f"{case_id}.json"
        if not CASE_ID_PATTERN.fullmatch(case_id) or not path.is_file():
            raise ValueError(f"unknown case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @asynccontextmanager
    async def gateway_factory() -> AsyncIterator[ResilientGateway]:
        settings = Settings.load(root)
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as raw:
            yield ResilientGateway(raw)

    return AguiAgent(load_case, gateway_factory, root / "traces" / "agui-trace.jsonl",
                     contracts, llm=build_llm_gateway_from_env())


def build_app(agent: AguiAgent) -> Any:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
    from starlette.routing import Route

    encoder = EventEncoder()
    page = (Path(__file__).with_name("index.html")).read_text(encoding="utf-8")

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(page)

    async def agui(request: Request) -> Any:
        try:
            run_input = RunAgentInput.model_validate(await request.json())
        except ValueError as exc:
            return JSONResponse({"error": f"invalid RunAgentInput: {exc}"[:500]}, status_code=422)

        async def stream() -> AsyncIterator[str]:
            async for event in agent.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/agui", agui, methods=["POST"])])


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="AG-UI investigation timeline + chat")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    uvicorn.run(build_app(build_agent(Path(args.root))), host="127.0.0.1", port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
