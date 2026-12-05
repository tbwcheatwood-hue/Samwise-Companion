"""Ollama adapter tests: health, model discovery, approved inference, failures.

A MockTransport-backed httpx client stands in for the real Ollama server so
tests cover the adapter logic without needing a model runtime. The live
`docs/ACCEPTANCE.md` procedure covers the real server separately.
"""

from __future__ import annotations

import httpx
import pytest

from samwise_companion.security import hash_pin

from tests.conftest import get_csrf, make_app, post_json, wait_job


@pytest.fixture
def mock_http():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.32.15"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "llama3:8b"}, {"name": "qwen2:0.5b"}]})
        if request.url.path == "/api/generate":
            body = request.read()
            model = __import__("json").loads(body).get("model", "?")
            return httpx.Response(200, json={
                "model": model, "response": f"MOCK-OK from {model}", "done": True,
                "total_duration": 12345})
        return httpx.Response(404, json={"error": "not found"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_adapter_disabled_reports_disabled(app):
    status = __import__("asyncio").run(app.state.companion.ollama.check_health())
    assert status.health.value == "disabled"
    assert "disabled" in status.detail["reason"]


def test_adapter_health_check_connection_refused(tmp_path):
    def refused(request):
        raise httpx.ConnectError("fixture: connection refused", request=request)

    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(refused)) as client:
            app = make_app(tmp_path, ollama_enabled=True, http_client=client)
            try:
                status = await app.state.companion.ollama.check_health()
                assert status.health.value == "unreachable"
                assert "fixture: connection refused" in status.detail["error"]
            finally:
                app.state.companion.db.close()
    __import__("asyncio").run(verify())


def test_adapter_health_and_models_with_mock(tmp_path, mock_http):
    app = make_app(tmp_path, ollama_enabled=True, http_client=mock_http)
    status = __import__("asyncio").run(app.state.companion.ollama.check_health())
    assert status.health.value == "healthy"
    assert status.detail["version"] == "0.32.15"
    models = __import__("asyncio").run(app.state.companion.ollama.list_models())
    assert models == ["llama3:8b", "qwen2:0.5b"]
    __import__("asyncio").run(app.state.companion.ollama.shutdown())


def test_adapter_check_endpoint_contract(client):
    token = get_csrf(client)
    r = post_json(client, "/api/adapters/ollama/check", {}, token=token)
    assert r.status_code == 200
    assert r.json()["adapter"] == "ollama"
    assert r.json()["status"]["health"] in ("disabled", "unreachable", "healthy")
    r = post_json(client, "/api/adapters/unknown/check", {}, token=token)
    assert r.status_code == 404


def test_ollama_job_requires_approval_and_runs_after_pin(tmp_path, mock_http):
    app = make_app(tmp_path, ollama_enabled=True, http_client=mock_http)
    with __import__("starlette.testclient", fromlist=["TestClient"]).TestClient(
            app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as client:
        token = get_csrf(client)
        engine = app.state.companion.engine
        # human sets the approval PIN
        engine.db.set_meta("approval_pin_hash", hash_pin("7777"))

        r = post_json(client, "/api/jobs",
                      {"kind": "ollama.generate",
                       "payload": {"model": "llama3:8b", "prompt": "say hi"},
                       "idempotency_key": "ollama-job-01"},
                      token=token)
        assert r.status_code == 201, r.text
        job = r.json()["job"]
        assert job["state"] == "pending-approval"
        assert job["requires_approval"] is True

        # the parked job is visible on the permissions page as an approval row
        perms = client.get("/permissions")
        assert "Pending approvals" in perms.text
        assert "approval-row" in perms.text
        assert job["id"][:20] in perms.text

        # wrong PIN refused, correct PIN releases
        try:
            engine.approve(job["id"], "0000")
            raise AssertionError("wrong PIN must fail")
        except Exception as exc:
            assert "invalid approval pin" in str(exc).lower()
        engine.approve(job["id"], "7777")
        done = wait_job(client, job["id"])
        assert done["state"] == "completed"
        assert done["result"]["response"].startswith("MOCK-OK")


def test_ollama_job_deny_cancels(tmp_path, mock_http):
    app = make_app(tmp_path, ollama_enabled=True, http_client=mock_http)
    with __import__("starlette.testclient", fromlist=["TestClient"]).TestClient(
            app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as client:
        token = get_csrf(client)
        engine = app.state.companion.engine
        engine.db.set_meta("approval_pin_hash", hash_pin("7777"))
        r = post_json(client, "/api/jobs",
                      {"kind": "ollama.generate",
                       "payload": {"model": "qwen2:0.5b", "prompt": "x"}}, token=token)
        job = r.json()["job"]
        engine.deny(job["id"], "7777")
        assert wait_job(client, job["id"], states=("cancelled",))["state"] == "cancelled"


def test_ollama_job_unknown_model_fails_clearly(tmp_path, mock_http):
    app = make_app(tmp_path, ollama_enabled=True, http_client=mock_http)
    with __import__("starlette.testclient", fromlist=["TestClient"]).TestClient(
            app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as client:
        token = get_csrf(client)
        engine = app.state.companion.engine
        engine.db.set_meta("approval_pin_hash", hash_pin("7777"))
        r = post_json(client, "/api/jobs",
                      {"kind": "ollama.generate",
                       "payload": {"model": "not-installed:1b", "prompt": "x"}}, token=token)
        job = r.json()["job"]
        engine.approve(job["id"], "7777")
        done = wait_job(client, job["id"], states=("failed",))
        assert "not installed locally" in done["error"]["message"]
        assert "llama3:8b" in done["error"]["message"]  # available models listed


def test_ollama_prompt_too_long_rejected(tmp_path, mock_http):
    app = make_app(tmp_path, ollama_enabled=True, http_client=mock_http)
    engine = app.state.companion.engine
    from samwise_companion.jobs.engine import PayloadError

    with pytest.raises(PayloadError):
        engine.submit("ollama.generate",
                      {"model": "llama3:8b", "prompt": "p" * 9000})


def test_adapter_toggle_via_settings_form(client, app):
    """SW-001: enabling is a privilege grant -> requires the human approval
    PIN; disabling stays CSRF-only."""
    token = get_csrf(client)
    assert app.state.companion.ollama_enabled_fn() is False
    # enabling without any human factor is refused
    r = client.post("/settings/ollama",
                    data={"csrf_token": token, "enabled": "1"}, follow_redirects=False)
    assert r.status_code == 403
    assert app.state.companion.ollama_enabled_fn() is False
    # a wrong PIN is refused
    app.state.companion.engine.db.set_meta("approval_pin_hash", hash_pin("7777"))
    r_bad = client.post("/settings/ollama",
                        data={"csrf_token": token, "enabled": "1", "pin": "0000"},
                        follow_redirects=False)
    assert r_bad.status_code == 403
    # the correct human PIN enables it
    r = client.post("/settings/ollama",
                    data={"csrf_token": token, "enabled": "1", "pin": "7777"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert app.state.companion.ollama_enabled_fn() is True
    # disabling (privilege reduction) needs no secret
    r = client.post("/settings/ollama",
                    data={"csrf_token": token, "enabled": "0"}, follow_redirects=False)
    assert r.status_code == 303
    assert app.state.companion.ollama_enabled_fn() is False
    entries = client.get("/api/audit?limit=20").json()["items"]
    assert any(a["action"] == "settings.ollama_toggle" for a in entries)
