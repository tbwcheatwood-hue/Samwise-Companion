"""HTML form submission tests — the no-JS core workflow."""

from __future__ import annotations

import re

from tests.conftest import get_csrf, wait_job


def test_all_pages_render_with_nav(client):
    pages = ["/", "/lab", "/lab/evidence", "/capabilities", "/tasks", "/results",
             "/adapters", "/permissions", "/activity", "/settings", "/docs"]
    for page in pages:
        r = client.get(page)
        assert r.status_code == 200, f"{page} failed: {r.status_code}"
        assert 'name="csrf-token"' in r.text, f"{page} lacks csrf meta"
        for label in ("Overview", "Integration Laboratory", "Capability Directory",
                      "Task Queue", "Results", "Application Adapters", "Permissions",
                      "Activity Log", "Settings", "Documentation"):
            assert label in r.text, f"{page} lacks nav item {label}"


def test_html_form_post_round_trip(client):
    token = get_csrf(client)
    r = client.post("/lab/form-post", data={"csrf_token": token, "name": "Samwise",
                                            "message": "genuine form POST"},
                    follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/lab/posted/")
    detail = client.get(r.headers["location"])
    assert detail.status_code == 200
    assert "genuine form POST" in detail.text
    assert "html-form" in detail.text  # source shown on the acknowledgment page


def test_html_form_post_requires_csrf(client):
    r = client.post("/lab/form-post", data={"message": "no token"}, follow_redirects=False)
    assert r.status_code == 403


def test_html_form_post_rejects_empty_message(client):
    token = get_csrf(client)
    r = client.post("/lab/form-post", data={"csrf_token": token, "message": ""})
    assert r.status_code == 422


def test_persistent_message_via_form(client):
    token = get_csrf(client)
    r = client.post("/lab/messages", data={"csrf_token": token, "content": "form message"},
                    follow_redirects=False)
    assert r.status_code == 303
    lab = client.get("/lab")
    assert "form message" in lab.text


def test_persistent_counter_increments(client):
    token = get_csrf(client)
    r1 = client.post("/lab/counter", data={"csrf_token": token}, follow_redirects=True)
    assert "counter-current" in r1.text
    r2 = client.post("/lab/counter", data={"csrf_token": token}, follow_redirects=True)
    # the current value grows across submissions (durable SQLite counter)
    match1 = re.search(r'counter-current.*?counter-value">(\d+)</span>', r1.text, re.S)
    match2 = re.search(r'counter-current.*?counter-value">(\d+)</span>', r2.text, re.S)
    assert match1 and match2
    assert int(match2.group(1)) == int(match1.group(1)) + 1


def test_challenge_response_full_cycle(client):
    token = get_csrf(client)
    r = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"])
    challenge_id = re.search(r"Challenge ID</dt><dd><code class=\"challenge-id\">(chal_[0-9a-f]+)<",
                             page.text).group(1)
    nonce = re.search(r'challenge-nonce">([^<]+)</code>', page.text).group(1)
    assert nonce, "nonce must be visible on the challenge page"

    # wrong nonce is refused and marks the challenge failed
    bad = client.post("/lab/challenge/solve",
                      data={"csrf_token": token, "challenge_id": challenge_id,
                            "nonce": "wrong-answer"},
                      follow_redirects=False)
    assert bad.status_code == 403
    # issue a fresh challenge (the failed one is terminal)
    r2 = client.post("/lab/challenge/issue", data={"csrf_token": token}, follow_redirects=False)
    page2 = client.get(r2.headers["location"])
    challenge_id2 = re.search(r"challenge-id\">(chal_[0-9a-f]+)<", page2.text).group(1)
    nonce2 = re.search(r'challenge-nonce">([^<]+)</code>', page2.text).group(1)

    solved = client.post("/lab/challenge/solve",
                         data={"csrf_token": token, "challenge_id": challenge_id2,
                               "nonce": nonce2},
                         follow_redirects=False)
    assert solved.status_code == 303
    solved_page = client.get(solved.headers["location"])
    assert "Server-generated result" in solved_page.text
    assert re.search(r"nonce-value\">[0-9a-f]{32}</code>", solved_page.text), \
        "the server must reveal a unique stored result only after a correct submission"

    api = client.get(f"/api/lab/challenge/{challenge_id2}").json()["challenge"]
    assert api["status"] == "solved"
    assert api["server_result"] and len(api["server_result"]) == 32


def test_task_creation_form_end_to_end(client):
    token = get_csrf(client)
    r = client.post("/lab/tasks/create",
                    data={"csrf_token": token, "kind": "echo",
                          "payload": '{"message": "hello from the queue"}'},
                    follow_redirects=False)
    assert r.status_code == 303
    job_url = r.headers["location"]
    assert job_url.startswith("/tasks/job_")
    job_id = job_url.rsplit("/", 1)[1]
    job = wait_job(client, job_id)
    assert job["state"] == "completed"
    assert job["result"]["output"] == "hello from the queue"
    detail = client.get(job_url)
    assert "Event history" in detail.text


def test_job_lookup_form_redirects(client):
    token = get_csrf(client)
    r = client.post("/lab/tasks/create",
                    data={"csrf_token": token, "kind": "echo",
                          "payload": '{"message": "lookup"}'},
                    follow_redirects=False)
    job_id = r.headers["location"].rsplit("/", 1)[1]
    r2 = client.get("/tasks", params={"job_id": job_id}, follow_redirects=False)
    assert r2.status_code == 303
    assert r2.headers["location"] == f"/tasks/{job_id}"


def test_session_persistence_experiment(client):
    first = client.get("/lab/session")
    assert "new session" in first.text or "session retained" in first.text
    second = client.get("/lab/session")
    assert "session retained" in second.text, "cookie was not retained by the client"
    match = re.search(r'session-visits">(\d+)<', second.text)
    assert match and int(match.group(1)) >= 2, "visit counter must increase"


def test_audio_experiment_serves_bundled_tone(client):
    r = client.get("/lab/audio/test-tone.wav")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/wav")
    assert int(r.headers["content-length"]) > 50_000
    assert r.content[:4] == b"RIFF", "must be a real WAV file"


def test_evidence_viewer_page_and_filter(client):
    client.get("/api/health")
    page = client.get("/lab/evidence")
    assert page.status_code == 200
    assert "health.read" in page.text
    filtered = client.get("/lab/evidence", params={"kind": "health.read"})
    assert filtered.status_code == 200
    assert "health.read" in filtered.text


def test_results_page_lists_completed(client):
    token = get_csrf(client)
    r = post_json_job(client, token, {"message": "results-page"})
    job = wait_job(client, r)
    assert job["state"] == "completed"
    page = client.get("/results")
    assert "results-page" in page.text


def post_json_job(client, token, payload, kind="echo"):
    r = client.post("/api/jobs", content=_json({"kind": kind, "payload": payload}),
                    headers={"Content-Type": "application/json", "X-CSRF-Token": token})
    assert r.status_code == 201, r.text
    return r.json()["job"]["id"]


def _json(obj):
    import json
    return json.dumps(obj)


def test_docs_page_renders_skill(client):
    page = client.get("/docs")
    assert page.status_code == 200
    assert "SKILL.md" in page.text
    raw = client.get("/docs/skill")
    assert raw.status_code == 200
    assert raw.headers["content-type"].startswith("text/plain")
    assert "samwise-companion" in raw.text.lower()
