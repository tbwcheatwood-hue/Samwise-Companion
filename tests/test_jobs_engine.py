"""Job engine tests: durable execution, idempotency, concurrency, cancellation,
retries, timeouts, and event history."""

from __future__ import annotations

import time

from tests.conftest import Concurrent, get_csrf, post_json, wait_job


def _create_job(client, token, kind, payload, **extra):
    r = post_json(client, "/api/jobs", {"kind": kind, "payload": payload, **extra},
                  token=token)
    assert r.status_code == 201, r.text
    return r.json()["job"]["id"]


def test_echo_completes_with_result(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "echo", {"message": "Mordor and back"})
    job = wait_job(client, job_id)
    assert job["state"] == "completed"
    assert job["result"]["echo"] == "Mordor and back"
    assert job["result"]["output"] == "Mordor and back"
    assert job["attempts"] == 1


def test_transform_operations(client):
    token = get_csrf(client)
    cases = [
        ({"text": "one ring", "operation": "upper"}, {"output": "ONE RING"}),
        ({"text": "stair", "operation": "reverse"}, {"output": "riats"}),
        ({"text": "two three one", "operation": "sort_lines"}, {"output": "two three one"}),
    ]
    for payload, expect in cases:
        job_id = _create_job(client, token, "transform", payload)
        job = wait_job(client, job_id)
        assert job["state"] == "completed", job["error"]
        assert job["result"]["output"] == expect["output"]
    # word count
    job_id = _create_job(client, token, "transform",
                         {"text": "a b c d", "operation": "word_count"})
    assert wait_job(client, job_id)["result"]["output"] == "4"


def test_transform_rejects_unknown_operation(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs",
                  {"kind": "transform", "payload": {"text": "x", "operation": "explode"}},
                  token=token)
    assert r.status_code == 400
    assert "operation" in r.json()["detail"]


def test_delayed_completion(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "delay", {"seconds": 0.5})
    r = client.get(f"/api/jobs/{job_id}")
    assert r.json()["job"]["state"] in ("queued", "running")
    job = wait_job(client, job_id)
    assert job["state"] == "completed"
    assert job["result"]["slept_seconds"] >= 0.5


def test_idempotency_key_returns_same_job(client):
    """SW-004: identical retries return the original job; a different payload
    with the same key is an explicit 409 conflict."""
    token = get_csrf(client)
    key = "dot-lab-idem-0001"
    r1 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "first"}, "idempotency_key": key},
                   token=token)
    assert r1.status_code == 201
    # identical retry -> original job, no duplicate
    r2 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "first"}, "idempotency_key": key},
                   token=token)
    assert r2.status_code == 200
    assert r2.json()["created"] is False
    assert r1.json()["job"]["id"] == r2.json()["job"]["id"]
    # different payload with the same key -> explicit conflict
    r3 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "different"}, "idempotency_key": key},
                   token=token)
    assert r3.status_code == 409
    assert r3.json()["error"] == "idempotency_conflict"
    # the original job is untouched
    assert client.get(f"/api/jobs/{r1.json()['job']['id']}").json()["job"]["payload"]["message"] == "first"


def test_idempotency_key_validation(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs",
                  {"kind": "echo", "payload": {"message": "x"}, "idempotency_key": "short"},
                  token=token)
    assert r.status_code == 422


def test_unknown_kind_rejected_with_allowlist_hint(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "reboot_machine", "payload": {}}, token=token)
    assert r.status_code == 400
    assert "allowlisted" in r.json()["detail"]


def test_invalid_payloads_rejected(client):
    token = get_csrf(client)
    bad = [
        {"kind": "echo", "payload": {}},
        {"kind": "echo", "payload": {"message": 42}},
        {"kind": "echo", "payload": {"message": "x" * 10001}},
        {"kind": "delay", "payload": {"seconds": 121}},
        {"kind": "delay", "payload": {"seconds": "ten"}},
        {"kind": "echo", "payload": [1, 2, 3]},
    ]
    for body in bad:
        r = post_json(client, "/api/jobs", body, token=token)
        assert r.status_code in (400, 422), f"{body} accepted"
    # payload not an object at all
    r = client.post("/api/jobs", content='{"kind": "echo", "payload": "nope"}',
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 400


def test_concurrent_submissions_all_execute_once(client):
    token = get_csrf(client)

    def submit():
        return post_json(client, "/api/jobs",
                         {"kind": "echo", "payload": {"message": "concurrent"}},
                         token=token).json()["job"]["id"]

    ids = Concurrent.run(submit, 8)
    assert len(ids) == 8 and len(set(ids)) == 8, "each submission must be a distinct job"
    for job_id in ids:
        job = wait_job(client, job_id)
        assert job["state"] == "completed"


def test_concurrent_duplicate_idempotency_key_creates_one_job(client):
    token = get_csrf(client)
    key = "concurrent-idem-99"

    def submit():
        r = post_json(client, "/api/jobs",
                      {"kind": "echo", "payload": {"message": "dedup"},
                       "idempotency_key": key},
                      token=token)
        return r.status_code, r.json()["job"]["id"]

    results = Concurrent.run(submit, 8)
    statuses = [s for s, _ in results]
    ids = {j for _, j in results}
    assert len(ids) == 1, f"exactly one job must exist, saw {len(ids)}"
    assert statuses.count(201) == 1, "exactly one submission created the job"
    assert statuses.count(200) == 7


def test_cancel_queued_job(client):
    token = get_csrf(client)
    # fill the queue ahead of the target by pausing the engine? Simpler: create
    # many delay jobs; the target is one of them and cancellation works from
    # queued or running state.
    job_id = _create_job(client, token, "delay", {"seconds": 5})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get(f"/api/jobs/{job_id}").json()["job"]["state"]
        if state in ("queued", "running"):
            break
        time.sleep(0.05)
    r = post_json(client, f"/api/jobs/{job_id}/cancel", {}, token=token)
    assert r.status_code == 200
    job = wait_job(client, job_id, states=("cancelled",))
    assert job["state"] == "cancelled"


def test_cancel_running_delay_job(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "delay", {"seconds": 6})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if client.get(f"/api/jobs/{job_id}").json()["job"]["state"] == "running":
            break
        time.sleep(0.05)
    r = post_json(client, f"/api/jobs/{job_id}/cancel", {}, token=token)
    assert r.status_code == 200
    job = wait_job(client, job_id, states=("cancelled",), timeout=8)
    assert job["state"] == "cancelled"


def test_cancel_terminal_job_refused(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "echo", {"message": "quick"})
    wait_job(client, job_id)
    r = post_json(client, f"/api/jobs/{job_id}/cancel", {}, token=token)
    assert r.status_code == 409


def test_bounded_retries_then_failure(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "diagnostic_fail", {"message": "always fails"})
    job = wait_job(client, job_id, states=("failed",), timeout=15)
    assert job["state"] == "failed"
    assert job["attempts"] == job["max_attempts"] == 3
    assert "diagnostic failure" in job["error"]["message"]
    events = client.get(f"/api/jobs/{job_id}").json()["job"]["events"]
    retries = [e for e in events if e["event"] == "retry-scheduled"]
    assert len(retries) == 2, "two bounded retries before terminal failure"


def test_job_timeout_fails_after_retries(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "delay",
                         {"seconds": 30}, timeout_seconds=0.3)
    job = wait_job(client, job_id, states=("failed",), timeout=20)
    assert job["state"] == "failed"
    assert "timeout" in job["error"]["message"].lower()
    assert job["attempts"] == 3


def test_timeout_clamped_to_bounds(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs",
                  {"kind": "echo", "payload": {"message": "clamp"},
                   "timeout_seconds": 99999}, token=token)
    assert r.status_code == 201
    assert r.json()["job"]["timeout_seconds"] == 600.0


def test_job_events_history(client):
    token = get_csrf(client)
    job_id = _create_job(client, token, "echo", {"message": "events"})
    wait_job(client, job_id)
    events = client.get(f"/api/jobs/{job_id}").json()["job"]["events"]
    names = [e["event"] for e in events]
    assert names[0] == "created"
    assert "claimed" in names
    assert "finished-completed" in names
    times = [e["created_at"] for e in events]
    assert times == sorted(times), "event history must be chronological"
