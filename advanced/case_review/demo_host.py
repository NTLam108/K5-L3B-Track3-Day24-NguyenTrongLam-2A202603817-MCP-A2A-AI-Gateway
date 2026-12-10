"""Minimal MCP Apps host for the demo: sidebar + sandboxed iframe + postMessage JSON-RPC bridge.

It plays the part of a chat host: "the model" calls ``review_case`` when a case is clicked, the
host loads ``ui://case-review/review.html`` into ``<iframe sandbox="allow-scripts">``, answers
``ui/initialize``, pushes ``tool-input`` / ``tool-result`` and proxies the view's ``tools/call``
to the case-review server (in-process ``mcp.Client``). App-only tools (``flag_case``) are only
accepted when the call comes from the view, as ``_meta.ui.visibility`` requires.

Run:  python -m advanced.case_review.demo_host --root . --port 8765   then open http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Demo MCP Apps host · case-review</title>
<style>
  body { margin:0; font:14px/1.4 system-ui,"Segoe UI",sans-serif; color:#1d2433; display:grid;
         grid-template-columns:300px 1fr; height:100vh; background:#eef1f5; }
  aside { background:#1a3355; color:#e8eef7; overflow:auto; padding:12px; }
  aside h1 { font-size:15px; margin:0 0 4px; } aside p { margin:0 0 10px; color:#a9b8cf; font-size:12px; }
  .case { display:block; width:100%; text-align:left; border:0; border-radius:6px; margin:2px 0;
          padding:6px 8px; background:transparent; color:inherit; cursor:pointer; font:inherit; }
  .case:hover, .case.active { background:#2e548a; }
  .case small { display:block; color:#a9b8cf; } .dot { color:#ffb4ab; }
  main { overflow:auto; padding:16px; }
  .chat { background:#fff; border-radius:10px; padding:10px 14px; margin-bottom:10px;
          box-shadow:0 1px 2px rgba(0,0,0,.06); }
  .chat code { background:#f1f4f8; padding:1px 4px; border-radius:4px; }
  iframe { width:100%; border:1px solid #d5dbe4; border-radius:10px; background:#fff; height:400px; }
  #log { font:12px ui-monospace,Consolas,monospace; background:#0f1b2d; color:#cfe1ff; border-radius:10px;
         padding:8px 10px; margin-top:10px; max-height:160px; overflow:auto; white-space:pre; }
</style></head>
<body>
<aside><h1>case-review</h1><p>Demo host · MCP Apps (ui://). Bấm một case = model gọi <b>review_case</b>.
  <span class="dot">●</span> = nên có người duyệt.</p><div id="cases"></div></aside>
<main>
  <div class="chat" id="prompt">Chọn một case ở bên trái.</div>
  <div id="frameHost"></div>
  <div id="log"></div>
</main>
<script>
"use strict";
let frame = null, pendingResult = null, pendingArgs = null;
const log = (line) => { const l = document.getElementById("log"); l.textContent += line + "\\n"; l.scrollTop = l.scrollHeight; };
async function api(path, body) {
  const r = await fetch(path, body ? {method:"POST", headers:{"content-type":"application/json"}, body:JSON.stringify(body)} : {});
  return r.json();
}
function reply(id, result) { frame.contentWindow.postMessage({jsonrpc:"2.0", id, result}, "*"); }
function notify(method, params) { log("host → view  " + method); frame.contentWindow.postMessage({jsonrpc:"2.0", method, params}, "*"); }

window.addEventListener("message", async (event) => {
  if (!frame || event.source !== frame.contentWindow) return;
  const msg = event.data; if (!msg || msg.jsonrpc !== "2.0") return;
  log("view → host  " + msg.method + (msg.method === "tools/call" ? " " + msg.params.name + " " + JSON.stringify(msg.params.arguments) : ""));
  if (msg.method === "ui/initialize") {
    reply(msg.id, {protocolVersion:"2026-01-26", hostInfo:{name:"day24-demo-host", version:"1.0.0"},
                   hostCapabilities:{serverTools:{}}, hostContext:{theme:"light", displayMode:"inline"}});
  } else if (msg.method === "ui/notifications/initialized") {
    notify("ui/notifications/tool-input", {arguments: pendingArgs});
    notify("ui/notifications/tool-result", pendingResult);
  } else if (msg.method === "tools/call") {
    const result = await api("/api/call", {name: msg.params.name, arguments: msg.params.arguments, caller: "app"});
    reply(msg.id, result);
  } else if (msg.method === "ui/notifications/size-changed") {
    frame.style.height = Math.min(Math.max(msg.params.height + 4, 200), 4000) + "px";
  } else if (msg.id !== undefined) {
    frame.contentWindow.postMessage({jsonrpc:"2.0", id:msg.id, error:{code:-32601, message:"not supported"}}, "*");
  }
});

async function review(caseId) {
  document.querySelectorAll(".case").forEach((b) => b.classList.toggle("active", b.dataset.id === caseId));
  document.getElementById("prompt").textContent = "Model gọi tool review_case(case_id=\\"" + caseId + "\\") → host hiển thị UI ui://case-review/review.html";
  pendingArgs = {case_id: caseId};
  pendingResult = await api("/api/call", {name:"review_case", arguments: pendingArgs, caller:"model"});
  const html = (await api("/api/resource")).text;
  const holder = document.getElementById("frameHost"); holder.textContent = "";
  frame = document.createElement("iframe");
  frame.setAttribute("sandbox", "allow-scripts");   // no same-origin: the view cannot read the host
  frame.srcdoc = html; holder.appendChild(frame);
}

(async () => {
  const data = (await api("/api/call", {name:"list_cases", arguments:{}, caller:"model"})).structuredContent;
  const box = document.getElementById("cases");
  for (const c of data.cases) {
    const b = document.createElement("button"); b.className = "case"; b.dataset.id = c.case_id;
    const title = document.createElement("span"); title.textContent = c.case_id + (c.needs_human_review ? " ●" : "");
    const sub = document.createElement("small"); sub.textContent = c.primary_issue + " · " + c.confidence + " · " + c.refund_brl + " BRL";
    b.append(title, sub); b.onclick = () => review(c.case_id); box.appendChild(b);
  }
  const first = new URLSearchParams(location.search).get("case");
  if (first) review(first);
})();
</script></body></html>
"""


def build_app(root: Path) -> Starlette:
    server = build_server(root)

    async def visibility() -> dict[str, list[str]]:
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
        return {t.name: ((t.meta or {}).get("ui") or {}).get("visibility", ["model", "app"])
                for t in tools}

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML)

    async def resource(_: Request) -> JSONResponse:
        async with Client(server) as client:
            contents = (await client.read_resource(UI_URI)).contents[0]
        return JSONResponse({"mimeType": contents.mime_type, "text": contents.text})

    async def call(request: Request) -> JSONResponse:
        body = await request.json()
        name, caller = body.get("name"), body.get("caller", "model")
        allowed = (await visibility()).get(name)
        if allowed is None or caller not in allowed:
            return JSONResponse({"isError": True, "content": [
                {"type": "text", "text": f"tool {name!r} is not visible to {caller}"}]})
        async with Client(server) as client:
            result = await client.call_tool(name, body.get("arguments") or {})
        return JSONResponse(json.loads(result.model_dump_json(by_alias=True, exclude_none=True)))

    return Starlette(routes=[Route("/", index), Route("/api/resource", resource),
                             Route("/api/call", call, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(description="demo MCP Apps host for case-review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    import uvicorn

    uvicorn.run(build_app(Path(args.root)), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
