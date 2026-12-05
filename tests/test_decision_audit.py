from samwise_companion.security import hash_pin
from tests.conftest import get_csrf


def test_one_decision_produces_one_outcome_record(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("2391"))
    job = engine.submit("echo", {"message": "decision fixture"}, force_approval=True)[0]
    reply = client.post(f"/approvals/{job['id']}", data={"csrf_token": get_csrf(client),
                        "action": "deny", "pin": "2391"}, follow_redirects=False)
    assert reply.status_code == 303
    assert engine.db.scalar("SELECT count(*) FROM audit_log WHERE action='approval.denied'") == 1


def test_failed_pin_is_not_attributed_to_a_human(client, app):
    engine = app.state.companion.engine
    engine.db.set_meta("approval_pin_hash", hash_pin("2391"))
    job = engine.submit("echo", {"message": "decision fixture"}, force_approval=True)[0]
    reply = client.post(f"/approvals/{job['id']}", data={"csrf_token": get_csrf(client),
                        "action": "deny", "pin": "0000"}, follow_redirects=False)
    assert reply.status_code == 403
    assert engine.db.scalar("SELECT actor FROM audit_log WHERE action='approval.rejected'") == "reject"
