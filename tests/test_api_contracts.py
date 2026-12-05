"""API contract tests: shapes, status codes, validation errors, evidence."""

from __future__ import annotations

import json

from samwise_companion.version import SCHEMA_VERSION, __version__

from tests.conftest import get_csrf, post_json


def test_health_contract(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "healthy"
    assert body["version"] == __version__
    assert body["schema_version"] == SCHEMA_VERSION
    assert body["binding"] == "http://127.0.0.1:8787"
    for state in ("queued", "running", "pending-approval", "completed", "failed", "cancelled"):
        assert state in body["jobs"]
    assert "adapters" in body and "ollama" in body["adapters"]
    assert body["time"].endswith("+00:00") or "T" in body["time"]


def test_version_contract(client):
    r = client.get("/api/version")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "ok": True,
        "app": "Samwise Companion",
        "vendor": "Kayock",
        "version": __version__,
        "schema_version": SCHEMA_VERSION,
    }


def test_capabilities_contract(client):
    r = client.get("/api/capabilities")
    assert r.status_code == 200
    directory = r.json()["directory"]
    assert directory["schema_version"] == SCHEMA_VERSION
    assert directory["app"]["local_only"] is True
    ids = {c["id"] for c in directory["capabilities"]}
    for expected in ("health.read", "version.read", "jobs.create", "lab.form_post",
                     "lab.json_post", "lab.challenge.solve", "lab.session.read",
                     "lab.audio.play", "ollama.generate.job"):
        assert expected in ids, f"capability {expected} missing"
    # read-only GETs must be flagged csrf=False; unsafe ones csrf=True
    by_id = {c["id"]: c for c in directory["capabilities"]}
    assert by_id["health.read"]["csrf"] is False
    assert by_id["jobs.create"]["csrf"] is True
    assert len(directory["never_allowed"]) >= 5


def test_unknown_job_returns_404_json(client):
    r = client.get("/api/jobs/job_does_not_exist")
    assert r.status_code == 404
    body = r.json()
    assert body["ok"] is False and body["error"] == "not_found"


def test_jobs_list_contract(client):
    r = client.get("/api/jobs")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert "jobs" in r.json()
    # filters accepted
    for state in ("queued", "completed", "cancelled"):
        assert client.get(f"/api/jobs?state={state}").status_code == 200
    assert client.get("/api/jobs?state=nonsense").status_code == 422


def test_messages_validation(client):
    token = get_csrf(client)
    # valid
    r = post_json(client, "/api/messages", {"content": "hello"}, token=token)
    assert r.status_code == 200
    assert r.json()["message"]["source"] == "json-post"
    # empty content
    r = post_json(client, "/api/messages", {"content": "   "}, token=token)
    assert r.status_code == 422
    # too long
    r = post_json(client, "/api/messages", {"content": "x" * 4001}, token=token)
    assert r.status_code == 422
    # bad channel
    r = post_json(client, "/api/messages", {"content": "hi", "channel": ""}, token=token)
    assert r.status_code == 422


def test_messages_list_and_persistence(client):
    token = get_csrf(client)
    post_json(client, "/api/messages", {"content": "persist-me"}, token=token)
    r = client.get("/api/messages")
    items = r.json()["items"]
    assert any(m["content"] == "persist-me" for m in items)


def test_invalid_json_body(client):
    token = get_csrf(client)
    r = client.post("/api/messages", content=b"{not json",
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_json"


def test_unsafe_method_on_read_endpoint(client):
    assert client.post("/api/health").status_code == 405


def test_evidence_recorded_for_health(client):
    before = client.get("/api/lab/evidence?kind=health.read").json()["items"]
    client.get("/api/health")
    after = client.get("/api/lab/evidence?kind=health.read").json()["items"]
    assert len(after) == len(before) + 1
    record = after[0]
    assert record["method"] == "GET"
    assert record["path"] == "/api/health"
    assert record["created_at"]


def test_evidence_recorded_for_jobs_create(client):
    token = get_csrf(client)
    post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "evidence"}},
              token=token)
    items = client.get("/api/lab/evidence?kind=jobs.create").json()["items"]
    assert items and items[0]["detail"]["kind"] == "echo"


def test_audit_records_post(client):
    token = get_csrf(client)
    post_json(client, "/api/messages", {"content": "audited"}, token=token)
    items = client.get("/api/audit?limit=50").json()["items"]
    post_entries = [a for a in items if a["action"] == "http.post"]
    assert post_entries, "mutating request was not audited"
    assert post_entries[0]["actor"].startswith("session:")


def test_adapters_list_contract(client):
    r = client.get("/api/adapters")
    assert r.status_code == 200
    adapters = r.json()["adapters"]
    assert adapters and adapters[0]["name"] == "ollama"
    caps = {c["id"] for c in adapters[0]["capabilities"]}
    assert {"ollama.health", "ollama.models", "ollama.generate"} <= caps


def test_job_create_and_read_contract(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "contract"}},
                  token=token)
    assert r.status_code == 201
    job = r.json()["job"]
    assert job["kind"] == "echo" and job["state"] in ("queued", "running", "completed")
    assert job["result"] is None or job["state"] == "completed"
    r2 = client.get(f"/api/jobs/{job['id']}")
    full = r2.json()["job"]
    assert "events" in full and len(full["events"]) >= 1
    assert "approval_token" not in json.dumps(full), "approval token must never be exposed"
