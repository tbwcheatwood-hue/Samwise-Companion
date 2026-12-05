"""SW-001 regression: independent human authorization.

The browsing agent must never be able to (a) create the approval PIN,
(b) enable a privilege-granting adapter, or (c) approve/reuse an approval.
Bootstrap requires an out-of-band setup token; approvals are bound to the
exact payload, carry an expiry, and are single-use.
"""

from __future__ import annotations

import json

import pytest

from samwise_companion.jobs.engine import ApprovalError
from samwise_companion.security import hash_pin

from tests.conftest import get_csrf, wait_job


def _token_file(app):
    return app.state.companion.settings.resolved_data_dir / "setup-token.txt"


def test_first_pin_requires_setup_token(client, app):
    token = get_csrf(client)
    r = client.post("/settings/pin",
                    data={"csrf_token": token, "new_pin": "1234", "confirm": "1234"},
                    follow_redirects=False)
    assert r.status_code == 403
    assert "setup token" in r.text.lower()
    assert app.state.companion.engine.approvals_enabled() is False


def test_setup_token_lifecycle(client, app):
    token = get_csrf(client)
    token_file = _token_file(app)
    # Only the operator's private bootstrap file contains the token.
    assert token_file.is_file()
    import os
    import stat as stat_mod

    if os.name == "nt":
        from samwise_companion._windows_private import check_private
        check_private(token_file)
    else:
        assert stat_mod.S_IMODE(os.stat(token_file).st_mode) & 0o077 == 0, "token file must be private"
    setup_token = token_file.read_text(encoding="utf-8").strip()

    # wrong token refused
    r_bad = client.post("/settings/pin",
                        data={"csrf_token": token, "setup_token": "swsetup_wrong",
                              "new_pin": "1234", "confirm": "1234"},
                        follow_redirects=False)
    assert r_bad.status_code == 403

    # correct token sets the PIN and consumes the token (single bootstrap)
    r = client.post("/settings/pin",
                    data={"csrf_token": token, "setup_token": setup_token,
                          "new_pin": "1234", "confirm": "1234"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert not token_file.exists()
    assert app.state.companion.engine.approvals_enabled() is True
    # a replayed token cannot create/replace credentials
    r2 = client.post("/settings/pin",
                     data={"csrf_token": token, "setup_token": setup_token,
                           "new_pin": "9999", "confirm": "9999"},
                     follow_redirects=False)
    assert r2.status_code == 403
    # PIN still the original one
    assert app.state.companion.engine.approvals_enabled() is True


def test_setup_token_never_served_over_http(client, app):
    # no page or endpoint reveals the token value
    token_file = _token_file(app)
    setup_token = token_file.read_text(encoding="utf-8").strip()
    for path in ("/", "/settings", "/permissions", "/docs", "/docs/skill",
                 "/api/capabilities", "/api/health", "/api/audit"):
        body = client.get(path).text
        assert setup_token not in body, f"{path} leaked the setup token"


def test_adapter_enable_requires_pin(client, app):
    token = get_csrf(client)
    assert app.state.companion.ollama_enabled_fn() is False
    # no PIN, no setup token in form -> refused
    r = client.post("/settings/ollama", data={"csrf_token": token, "enabled": "1"},
                    follow_redirects=False)
    assert r.status_code == 403
    # PIN set by a human -> agent still cannot enable without knowing it
    app.state.companion.engine.db.set_meta("approval_pin_hash", hash_pin("2468"))
    r = client.post("/settings/ollama", data={"csrf_token": token, "enabled": "1"},
                    follow_redirects=False)
    assert r.status_code == 403
    r_bad = client.post("/settings/ollama",
                        data={"csrf_token": token, "enabled": "1", "pin": "0000"},
                        follow_redirects=False)
    assert r_bad.status_code == 403
    assert app.state.companion.ollama_enabled_fn() is False


def test_approval_request_binding_expiry_single_use(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))

    row, created = engine.submit("echo", {"message": "sensitive work"}, force_approval=True)
    job_id = row["id"]
    request = engine.approval_request(job_id)
    assert request is not None and request["status"] == "waiting"
    assert request["expires_at"] > request["created_at"]
    assert len(request["payload_hash"]) == 64

    # SW-022: the CURRENT payload is re-fingerprinted at approval time —
    # tampering the payload column is detected even though the stored
    # fingerprint column still matches the request.
    engine.db.execute("UPDATE jobs SET payload=? WHERE id=?",
                      (json.dumps({"message": "TAMPERED CONTENT"}), job_id))
    with pytest.raises(ApprovalError, match="no longer matches"):
        engine.approve(job_id, "1357")
    # restore the exact approved payload and approve
    engine.db.execute("UPDATE jobs SET payload=? WHERE id=?",
                      (json.dumps({"message": "sensitive work", "repeat": 1}), job_id))
    released = engine.approve(job_id, "1357")
    # the worker may already have completed it between release and read
    assert released["state"] in ("queued", "running", "completed")
    # single use: a second decision on the same request is refused
    with pytest.raises(ApprovalError, match="single-use"):
        engine.approve(job_id, "1357")
    job = wait_job(client, job_id)
    assert job["state"] == "completed"


def test_expired_approval_request_parks_job(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    row, _ = engine.submit("echo", {"message": "late decision"}, force_approval=True)
    job_id = row["id"]
    # request expires without a human decision
    engine.db.execute("UPDATE approval_requests SET expires_at='2020-01-01T00:00:00.000+00:00' "
                      "WHERE job_id=?", (job_id,))
    engine._expire_stale_approvals()
    assert engine.approval_request(job_id)["status"] == "expired"
    assert engine.get(job_id)["state"] == "cancelled"
    with pytest.raises(ApprovalError, match="expired"):
        engine.approve(job_id, "1357")


def test_denial_is_final_and_audited(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    row, _ = engine.submit("echo", {"message": "deny me"}, force_approval=True)
    job_id = row["id"]
    denied = engine.deny(job_id, "1357")
    assert denied["state"] == "cancelled"
    assert engine.approval_request(job_id)["status"] == "denied"
    with pytest.raises(ApprovalError):
        engine.approve(job_id, "1357")
    assert engine.get(job_id)["state"] == "cancelled"
    assert engine.approval_request(job_id)["status"] == "denied"
    entries = client.get("/api/audit?limit=30").json()["items"]
    assert any(a["action"] == "approval.denied" for a in entries)


def test_wrong_pin_is_rejected_and_audited(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    row, _ = engine.submit("echo", {"message": "guard"}, force_approval=True)
    with pytest.raises(ApprovalError, match="(?i)invalid approval pin"):
        engine.approve(row["id"], "9999")
    entries = client.get("/api/audit?limit=30").json()["items"]
    assert any(a["action"] == "approval.rejected" for a in entries)


def test_api_job_includes_approval_facts(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    get_csrf(client)
    row, _ = engine.submit("echo", {"message": "facts"}, force_approval=True)
    body = client.get(f"/api/jobs/{row['id']}").json()["job"]
    assert body["approval"] is not None
    assert body["approval"]["status"] == "waiting"
    assert body["approval"]["expires_at"]
    # the decision secret surface stays empty: no approval tokens anywhere
    assert "approval_token" not in json.dumps(body)
