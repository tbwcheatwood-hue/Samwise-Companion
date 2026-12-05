"""SW-017..SW-061 regression tests (v0.1.2 corrective release).

Every test maps to a confirmed finding from the second independent audit.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time

import pytest

from tests.conftest import get_csrf, post_json, wait_job


# ---------------------------------------------------------------------------
# §1 — worker ownership and execution reliability
# ---------------------------------------------------------------------------

def test_sw017_stale_finish_cannot_overwrite_reowned_job(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    engine._claim_next()
    # another worker reclaimed the expired-lease job and is executing it
    engine.db.execute(
        "UPDATE jobs SET attempts=2, owner='other-host:9:abcd', "
        "lease_expires_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    engine._finish(job_id, "completed", result=json.dumps({"echo": "STALE"}))
    after = engine.get(job_id)
    assert after["state"] == "running", "stale finish must not touch a foreign-owned row"
    assert after["result"] is None


def test_sw017_stale_finish_cannot_overwrite_completed_result(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    engine._claim_next()
    engine.db.execute(
        "UPDATE jobs SET state='completed', result='{\"echo\":\"real\"}', "
        "finished_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    engine._finish(job_id, "completed", result=json.dumps({"echo": "STALE"}))
    after = engine.get(job_id)
    assert after["result"] == '{"echo":"real"}', "completed results are immutable for stale workers"


def test_sw018_stale_failure_handling_cannot_requeue_foreign_job(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("delay", {"seconds": 5})
    job_id = row["id"]
    engine._claim_next()
    engine.db.execute(
        "UPDATE jobs SET attempts=2, owner='other-host:9:abcd', "
        "lease_expires_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    engine._handle_failure(job_id, "TimeoutError", "stale", timeout=True)
    after = engine.get(job_id)
    assert after["state"] == "running" and after["owner"] == "other-host:9:abcd"


def test_sw018_own_failure_still_retries(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("diagnostic_fail", {"message": "x"})
    job_id = row["id"]
    engine._claim_next()
    attempts = engine.get(job_id)["attempts"]
    engine._handle_failure(job_id, "RuntimeError", "boom", timeout=False,
                           expected_owner=engine.owner_id, expected_attempts=attempts)
    after = engine.get(job_id)
    assert after["state"] == "queued", "own attempt failure must still schedule the retry"
    assert after["owner"] is None


def test_sw020_cancel_is_atomic_and_honest(app):
    """SW-020: decisions come from guarded UPDATEs only — a running job owned by
    another worker receives the cooperative flag (recorded, honored at the next
    checkpoint), never a state clobber; terminal jobs answer honestly."""
    engine = app.state.companion.engine
    row, _ = engine.submit("delay", {"seconds": 3})
    job_id = row["id"]
    engine.db.execute(
        "UPDATE jobs SET state='running', attempts=1, owner='other-host:9:abcd', "
        "lease_expires_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    ok, message = engine.request_cancel(job_id)
    final = engine.get(job_id)
    assert ok is True and message == "cancelling"
    assert final["state"] == "running", "cancellation must not clobber an active execution"
    assert final["cancel_requested"] == 1, "the cooperative intent must be recorded"
    # terminal job: honest refusal
    engine.db.execute("UPDATE jobs SET state='completed', result='{}', "
                      "finished_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    ok2, msg2 = engine.request_cancel(job_id)
    assert ok2 is False and msg2 == "already completed"
    # queued job: atomic cancel
    row2, _ = engine.submit("echo", {"message": "y"})
    ok3, msg3 = engine.request_cancel(row2["id"])
    assert ok3 is True and msg3 == "cancelled"


def test_sw020_cancel_queued_job_atomically(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    ok, message = engine.request_cancel(row["id"])
    assert ok is True and message == "cancelled"
    assert engine.get(row["id"])["state"] == "cancelled"


def test_sw020_cancel_completed_job_reports_reality(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    engine.db.execute("UPDATE jobs SET state='completed', result='{}', "
                      "finished_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    ok, message = engine.request_cancel(job_id)
    assert ok is False and message == "already completed"


def test_sw021_checkpoint_detects_lost_lease(app):
    from samwise_companion.jobs.engine import JobCancelled, JobContext

    engine = app.state.companion.engine
    row, _ = engine.submit("delay", {"seconds": 5})
    job_id = row["id"]
    claimed = engine._claim_next()
    ctx = JobContext(engine=engine, job_id=job_id, kind="delay", payload={"seconds": 5},
                     attempts=1, deadline_at=claimed["deadline_at"], db=engine.db)
    engine.db.execute(
        "UPDATE jobs SET owner='other-host:9:abcd', lease_expires_at='2099-01-01T00:00:00.000+00:00' "
        "WHERE id=?", (job_id,))
    with pytest.raises(JobCancelled, match="lease lost"):
        asyncio.run(ctx.checkpoint())


def test_sw021_checkpoint_allows_own_live_lease(app):
    from samwise_companion.jobs.engine import JobContext

    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    claimed = engine._claim_next()
    ctx = JobContext(engine=engine, job_id=job_id, kind="echo", payload={"message": "x"},
                     attempts=1, deadline_at=claimed["deadline_at"], db=engine.db)
    asyncio.run(ctx.checkpoint())  # must not raise


def test_sw028_recovery_stats_match_reality(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    engine.db.execute(
        "UPDATE jobs SET state='running', attempts=1, owner='ghost', "
        "lease_expires_at='2020-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    real_execute = engine.db.execute

    def racing_execute(sql, params=()):
        if sql.startswith("UPDATE jobs SET state = 'queued'") and "requeued-after-restart" not in sql:
            # another worker completes the job between SELECT and UPDATE
            real_execute("UPDATE jobs SET state='completed', result='{}', "
                         "finished_at='2099-01-01T00:00:00.000+00:00' WHERE id=?", (params[1],))
        return real_execute(sql, params)

    engine.db.execute = racing_execute
    try:
        summary = engine.recover()
    finally:
        engine.db.execute = real_execute
    final_state = engine.get(job_id)["state"]
    assert final_state == "completed", "raced row must be left alone"
    assert summary["requeued"] == 0, f"stats must reflect rowcount, got {summary}"


def test_sw028_recovery_stats_count_actual_requeues(app):
    engine = app.state.companion.engine
    row, _ = engine.submit("echo", {"message": "x"})
    job_id = row["id"]
    engine.db.execute(
        "UPDATE jobs SET state='running', attempts=1, owner='ghost', "
        "lease_expires_at='2020-01-01T00:00:00.000+00:00' WHERE id=?", (job_id,))
    summary = engine.recover()
    assert summary["requeued"] == 1
    assert engine.get(job_id)["state"] == "queued"


# ---------------------------------------------------------------------------
# §2 — database and approval integrity
# ---------------------------------------------------------------------------

def test_sw019_approval_release_is_transactional(app):
    """Crash injection between the two writes must leave BOTH unchanged."""
    engine = app.state.companion.engine
    from samwise_companion.security import hash_pin
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    row, _ = engine.submit("echo", {"message": "x"}, force_approval=True)
    job_id = row["id"]
    class _CrashingConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            if "approval_requests SET status = 'approved'" in sql:
                raise sqlite3.OperationalError("simulated crash between writes")
            return self._conn.execute(sql, params)

    import contextlib as _cl

    real_transaction = engine.db.transaction

    @_cl.contextmanager
    def crashing_transaction():
        with real_transaction() as conn:
            yield _CrashingConn(conn)

    engine.db.transaction = crashing_transaction
    try:
        engine.approve(job_id, "1357")
        raise AssertionError("approve should have failed at the injected crash")
    except sqlite3.OperationalError:
        pass
    finally:
        engine.db.transaction = real_transaction
    assert engine.get(job_id)["state"] == "pending-approval", \
        "the job release must have rolled back with the request update"
    assert engine.approval_request(job_id)["status"] == "waiting"


def test_sw022_approval_recalculates_payload_fingerprint(app):
    engine = app.state.companion.engine
    from samwise_companion.security import hash_pin
    engine.db.set_meta("approval_pin_hash", hash_pin("1357"))
    row, _ = engine.submit("echo", {"message": "approved content"}, force_approval=True)
    job_id = row["id"]
    # tamper ONLY the payload column; the stored fingerprint still matches
    engine.db.execute("UPDATE jobs SET payload=? WHERE id=?",
                      (json.dumps({"message": "TAMPERED"}), job_id))
    with pytest.raises(Exception, match="no longer matches"):
        engine.approve(job_id, "1357")


def test_sw027_no_orphaned_pending_jobs_on_request_failure(app):
    engine = app.state.companion.engine
    class _CrashingConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            if "INSERT INTO approval_requests" in sql:
                raise sqlite3.OperationalError("simulated request failure")
            return self._conn.execute(sql, params)

    import contextlib as _cl

    real_transaction = engine.db.transaction

    @_cl.contextmanager
    def crashing_transaction():
        with real_transaction() as conn:
            yield _CrashingConn(conn)

    engine.db.transaction = crashing_transaction
    try:
        engine.submit("echo", {"message": "x"}, force_approval=True)
        raise AssertionError("submit should surface the request failure")
    except sqlite3.OperationalError:
        pass
    finally:
        engine.db.transaction = real_transaction
    orphans = engine.db.query_all("SELECT id FROM jobs WHERE state='pending-approval'")
    assert orphans == [], "the job insert must roll back with its failed request"
    # safety net: a pre-existing orphan is parked by the sweeper
    engine.db.execute(
        "INSERT INTO jobs(id, kind, payload, state, created_at) "
        "VALUES('job_orphan1', 'echo', '{\"message\":\"o\"}', 'pending-approval', '2020-01-01T00:00:00.000+00:00')")
    engine._expire_stale_approvals()
    assert engine.get("job_orphan1")["state"] == "cancelled"


def test_sw035_execute_never_commits_outer_transaction(tmp_path):
    from samwise_companion.config import Settings
    from samwise_companion.db import Database

    db = Database(Settings(data_dir=tmp_path).db_path)
    db.execute("INSERT INTO counters(name, value, updated_at) VALUES('t', 0, 'x')")
    try:
        with db.transaction() as conn:
            conn.execute("UPDATE counters SET value=1 WHERE name='t'")
            db.execute("UPDATE counters SET value=2 WHERE name='t'")  # ordinary execute
            raise ValueError("rollback intended")
    except ValueError:
        pass
    assert db.scalar("SELECT value FROM counters WHERE name=?", ("t",)) == 0, \
        "ordinary execute() must not defeat the outer rollback (SW-035)"


def test_sw035_execute_commits_standalone(tmp_path):
    from samwise_companion.config import Settings
    from samwise_companion.db import Database

    db = Database(Settings(data_dir=tmp_path).db_path)
    db.execute("INSERT INTO counters(name, value, updated_at) VALUES('t', 0, 'x')")
    assert db.scalar("SELECT value FROM counters WHERE name=?", ("t",)) == 0


# ---------------------------------------------------------------------------
# §3 — administrative authorization
# ---------------------------------------------------------------------------

def _set_pin(engine, pin="1357"):
    from samwise_companion.security import hash_pin
    engine.db.set_meta("approval_pin_hash", hash_pin(pin))


def test_sw039_evidence_clear_requires_pin(client, app):
    token = get_csrf(client)
    r = client.post("/settings/evidence/clear",
                    data={"csrf_token": token, "confirm": "ERASE"}, follow_redirects=False)
    assert r.status_code == 403
    assert "approval PIN" in r.text
    _set_pin(app.state.companion.engine)
    r_bad = client.post("/settings/evidence/clear",
                        data={"csrf_token": token, "confirm": "ERASE", "pin": "0000"},
                        follow_redirects=False)
    assert r_bad.status_code == 403
    r_ok = client.post("/settings/evidence/clear",
                       data={"csrf_token": token, "confirm": "ERASE", "pin": "1357"},
                       follow_redirects=False)
    assert r_ok.status_code == 303


def test_sw040_session_revoke_requires_pin(client, app):
    token = get_csrf(client)
    settings = app.state.companion.settings
    other = client.get("/").cookies.get(settings.session_cookie)
    r = client.post(f"/settings/sessions/{other}/revoke",
                    data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 403
    _set_pin(app.state.companion.engine)
    r_bad = client.post(f"/settings/sessions/{other}/revoke",
                        data={"csrf_token": token, "pin": "0000"}, follow_redirects=False)
    assert r_bad.status_code == 403
    r_ok = client.post(f"/settings/sessions/{other}/revoke",
                       data={"csrf_token": token, "pin": "1357"}, follow_redirects=False)
    assert r_ok.status_code == 303
    assert app.state.companion.db.query_one(
        "SELECT id FROM sessions WHERE id=?", (other,)) is None


def test_sw043_admin_actions_are_attributed_honestly(client, app):
    token = get_csrf(client)
    settings = app.state.companion.settings
    _set_pin(app.state.companion.engine)
    other = client.get("/").cookies.get(settings.session_cookie)
    client.post(f"/settings/sessions/{other}/revoke",
                data={"csrf_token": token, "pin": "1357"}, follow_redirects=False)
    client.post("/settings/evidence/clear",
                data={"csrf_token": token, "confirm": "ERASE", "pin": "1357"},
                follow_redirects=False)
    entries = client.get("/api/audit?limit=30").json()["items"]
    revoke = next(a for a in entries if a["action"] == "settings.session_revoke")
    clear = next(a for a in entries if a["action"] == "settings.evidence_cleared")
    assert revoke["actor"] == "human (PIN verified)"
    assert clear["actor"] == "human (PIN verified)"
    # failed verification is NOT attributed to a human
    client.post("/settings/evidence/clear",
                data={"csrf_token": token, "confirm": "ERASE", "pin": "0000"},
                follow_redirects=False)
    entries = client.get("/api/audit?limit=10").json()["items"]
    refused = [a for a in entries if a["action"] == "settings.evidence_clear"
               and a["actor"] == "reject"]
    assert refused, "a failed PIN attempt must be recorded as a rejection"


# ---------------------------------------------------------------------------
# §4 — idempotency
# ---------------------------------------------------------------------------

def test_sw029_timeout_is_part_of_the_fingerprint(client):
    token = get_csrf(client)
    key = "sw029-timeout-key"
    r1 = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "x"},
                                         "idempotency_key": key, "timeout_seconds": 5},
                   token=token)
    assert r1.status_code == 201
    r2 = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "x"},
                                         "idempotency_key": key, "timeout_seconds": 120},
                   token=token)
    assert r2.status_code == 409
    assert r2.json()["error"] == "idempotency_conflict"


def test_sw029_source_is_part_of_the_fingerprint(client, app):
    from samwise_companion.jobs.engine import IdempotencyConflict

    engine = app.state.companion.engine
    row1, created1 = engine.submit("echo", {"message": "x"}, idempotency_key="sw029-src-1",
                                   source="api")
    assert created1 is True
    # same payload, different authorization surface -> explicit conflict
    with pytest.raises(IdempotencyConflict):
        engine.submit("echo", {"message": "x"}, idempotency_key="sw029-src-1",
                      source="html-form")
    # identical surface retries still deduplicate
    row2, created2 = engine.submit("echo", {"message": "x"}, idempotency_key="sw029-src-1",
                                   source="api")
    assert created2 is False and row2["id"] == row1["id"]


def test_sw029_identical_retry_still_deduplicates(client):
    token = get_csrf(client)
    key = "sw029-identical-key"
    r1 = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "x"},
                                         "idempotency_key": key, "timeout_seconds": 20},
                   token=token)
    r2 = post_json(client, "/api/jobs", {"kind": "echo", "payload": {"message": "x"},
                                         "idempotency_key": key, "timeout_seconds": 20},
                   token=token)
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["job"]["id"] == r2.json()["job"]["id"]


def test_sw053_html_idempotency_conflict_is_409(client):
    token = get_csrf(client)
    r1 = client.post("/lab/tasks/create",
                     data={"csrf_token": token, "kind": "echo",
                           "payload": json.dumps({"message": "first"}),
                           "idempotency_key": "sw053-html-1"}, follow_redirects=False)
    assert r1.status_code == 303
    r2 = client.post("/lab/tasks/create",
                     data={"csrf_token": token, "kind": "echo",
                           "payload": json.dumps({"message": "different"}),
                           "idempotency_key": "sw053-html-1"}, follow_redirects=False)
    assert r2.status_code == 409, "HTML path must return the explicit conflict, not 500"
    assert "Idempotency conflict" in r2.text


# ---------------------------------------------------------------------------
# §5 — Ollama adapter
# ---------------------------------------------------------------------------

def test_sw023_generation_options_are_bounded(app):
    from samwise_companion.adapters.ollama import OllamaAdapter

    spec = OllamaAdapter(app.state.companion.settings).job_spec()
    for bad in ({"num_predict": 10**9}, {"num_ctx": -5}, {"temperature": 99.0},
                {"nonsense": 1}, {"seed": float("nan")}):
        with pytest.raises(Exception):
            spec.validate({"model": "m", "prompt": "p", "options": bad})
    ok = spec.validate({"model": "m", "prompt": "p",
                        "options": {"num_predict": 256, "temperature": 0.7, "stop": ["</s>"]}})
    assert ok["options"] == {"num_predict": 256, "temperature": 0.7, "stop": ["</s>"]}


def _mock_ollama(app, health=b'{"version":"x"}', tags=b'{"models":[{"name":"m1"}]}',
                 gen=b'{"model":"m1","response":"ok","done":true}'):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/version"):
            return httpx.Response(200, content=health)
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, content=tags)
        return httpx.Response(200, content=gen)

    app.state.companion.ollama._http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler))


def test_sw036_malformed_health_is_controlled(app):
    from samwise_companion.adapters.base import AdapterHealth

    app.state.companion.engine.db.set_meta("adapters.ollama.enabled", "1")
    for body in (b'[1,2,3]', b'{"foo":1}', b'not-json{', b'{"version": 42}'):
        _mock_ollama(app, health=body)
        status = asyncio.run(app.state.companion.ollama.check_health())
        assert status.health == AdapterHealth.UNREACHABLE, body
        assert "error" in status.detail


def test_sw036_valid_health_is_healthy(app):
    from samwise_companion.adapters.base import AdapterHealth

    app.state.companion.engine.db.set_meta("adapters.ollama.enabled", "1")
    _mock_ollama(app)
    status = asyncio.run(app.state.companion.ollama.check_health())
    assert status.health == AdapterHealth.HEALTHY
    assert status.detail["version"] == "x"


def test_sw037_malformed_model_discovery_is_controlled(app):
    from samwise_companion.adapters.base import AdapterError

    app.state.companion.engine.db.set_meta("adapters.ollama.enabled", "1")
    for body in (b'[1,2]', b'{"models":["m1"]}', b'nope', b'{"models":[{"name":5}]}'):
        _mock_ollama(app, tags=body)
        with pytest.raises(AdapterError):
            asyncio.run(app.state.companion.ollama.list_models())


def test_sw037_valid_model_discovery(app):
    app.state.companion.engine.db.set_meta("adapters.ollama.enabled", "1")
    _mock_ollama(app)
    names = asyncio.run(app.state.companion.ollama.list_models())
    assert names == ["m1"]


def test_sw038_disabled_adapter_advertises_nothing(app):
    assert app.state.companion.ollama_enabled_fn() is False
    for cap in app.state.companion.ollama.capabilities():
        assert cap["available"] is False, f"{cap['id']} advertised while disabled"


def test_sw052_inference_response_validation(app):
    from samwise_companion.adapters.base import AdapterError

    app.state.companion.engine.db.set_meta("adapters.ollama.enabled", "1")
    for gen in (b'{"model":"m1","done":true}',
                b'{"model":"m1","response":"half","done":false}',
                b'{"model":7,"response":null,"done":"yes"}'):
        _mock_ollama(app, gen=gen)
        with pytest.raises(AdapterError):
            asyncio.run(app.state.companion.ollama.generate(model="m1", prompt="p"))
    _mock_ollama(app)  # valid response
    result = asyncio.run(app.state.companion.ollama.generate(model="m1", prompt="p"))
    assert result == {"model": "m1", "response": "ok", "done": True,
                      "total_duration_ns": None, "eval_count": None}


# ---------------------------------------------------------------------------
# §6 — communication laboratory
# ---------------------------------------------------------------------------

def test_sw031_wrong_nonce_replay_is_refused(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page = client.get(r.headers["location"])
    import re

    cid = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page.text).group(1)
    nonce = re.search(r"challenge-nonce\">([^<]+)</code>", page.text).group(1)
    client.post("/lab/challenge/solve", data={"csrf_token": token, "challenge_id": cid,
                                              "nonce": nonce}, follow_redirects=False)
    r2 = client.post("/lab/challenge/solve", data={"csrf_token": token, "challenge_id": cid,
                                                   "nonce": "WRONG-NONCE"}, follow_redirects=False)
    assert r2.status_code == 403, "a solved challenge must reject incorrect nonces"
    api = client.get(f"/api/lab/challenge/{cid}").json()["challenge"]
    assert api["status"] == "solved"  # still solved, but the attempt failed


def test_sw031_correct_nonce_replay_is_flagged(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page = client.get(r.headers["location"])
    import re

    cid = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page.text).group(1)
    nonce = re.search(r"challenge-nonce\">([^<]+)</code>", page.text).group(1)
    client.post("/lab/challenge/solve", data={"csrf_token": token, "challenge_id": cid,
                                              "nonce": nonce}, follow_redirects=False)
    r2 = client.post("/api/lab/challenge/solve",
                     content=json.dumps({"challenge_id": cid, "nonce": nonce}),
                     headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r2.status_code == 200
    assert r2.json()["challenge"]["replay"] is True


def test_sw034_solve_update_is_status_guarded(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page = client.get(r.headers["location"])
    import re

    cid = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page.text).group(1)
    nonce = re.search(r"challenge-nonce\">([^<]+)</code>", page.text).group(1)
    from samwise_companion.web.api import _solve_challenge

    # solve once through the API
    r1 = client.post("/api/lab/challenge/solve",
                     content=json.dumps({"challenge_id": cid, "nonce": nonce}),
                     headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r1.status_code == 200
    # the second solve (same nonce) is a replay, not a re-decision
    ok, payload = _solve_challenge(client.app.state.companion.db, cid, nonce)
    assert ok is True and payload.get("replay") is True


def test_sw056_whitespace_is_preserved_exactly(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "echo",
                                        "payload": {"message": "  padded message  "}},
                  token=token)
    job = wait_job(client, r.json()["job"]["id"])
    assert job["result"]["echo"] == "  padded message  "
    r2 = post_json(client, "/api/jobs", {"kind": "transform",
                                         "payload": {"text": "  keep me  ", "operation": "reverse"}},
                   token=token)
    job2 = wait_job(client, r2.json()["job"]["id"])
    assert job2["result"]["output"] == "  em peek  "


def test_sw056_newline_and_tabs_preserved(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "echo",
                                        "payload": {"message": "line1\n\tline2\t"}})
    job = wait_job(client, r.json()["job"]["id"]) if r.status_code == 201 else None
    if job is None:
        token = get_csrf(client)
        r = post_json(client, "/api/jobs", {"kind": "echo",
                                            "payload": {"message": "line1\n\tline2\t"}},
                      token=token)
        job = wait_job(client, r.json()["job"]["id"])
    assert job["result"]["echo"] == "line1\n\tline2\t"


def test_sw057_unknown_payload_fields_are_rejected(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "echo",
                                        "payload": {"message": "x", "sneaky": 1}},
                  token=token)
    assert r.status_code == 400
    assert "unknown fields" in r.json()["detail"]
    assert "sneaky" in r.json()["detail"]


def test_sw059_json_message_exact_fidelity(client):
    token = get_csrf(client)
    content = "  exact content with padding  "
    r = post_json(client, "/api/messages", {"content": content}, token=token)
    assert r.json()["message"]["content"] == content
    listing = client.get("/api/messages").json()["items"][0]
    assert listing["content"] == content


def test_sw059_lab_json_post_exact_echo(client):
    token = get_csrf(client)
    content = "  padded echo  \t"
    r = client.post("/lab/json-post", content=json.dumps({"message": content}),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    received = r.json()["received"]
    assert received["message"] == content
    assert received["chars"] == len(content)
    assert received["utf8_bytes"] == len(content.encode("utf-8"))


def test_sw060_oversized_html_input_rejected_not_truncated(client):
    token = get_csrf(client)
    big = "A" * 2500
    r = client.post("/lab/form-post", data={"csrf_token": token, "name": "x", "message": big},
                    follow_redirects=False)
    assert r.status_code == 422
    assert "too long" in r.text.lower()
    count = client.app.state.companion.db.scalar("SELECT COUNT(*) FROM messages")
    assert count == 0, "nothing may be stored for a rejected submission"


def test_sw061_unicode_counts_are_correct(client):
    token = get_csrf(client)
    message = "héllo wörld ✓"  # 13 chars, 17 UTF-8 bytes
    r = client.post("/lab/json-post", content=json.dumps({"message": message}),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    received = r.json()["received"]
    assert received["chars"] == 13
    assert received["utf8_bytes"] == 17
    assert "bytes" not in received or received.get("bytes") in (None, 17)
    ev = client.get("/api/lab/evidence?kind=lab.json_post").json()["items"][0]
    assert ev["detail"]["chars"] == 13 and ev["detail"]["utf8_bytes"] == 17


# ---------------------------------------------------------------------------
# §7 — configuration and installation
# ---------------------------------------------------------------------------

def test_sw033_fractional_integers_rejected():
    from samwise_companion.config import SettingsError, load_settings

    for overrides in ({"port": 8787.9}, {"job_max_attempts": 2.9}, {"session_max_active": 300.7}):
        with pytest.raises(SettingsError, match="whole number"):
            load_settings(data_dir=None, overrides=dict(overrides))


def test_sw033_integral_floats_accepted():
    from samwise_companion.config import load_settings

    s = load_settings(data_dir=None, overrides={"port": 8787.0})
    assert s.port == 8787


def test_sw047_invalid_settings_structures_rejected(tmp_path):
    from samwise_companion.config import Settings, SettingsError, ensure_data_dir, load_settings, write_default_settings_file

    data = tmp_path / "data"
    settings = Settings(data_dir=data)
    ensure_data_dir(settings)
    config = write_default_settings_file(settings)
    for text in ("[1,2,3]", "42", "null", '"string"'):
        config.write_text(text, encoding="utf-8")
        with pytest.raises(SettingsError, match="JSON object"):
            load_settings(data_dir=data)


def test_sw048_invalid_booleans_rejected():
    from samwise_companion.config import SettingsError, load_settings

    for raw in ("maybe", "2", "null", "[]", "TRUEX", "enabled?"):
        with pytest.raises(SettingsError):
            load_settings(data_dir=None, overrides={"ollama_enabled": raw})


def test_sw048_valid_booleans_accepted():
    from samwise_companion.config import load_settings

    for raw, expected in (("true", True), ("0", False), ("YES", True), ("off", False),
                          ("enabled", True), ("disabled", False)):
        s = load_settings(data_dir=None, overrides={"ollama_enabled": raw})
        assert s.ollama_enabled is expected, raw


def test_sw046_symlinked_data_dir_refused(tmp_path):
    import os

    from samwise_companion.config import Settings, SettingsError, ensure_data_dir

    home = tmp_path / "home"
    victim = home / "victim"
    victim.mkdir(parents=True)
    if os.name != "nt":
        os.chmod(victim, 0o755)
    before = victim.stat().st_mode
    link = home / "data-link"
    if os.name == "nt":
        import subprocess
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(victim)],
                       capture_output=True, check=True)
    else:
        link.symlink_to(victim)
    with pytest.raises(SettingsError, match="symlink|reparse"):
        ensure_data_dir(Settings(data_dir=link))
    assert victim.stat().st_mode == before, "target permissions untouched"
    assert list(victim.iterdir()) == []


def test_sw046_ownership_checked_and_marker_written(tmp_path):
    import os
    import stat as stat_mod

    from samwise_companion.config import Settings, ensure_data_dir

    data = tmp_path / "data"
    s = Settings(data_dir=data)
    ensure_data_dir(s)
    if os.name != "nt":
        assert stat_mod.S_IMODE(data.stat().st_mode) == 0o700
    else:
        from samwise_companion._windows_private import check_private
        check_private(data)
    marker = data / ".samwise-companion-data"
    assert marker.is_file()
    assert json.loads(marker.read_text()) == {"app": "samwise-companion",
        "kind": "data", "schema": 1, "path": str(data.resolve())}


# ---------------------------------------------------------------------------
# §8 — diagnostic integrity
# ---------------------------------------------------------------------------

def test_sw024_evidence_failures_are_visible(app):
    from samwise_companion import diagnostics
    from samwise_companion.web.deps import record_evidence

    diagnostics.reset()
    db = app.state.companion.db
    orig = db.execute

    def broken(sql, params=()):
        if "lab_evidence" in sql:
            raise sqlite3.OperationalError("simulated")
        return orig(sql, params)

    db.execute = broken
    try:
        record_evidence(_stub_request(), db, app.state.companion.settings, kind="probe")
    finally:
        db.execute = orig
    snap = diagnostics.snapshot()
    assert snap["evidence_write_failures"] >= 1
    from samwise_companion.security import add_evidence

    db.execute = broken
    try:
        with pytest.raises(sqlite3.OperationalError):
            add_evidence(db, kind="direct", method="GET", path="/x")
        assert diagnostics.snapshot()["evidence_write_failures"] >= 2
    finally:
        db.execute = orig
        diagnostics.reset()


def test_sw026_job_event_failures_are_visible(app):
    from samwise_companion import diagnostics

    diagnostics.reset()
    engine = app.state.companion.engine
    orig = engine.db.execute

    def broken(sql, params=()):
        if "job_events" in sql:
            raise sqlite3.OperationalError("simulated")
        return orig(sql, params)

    engine.db.execute = broken
    try:
        engine._event("job_x", "probe", "detail")
        assert diagnostics.snapshot()["job_event_write_failures"] == 1
    finally:
        engine.db.execute = orig
        diagnostics.reset()


def test_sw044_audit_failures_are_visible(app):
    from samwise_companion import diagnostics
    from samwise_companion.security import audit

    diagnostics.reset()
    db = app.state.companion.db
    orig = db.execute

    def broken(sql, params=()):
        if "audit_log" in sql:
            raise sqlite3.OperationalError("simulated")
        return orig(sql, params)

    db.execute = broken
    try:
        audit(db, actor="system", action="probe")  # must not raise
        assert diagnostics.snapshot()["audit_write_failures"] == 1
    finally:
        db.execute = orig
        diagnostics.reset()


def test_sw044_health_exposes_diagnostics(client):
    body = client.get("/api/health").json()
    assert body["diagnostics"] == {"evidence_write_failures": 0,
                                   "job_event_write_failures": 0,
                                   "audit_write_failures": 0}


class _StubURL:
    path = "/probe"


class _StubHeaders(dict):
    def get(self, k, d=None):
        return dict(self).get(k.lower(), d)


class _StubRequest:
    method = "GET"
    url = _StubURL()
    headers = _StubHeaders()


def _stub_request():
    return _StubRequest()


def test_sw032_nonfinite_json_rejected_everywhere(client):
    token = get_csrf(client)
    r = client.post("/api/messages", content=b'{"content": "x", "junk": NaN}',
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 400
    assert "non-finite" in r.json()["detail"]
    # lab payload path
    r2 = client.post("/lab/tasks/create",
                     data={"csrf_token": token, "kind": "echo",
                           "payload": '{"message": "x", "junk": Infinity}'},
                     follow_redirects=False)
    assert r2.status_code == 422


def test_sw032_delay_rejects_nonfinite_seconds(client):
    token = get_csrf(client)
    r = post_json(client, "/api/jobs", {"kind": "delay",
                                        "payload": {"seconds": float("nan")}}, token=token)
    assert r.status_code == 400


def test_sw041_malformed_origin_is_403_not_500(client):
    token = get_csrf(client)
    for origin in ("http://127.0.0.1:99999999999999", "http://127.0.0.1:notaport",
                   "http://127.0.0.1:8787:extra"):
        r = client.post("/api/messages", content=json.dumps({"content": "x"}),
                        headers={"Content-Type": "application/json", "X-CSRF-Token": token,
                                 "Origin": origin})
        assert r.status_code == 403, f"{origin!r} -> {r.status_code}"


def test_sw025_get_side_effects_documented_and_session_preserving(client, app):
    """GETs log evidence but never slide session expiry (SW-025)."""
    settings = app.state.companion.settings
    client.get("/")  # establish session
    sid = client.cookies.get(settings.session_cookie)
    db = app.state.companion.db
    before = db.query_one("SELECT last_seen_at, expires_at FROM sessions WHERE id=?", (sid,))
    time.sleep(0.05)
    client.get("/api/jobs")
    after = db.query_one("SELECT last_seen_at, expires_at FROM sessions WHERE id=?", (sid,))
    assert (before["last_seen_at"], before["expires_at"]) == (after["last_seen_at"], after["expires_at"]), \
        "API GET evidence logging must not mutate the session row"
    # a page GET still refreshes the session (documented behavior)
    client.get("/")
    after_page = db.query_one("SELECT last_seen_at FROM sessions WHERE id=?", (sid,))
    assert after_page["last_seen_at"] >= after["last_seen_at"]
