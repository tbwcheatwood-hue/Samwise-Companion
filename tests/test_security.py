"""Security tests: Host/Origin validation, CSRF, body limits, cookie hardening,
audit trail, and the human approval gate."""

from __future__ import annotations

from tests.conftest import get_csrf, post_json


def test_untrusted_host_rejected(client):
    r = client.get("/api/health", headers={"host": "evil.example:8787"})
    assert r.status_code == 403
    # DNS-rebinding style host without port
    r = client.get("/api/health", headers={"host": "attacker.local"})
    assert r.status_code == 403


def test_localhost_variants_accepted(client):
    r = client.get("/api/health", headers={"host": "localhost:8787"})
    assert r.status_code == 200
    r = client.get("/api/health", headers={"host": "127.0.0.1:8787"})
    assert r.status_code == 200


def test_wrong_port_host_rejected(client):
    r = client.get("/api/health", headers={"host": "127.0.0.1:9999"})
    assert r.status_code == 403


def test_untrusted_origin_rejected_on_post(client):
    token = get_csrf(client)
    r = post_json(client, "/api/messages", {"content": "evil"},
                  token=token, headers={"Origin": "http://evil.example:8787"})
    assert r.status_code == 403
    # nothing was written
    items = client.get("/api/messages").json()["items"]
    assert all(m["content"] != "evil" for m in items)


def test_trusted_origin_accepted(client):
    token = get_csrf(client)
    r = post_json(client, "/api/messages", {"content": "same origin"},
                  token=token, headers={"Origin": "http://127.0.0.1:8787"})
    assert r.status_code == 200


def test_cross_site_fetch_metadata_rejected(client):
    token = get_csrf(client)
    r = post_json(client, "/api/messages", {"content": "cross site"},
                  token=token, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_csrf_missing_token_rejected(client):
    r = post_json(client, "/api/messages", {"content": "no token"})
    assert r.status_code == 403
    assert "csrf" in r.json()["detail"].lower() or "session" in r.json()["detail"].lower()


def test_csrf_wrong_token_rejected(client):
    get_csrf(client)  # establish session
    r = post_json(client, "/api/messages", {"content": "forged"},
                  token="forged-token-value")
    assert r.status_code == 403


def test_csrf_token_is_session_bound(client):
    # token from session A must not work with a fresh session B
    token_a = get_csrf(client)
    r = client.post("/api/messages", content='{"content":"b"}',
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token_a})
    assert r.status_code == 200  # same client = same session so far
    # drop cookies -> new session -> old token invalid
    client.cookies.clear()
    r = client.post("/api/messages", content='{"content":"b"}',
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token_a})
    assert r.status_code == 403


def test_oversized_body_rejected(client):
    token = get_csrf(client)
    big = "A" * (262144 + 1)
    r = post_json(client, "/api/messages", {"content": big}, token=token)
    assert r.status_code == 413


def test_session_cookie_flags(client):
    client.cookies.clear()
    r = client.get("/")
    set_cookie = r.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "samesite=strict" in set_cookie.lower()
    assert set_cookie.startswith("samwise_session=sws_")


def test_api_gets_do_not_reset_session_state(client):
    # GET endpoints never mutate state (read-only GET requirement)
    before = client.get("/api/lab/evidence").json()["items"]
    for _ in range(3):
        client.get("/api/jobs")
        client.get("/api/health")
    after = client.get("/api/lab/evidence").json()["items"]
    assert len(after) >= len(before)  # only /api/health adds evidence; /api/jobs adds none


def test_rejected_post_is_audited(client):
    client.post("/api/messages", content='{"content":"x"}',
                headers={"Content-Type": "application/json"})  # no CSRF -> 403
    entries = client.get("/api/audit?limit=50").json()["items"]
    assert any(a["action"] == "csrf.rejected" or a["action"] == "http.rejected"
               for a in entries), "rejected POSTs must leave audit records"


def test_settings_pin_flow_and_approval_gate(client, app):
    token = get_csrf(client)
    db = app.state.companion.db

    # approvals disabled before a PIN exists
    r = client.post("/api/jobs",
                    content='{"kind":"echo","payload":{"message":"x"}}',
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 201
    engine = app.state.companion.engine
    row, created = engine.submit("echo", {"message": "gated"}, force_approval=True)
    assert row["state"] == "pending-approval"
    try:
        engine.approve(row["id"], "")
    except Exception as exc:
        assert "disabled" in str(exc).lower()
    else:
        raise AssertionError("approval must be disabled without a PIN")

    # SW-001: creating the first PIN without the setup token is refused
    r_no_token = client.post("/settings/pin",
                             data={"csrf_token": token, "new_pin": "4321",
                                   "confirm": "4321"},
                             follow_redirects=False)
    assert r_no_token.status_code == 403
    assert "setup token" in r_no_token.text.lower()

    # the human reads the out-of-band setup token (terminal / data-dir file)
    settings_obj = app.state.companion.settings
    token_file = settings_obj.resolved_data_dir / "setup-token.txt"
    assert token_file.is_file(), "setup token must be written for the operator"
    setup_token = token_file.read_text(encoding="utf-8").strip()

    # and sets the PIN with the token
    r = client.post("/settings/pin",
                    data={"csrf_token": token, "setup_token": setup_token,
                          "new_pin": "4321", "confirm": "4321"},
                    follow_redirects=False)
    assert r.status_code == 303
    # the setup token is consumed and must not be reusable
    assert not token_file.exists()
    r_reuse = client.post("/settings/pin",
                          data={"csrf_token": token, "setup_token": setup_token,
                                "new_pin": "5555", "confirm": "5555"},
                          follow_redirects=False)
    assert r_reuse.status_code == 403, "a consumed setup token must be rejected"
    stored = db.get_meta("approval_pin_hash")
    assert stored.startswith("pbkdf2_sha256$"), "PIN must be stored hashed"
    # A random salt/digest can legitimately contain those four hex digits.
    # Check the credential contract rather than a probabilistic substring.
    from samwise_companion.security import verify_pin
    assert verify_pin("4321", stored)
    assert not verify_pin("4320", stored)

    # correct PIN releases the job
    released = engine.approve(row["id"], "4321")
    assert released["state"] == "queued"
    from tests.conftest import wait_job
    job = wait_job(client, row["id"])
    assert job["state"] == "completed"

    # wrong PIN rejected
    row2, _ = engine.submit("echo", {"message": "gated2"}, force_approval=True)
    try:
        engine.approve(row2["id"], "9999")
    except Exception as exc:
        assert "invalid approval pin" in str(exc).lower()
    else:
        raise AssertionError("wrong PIN must be rejected")
    # deny with correct PIN cancels
    denied = engine.deny(row2["id"], "4321")
    assert denied["state"] == "cancelled"


def test_approval_page_hidden_until_pin_set(client):
    page = client.get("/permissions")
    assert "approvals disabled" in page.text
    # an automated agent browsing the dashboard finds no working approve form
    assert "cannot approve its own requests" in page.text
    assert 'name="action" value="approve"' not in page.text


def test_sensitive_job_without_adapter_disallowed(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs",
                  {"kind": "ollama.generate", "payload": {"model": "llama3",
                                                          "prompt": "hi"}},
                  token=token)
    assert r.status_code == 403  # adapter disabled -> explicit refusal
    assert "disabled" in r.json()["detail"].lower()


def test_csrf_failure_on_form_returns_html(client):
    get_csrf(client)
    r = client.post("/lab/form-post", data={"message": "x"}, follow_redirects=False)
    assert r.status_code == 403
    assert "<html" in r.text.lower(), "HTML form failures must render an HTML error page"
    assert "CSRF" in r.text


def test_validation_error_page_for_forms(client):
    token = get_csrf(client)
    r = client.post("/lab/tasks/create",
                    data={"csrf_token": token, "kind": "echo", "payload": "{bad json"})
    assert r.status_code == 422
    assert "valid JSON" in r.text


def test_404_page(client):
    r = client.get("/definitely-not-a-page")
    assert r.status_code == 404
