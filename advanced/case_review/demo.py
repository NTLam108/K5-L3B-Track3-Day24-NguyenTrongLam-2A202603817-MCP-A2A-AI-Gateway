"""Scripted demo: open the demo host in Chrome, review 3 cases, flag 1, save screenshots.

Needs `pip install playwright` and an installed Google Chrome (channel="chrome"; no browser
download). Run from the repo root after `day24 run`:

    python -m advanced.case_review.demo --root .
"""

from __future__ import annotations

import argparse
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import Page, sync_playwright

from .demo_host import build_app

SHOTS = Path(__file__).with_name("screenshots")
CASES = ("L3A_MOCK_021", "L3A_MOCK_007", "L3A_MOCK_005")
FLAG_CASE, FLAG_REASON = "L3A_MOCK_005", "WRONG_RESPONSIBLE_PARTY"


def _serve(root: Path, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(build_app(root), host="127.0.0.1", port=port,
                                           log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError("demo host did not start")


def _open(page: Page, case_id: str) -> None:
    page.click(f"button.case[data-id='{case_id}']")
    view = page.frame_locator("iframe")
    view.locator("#title").filter(has_text=case_id).wait_for()
    page.wait_for_timeout(300)  # let size-changed resize the iframe


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    SHOTS.mkdir(exist_ok=True)
    server = _serve(root, args.port)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1900})
            page.goto(f"http://127.0.0.1:{args.port}/")
            page.locator("button.case").first.wait_for()
            for n, case_id in enumerate(CASES, 1):
                _open(page, case_id)
                page.screenshot(path=SHOTS / f"0{n}_review_{case_id}.png")
                print("reviewed", case_id)

            view = page.frame_locator("iframe")
            view.locator("#reason").select_option(FLAG_REASON)
            view.locator("#flagBtn").click()
            view.locator("#status").filter(has_text="Đã").wait_for()
            first = view.locator("#status").inner_text()
            view.locator("#flagBtn").click()  # same (case_id, reason_code) again
            view.locator("#status").filter(has_text="idempotent").wait_for()
            second = view.locator("#status").inner_text()
            page.screenshot(path=SHOTS / f"04_flag_{FLAG_CASE}.png")
            view.locator("#flags").screenshot(path=SHOTS / "05_flag_box.png")
            print("flag #1:", first)
            print("flag #2:", second)
            print("host log:\n" + page.locator("#log").inner_text())
            browser.close()
    finally:
        server.should_exit = True


if __name__ == "__main__":
    main()
