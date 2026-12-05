"""Live browser qualification, never run against an existing Samwise instance.

Run with the runtime pins plus Playwright installed; pass --executable for
an installed Chromium-family browser. Only ephemeral browser contexts are used.
"""
import argparse
import json
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from samwise_companion.config import Settings
from samwise_companion.web.app import create_app


def workflows(browser, base, js):
    with browser.new_context(java_script_enabled=js, base_url=base) as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(10000)
        assert page.goto("/").ok
        assert context.request.get("/api/version").json()["version"] == "0.2.0"
        page.goto("/lab/session")
        page.reload()
        expect(page.get_by_text("session retained", exact=True).first).to_be_visible()
        page.goto("/lab")
        message = f"  Browser QA {js}: café ✓  "
        page.locator("#form-post-message").fill(message)
        page.locator("#form-post button").click()
        expect(page.locator("dd.pre")).to_be_visible()
        assert page.locator("dd.pre").text_content() == message
        print(f"JS={js}: session retained, exact Unicode/whitespace HTML round-trip")
        page.goto("/lab")
        page.locator("#counter button").click()
        expect(page.locator("h1")).to_contain_text("ounter")
        page.goto("/lab")
        page.locator("form[action='/lab/challenge/issue'] button").click()
        cid = page.locator(".challenge-id").text_content()
        nonce = page.get_by_test_id("challenge-nonce").text_content()
        page.goto("/lab")
        page.locator("#solve-challenge-id").fill(cid)
        page.locator("#solve-nonce").fill(nonce)
        page.locator("form[action='/lab/challenge/solve'] button").click()
        expect(page.get_by_text("solved", exact=True)).to_be_visible()
        page.goto("/lab")
        page.locator("#task-kind").select_option("echo")
        page.locator("#task-payload").fill(json.dumps({"message": message}))
        page.locator("form[action='/lab/tasks/create'] button").click()
        expect(page.get_by_test_id("job-state")).to_have_text("completed", timeout=20000)
        result = context.request.get("/api/jobs/" + page.url.rsplit("/", 1)[1]).json()["job"]
        assert result["result"]["output"] == message
        print(f"JS={js}: counter, challenge-response, durable job and result")
        if js:
            page.goto("/lab")
            page.locator("#json-post-message").fill(message)
            page.locator("#json-post-form button").click()
            expect(page.locator("#json-post-result")).to_contain_text("HTTP 200")
            body = json.loads(page.locator("#json-post-result").text_content().split("\n", 1)[1])
            assert body["received"]["message"] == message
            assert body["received"]["utf8_bytes"] == len(message.encode())
            print("JS=True: genuine fetch/JSON round-trip")
        page.goto("/lab/evidence")
        expect(page.locator("body")).to_contain_text("lab.")
        assert not errors, errors
        print(f"JS={js}: evidence visible; zero uncaught page errors")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="samwise-browser-") as directory, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(Settings(data_dir=Path(directory)/"data", port=port))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                               log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(.05)
            assert server.started, "scratch server did not start"
            with sync_playwright() as pw:
                with pw.chromium.launch(executable_path=args.executable, headless=True,
                                        args=["--disable-background-networking"]) as browser:
                    print("Automated browser only; not Samwise Dot. Chromium", browser.version)
                    for js in (False, True):
                        workflows(browser, f"http://127.0.0.1:{port}", js)
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive(), "scratch server failed to shut down"
            app.state.companion.db.close()


if __name__ == "__main__":
    main()
