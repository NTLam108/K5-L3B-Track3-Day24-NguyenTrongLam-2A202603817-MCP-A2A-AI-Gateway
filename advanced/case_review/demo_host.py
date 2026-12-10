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

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = Path(__file__).with_name("demo_host.html").read_text(encoding="utf-8")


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
