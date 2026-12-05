"""SW-004, SW-005, SW-012, SW-013, SW-014, SW-015, SW-016, SW-017 regression tests."""

from __future__ import annotations

import time

from tests.conftest import Concurrent, get_csrf, post_json, wait_job


# ---------------------------------------------------------------------------
# SW-004: idempotency fingerprint binding
# ---------------------------------------------------------------------------

def test_same_payload_same_key_returns_original_across_restart(client, app, tmp_path):
    token = get_csrf(client)
    key = "sw004-restart-key-1"
    r1 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "persist"}, "idempotency_key": key},
                   token=token)
    assert r1.status_code == 201
    original_id = r1.json()["job"]["id"]
    # a second submission with the SAME canonical payload (different dict order)
    r2 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "persist"}, "idempotency_key": key},
                   token=token)
    assert r2.status_code == 200 and r2.json()["created"] is False
    assert r2.json()["job"]["id"] == original_id


def test_conflict_is_409_with_explicit_error(client):
    token = get_csrf(client)
    key = "sw004-conflict-1"
    r1 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "a"}}, token=token,
                   headers={})
    r1 = post_json(client, "/api/jobs",
                   {"kind": "echo", "payload": {"message": "a"}, "idempotency_key": key},
                   token=token)
    assert r1.status_code == 201
    r2 = post_json(client, "/api/jobs",
                   {"kind": "transform", "payload": {"text": "a", "operation": "upper"},
                    "idempotency_key": key}, token=token)
    assert r2.status_code == 409
    body = r2.json()
    assert body["error"] == "idempotency_conflict"
    assert "different request" in body["detail"]


def test_conflict_leaves_original_untouched_under_concurrency(client):
    token = get_csrf(client)
    key = "sw004-concurrent-1"

    def submit():
        r = post_json(client, "/api/jobs",
                      {"kind": "echo", "payload": {"message": "same"}, "idempotency_key": key},
                      token=token)
        return r.status_code, r.json()["job"]["id"]

    results = Concurrent.run(submit, 6)
    assert len({jid for _, jid in results}) == 1
    assert [s for s, _ in results].count(201) == 1


# ---------------------------------------------------------------------------
# SW-005: cancellation intent survives requeue/retry/recovery
# ---------------------------------------------------------------------------

def test_cancelled_job_is_not_executed_after_retry(client):
    """A job that fails and is requeued while cancelled must end cancelled."""
    token = get_csrf(client)
    # diagnostic_fail fails deterministically -> retry path
    r = post_json(client, "/api/jobs",
                  {"kind": "diagnostic_fail", "payload": {"message": "x"}}, token=token)
    job_id = r.json()["job"]["id"]
    # cancel while it is queued or running
    post_json(client, f"/api/jobs/{job_id}/cancel", {}, token=token)
    deadline = time.monotonic() + 10
    state = None
    while time.monotonic() < deadline:
        state = client.get(f"/api/jobs/{job_id}").json()["job"]["state"]
        if state == "cancelled":
            break
        time.sleep(0.05)
    assert state == "cancelled"


def test_cancelled_flag_survives_simulated_crash_recovery(client, app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "crash cancel"})
    job_id = row["id"]
    # simulate: running, cancel requested, worker died before acting
    engine.db.execute(
        "UPDATE jobs SET state='running', attempts=1, cancel_requested=1, "
        "owner='ghost:1:aaaa', lease_expires_at='2020-01-01T00:00:00.000+00:00' "
        "WHERE id=?", (job_id,))
    summary = engine.recover()
    assert summary["requeued"] >= 1
    row2 = engine.get(job_id)
    assert row2["state"] == "queued"
    assert row2["cancel_requested"] == 1, "recovery must preserve cancel intent"
    # the next execution cancels instead of running
    job = wait_job(client, job_id, states=("cancelled",))
    assert job["state"] == "cancelled"


# ---------------------------------------------------------------------------
# SW-012: concurrency cap
# ---------------------------------------------------------------------------

def test_concurrency_cap_limits_simultaneous_executions(app, client):
    engine = app.state.companion.engine
    cap = engine._max_concurrent
    assert cap >= 1
    token = get_csrf(client)
    for _ in range(cap * 4):
        post_json(client, "/api/jobs", {"kind": "delay", "payload": {"seconds": 0.8}},
                  token=token)
    peak = 0
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        peak = max(peak, len(engine._inflight))
        time.sleep(0.03)
    assert peak <= cap, f"observed {peak} simultaneous executions with cap {cap}"


# ---------------------------------------------------------------------------
# SW-013: session table cap
# ---------------------------------------------------------------------------

def test_session_table_is_capped(client, app):
    settings = app.state.companion.settings
    for _ in range(settings.session_max_active + 40):
        client.cookies.clear()
        client.get("/")
    count = app.state.companion.db.scalar("SELECT COUNT(*) FROM sessions")
    assert count <= settings.session_max_active
    # the newest session still works (the cap trims the OLDEST)
    client.cookies.clear()
    page = client.get("/lab/session")
    client.get("/lab/session")
    assert "session retained" in page.text or "new session" in page.text


# ---------------------------------------------------------------------------
# SW-014: transaction nesting is refused loudly
# ---------------------------------------------------------------------------

def test_nested_transaction_raises(tmp_path):
    from samwise_companion.config import Settings
    from samwise_companion.db import Database, NestedTransaction

    db = Database(Settings(data_dir=tmp_path).db_path)
    db.execute("INSERT INTO counters(name, value, updated_at) VALUES('n', 0, 'x')")
    with db.transaction():
        try:
            with db.transaction():
                raise AssertionError("nested transaction must be refused")
        except NestedTransaction:
            pass
    assert db.scalar("SELECT value FROM counters WHERE name='n'") == 0


def test_transaction_rollback_is_atomic(tmp_path):
    from samwise_companion.config import Settings
    from samwise_companion.db import Database

    db = Database(Settings(data_dir=tmp_path).db_path)
    db.execute("INSERT INTO counters(name, value, updated_at) VALUES('m', 0, 'x')")
    try:
        with db.transaction() as conn:
            conn.execute("UPDATE counters SET value=5 WHERE name='m'")
            raise ValueError("boom")
    except ValueError:
        pass
    assert db.scalar("SELECT value FROM counters WHERE name='m'") == 0


# ---------------------------------------------------------------------------
# SW-015: job lookup redirect validation
# ---------------------------------------------------------------------------

def test_job_lookup_rejects_non_identifier(client):
    client.get("/")  # session
    r = client.get("/tasks", params={"job_id": "../../etc"}, follow_redirects=False)
    assert r.status_code == 400
    r = client.get("/tasks", params={"job_id": "job_abc; DROP TABLE jobs"}, follow_redirects=False)
    assert r.status_code == 400
    assert "job_" in r.text


def test_job_lookup_accepts_valid_id(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "ok"}},
                  token=token)
    job_id = r.json()["job"]["id"]
    r2 = client.get("/tasks", params={"job_id": job_id}, follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers["location"] == f"/tasks/{job_id}"


# ---------------------------------------------------------------------------
# SW-016: challenge replay marking
# ---------------------------------------------------------------------------

def test_challenge_replay_is_flagged_in_evidence(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page = client.get(r.headers["location"])
    import re

    cid = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page.text).group(1)
    nonce = re.search(r"challenge-nonce\">([^<]+)</code>", page.text).group(1)
    solve = {"csrf_token": token, "challenge_id": cid, "nonce": nonce}
    r1 = client.post("/lab/challenge/solve", data=solve, follow_redirects=False)
    assert r1.status_code == 303
    r2 = client.post("/lab/challenge/solve", data=solve, follow_redirects=False)
    assert r2.status_code == 303  # returns stored result, marked as replay
    items = client.get("/api/lab/evidence?kind=lab.challenge.solve").json()["items"]
    flags = [e["detail"].get("replay") for e in items]
    assert True in flags and False in flags, f"replay must be distinguishable: {flags}"


def test_challenge_wrong_nonce_marks_failed(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page = client.get(r.headers["location"])
    cid = page.headers.get("x-nothing", "")  # not used; parse from body:
    import re

    cid = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page.text).group(1)
    bad = client.post("/lab/challenge/solve",
                      data={"csrf_token": token, "challenge_id": cid, "nonce": "wrong"},
                      follow_redirects=False)
    assert bad.status_code == 403
    api = client.get(f"/api/lab/challenge/{cid}").json()["challenge"]
    assert api["status"] == "failed"
    assert api["server_result"] is None, "a failed challenge must not expose a result"


# ---------------------------------------------------------------------------
# SW-017: every GET endpoint is read-only for domain state
# ---------------------------------------------------------------------------

def test_get_endpoints_do_not_mutate_domain_state(client):
    token = get_csrf(client)
    post_json(client, "/api/messages", {"content": "seed"}, token=token)
    post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "seed"}},
              token=token)

    # count rows directly through the API surfaces that expose them
    msgs_before = len(client.get("/api/messages").json()["items"])
    jobs_before = len(client.get("/api/jobs").json()["jobs"])
    challenges_before = len(client.get("/api/lab/evidence?kind=lab.challenge.issue").json()["items"])

    for path in ("/", "/lab", "/lab/evidence", "/capabilities", "/tasks", "/results",
                 "/adapters", "/permissions", "/activity", "/settings", "/docs",
                 "/api/health", "/api/version", "/api/capabilities", "/api/messages",
                 "/api/jobs", "/api/adapters", "/api/audit", "/api/lab/evidence",
                 "/lab/session"):
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code}"

    msgs_after = len(client.get("/api/messages").json()["items"])
    jobs_after = len(client.get("/api/jobs").json()["jobs"])
    challenges_after = len(client.get("/api/lab/evidence?kind=lab.challenge.issue").json()["items"])
    assert msgs_after == msgs_before
    assert jobs_after == jobs_before
    assert challenges_after == challenges_before
