"""Scripted AG-UI demo against a running `day24 mock-server --fault-rate 0.05`.

Investigates cases in the browser until one shows a retried MCP call that still finishes,
then asks three follow-up questions in the chat and saves screenshots.

    day24 mock-server --fault-rate 0.05          # other terminal
    python -m advanced.agui.demo --root .        # needs `pip install playwright` + Google Chrome
"""

from __future__ import annotations

import argparse
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, sync_playwright

from .backend import build_agent, build_app

SHOTS = Path(__file__).with_name("screenshots")
QUESTIONS = ("Hoàn bao nhiêu tiền?", "Ai chịu trách nhiệm?", "Bằng chứng nào?")


def _serve(root: Path, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(build_app(build_agent(root)), host="127.0.0.1",
                                           port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("AG-UI backend did not start")


def _investigate(page: Page, case_id: str) -> tuple[str, str]:
    page.fill("#caseId", case_id)
    page.click("#runBtn")
    page.wait_for_function("!document.getElementById('runBtn').disabled", timeout=60_000)
    return page.inner_text("#status"), page.inner_text("#retries")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--max-cases", type=int, default=40)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    SHOTS.mkdir(exist_ok=True)
    server = _serve(root, args.port)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1500, "height": 1350})
            page.goto(f"http://127.0.0.1:{args.port}/")
            chosen = None
            for n in range(1, args.max_cases + 1):
                case_id = f"L3A_MOCK_{n:03d}"
                status, retries = _investigate(page, case_id)
                print(case_id, status, retries)
                if status == "done" and retries != "retries: 0":
                    chosen = case_id
                    break
            if chosen is None:
                raise SystemExit("no retried call seen: is the mock server on --fault-rate?")
            page.screenshot(path=SHOTS / f"01_timeline_retry_{chosen}.png")
            for question in QUESTIONS:
                count = page.locator(".msg.assistant").count()
                page.fill("#question", question)
                page.click("#askBtn")
                page.wait_for_function(
                    f"document.querySelectorAll('.msg.assistant').length > {count}"
                    " && !document.getElementById('askBtn').disabled")
                print("Q:", question, "\nA:", page.locator(".msg.assistant").last.inner_text())
            page.screenshot(path=SHOTS / f"02_chat_{chosen}.png")
            print("events:\n" + page.inner_text("#events")[:1500])
            browser.close()
    finally:
        server.should_exit = True


if __name__ == "__main__":
    main()
