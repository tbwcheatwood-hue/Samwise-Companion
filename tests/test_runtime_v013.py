"""Disposable local runtime contracts. No host adapter/server, device identity or host ACL changes."""
import asyncio
import json
import logging
import os
import re
import sqlite3

import httpx
import pytest
from starlette.testclient import TestClient

from samwise_companion import diagnostics
from samwise_companion.adapters.base import AdapterError
from samwise_companion.config import (DATA_DIR_MARKER, Settings, SettingsError, ensure_data_dir,
                                      load_settings, resolve_data_dir, validate_data_dir)
from samwise_companion.security import ensure_setup_token, verify_setup_token
from samwise_companion.web.app import create_app
from tests.conftest import BASE, get_csrf, make_settings


@pytest.fixture
def local(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        yield client, app.state.companion


def test_platform_private_default(monkeypatch, tmp_path):
    monkeypatch.delenv("SAMWISE_DATA_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    parent = tmp_path / ("Local" if os.name == "nt" else ".local/share")
    assert resolve_data_dir() == parent / "samwise-companion"
    assert not parent.exists()  # resolution is read-only


@pytest.mark.parametrize("populated", [False, True])
def test_unmarked_tree_is_never_adopted(tmp_path, populated):
    tree = tmp_path / "unrelated"
    tree.mkdir(mode=0o700)
    if populated:
        (tree / "samwise.db").write_bytes(b"not ownership")
    before = {p.name: p.read_bytes() for p in tree.iterdir()}
    mode = tree.stat().st_mode
    with pytest.raises(SettingsError):
        create_app(Settings(data_dir=tree))
    assert {p.name: p.read_bytes() for p in tree.iterdir()} == before
    assert tree.stat().st_mode == mode


def test_marker_is_private_and_bound_to_fresh_leaf(tmp_path):
    data = ensure_data_dir(Settings(data_dir=tmp_path / "data"))
    marker = data / DATA_DIR_MARKER
    doc = json.loads(marker.read_text(encoding="utf-8"))
    assert doc == {"app": "samwise-companion", "schema": 1, "kind": "data", "path": str(data.resolve())}
    assert validate_data_dir(data, require_marker=True) == data
    if os.name == "nt":
        from samwise_companion._windows_private import check_private
        check_private(data)
        check_private(marker)
    else:
        assert data.stat().st_mode & 0o777 == 0o700
        assert marker.stat().st_mode & 0o777 == 0o600
    new_path = data.rename(tmp_path / "moved")
    with pytest.raises(SettingsError, match="marker"):
        ensure_data_dir(Settings(data_dir=new_path))
    assert json.loads((new_path / DATA_DIR_MARKER).read_text()) == doc


def test_linked_runtime_file_refused_before_open(tmp_path):
    data = ensure_data_dir(Settings(data_dir=tmp_path / "data"))
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_bytes(b"preserve me")
    os.link(unrelated, data / "samwise.db")
    with pytest.raises(SettingsError, match="linked"):
        create_app(Settings(data_dir=data))
    assert unrelated.read_bytes() == b"preserve me"


def test_config_file_cannot_relocate_data(tmp_path):
    data = ensure_data_dir(Settings(data_dir=tmp_path / "data"))
    cfg = data / "settings.json"
    with os.fdopen(os.open(cfg, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
        json.dump({"data_dir": str(tmp_path / "other")}, out)
    with pytest.raises(SettingsError, match="redirect"):
        load_settings(data_dir=data)
    assert not (tmp_path / "other").exists()


def test_bootstrap_lifecycle_without_logging(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    cfg = make_settings(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as client:
        s = app.state.companion
        secret_path = cfg.resolved_data_dir / "setup-token.txt"
        secret = secret_path.read_text(encoding="ascii").strip()
        assert secret not in caplog.text
        assert verify_setup_token(s.db, cfg, secret)
        assert ensure_setup_token(s.db, cfg) == secret
        csrf = get_csrf(client)
        result = client.post("/settings/pin", data=dict(csrf_token=csrf, setup_token=secret,
                             new_pin="local-test-pin", confirm="local-test-pin"), follow_redirects=False)
        assert result.status_code == 303
        assert not secret_path.exists() and s.db.get_meta("setup_token_hash") is None
        assert not verify_setup_token(s.db, cfg, secret)
        assert ensure_setup_token(s.db, cfg) is None
        assert secret not in client.get("/api/audit").text


def test_bootstrap_rejects_mismatched_hash(local):
    _, s = local
    s.db.set_meta("setup_token_hash", "0" * 64)
    with pytest.raises(SettingsError, match="disagree"):
        ensure_setup_token(s.db, s.settings)


def test_revocation_handle_is_not_bearer(local):
    client, s = local
    csrf = get_csrf(client)
    cookie = client.cookies.get(s.settings.session_cookie)
    page = client.get("/permissions").text
    assert cookie not in page
    handle, = re.findall(r'action="/settings/sessions/([a-f0-9]{64})/revoke"', page)
    assert "name=\"pin\"" in page
    from samwise_companion.security import hash_pin
    s.db.set_meta("approval_pin_hash", hash_pin("test-pin"))
    resp = client.post(f"/settings/sessions/{handle}/revoke",
                       data={"csrf_token": csrf, "pin": "test-pin"}, follow_redirects=False)
    assert resp.status_code == 303 and not client.cookies.get(s.settings.session_cookie)
    assert s.db.scalar("SELECT COUNT(*) FROM sessions WHERE id=?", (cookie,)) == 0
    assert cookie not in client.get("/api/audit").text


@pytest.mark.parametrize("path,key", [("/lab/form-post", "message"), ("/lab/messages", "content")])
def test_exact_form_message(local, path, key):
    client, _ = local
    text = " \tÆ㎥ cafe\u0301 🦊\r\nend  "
    resp = client.post(path, data={"csrf_token": get_csrf(client), key: text}, follow_redirects=False)
    assert resp.status_code == 303
    stored = client.get("/api/messages").json()["items"][0]
    assert stored["content"] == text
    detail = client.get("/api/lab/evidence").json()["items"][0]["detail"]
    assert detail["message_id"] == stored["id"]
    assert (detail["chars"], detail["utf8_bytes"]) == (len(text), len(text.encode("utf-8")))


def test_counter_receipt_is_persisted(local):
    client, _ = local
    response = client.post("/lab/counter", data={"csrf_token": get_csrf(client)}, follow_redirects=False)
    receipt = response.headers["location"].split("?receipt=")[1]
    detail = client.get("/api/lab/evidence?kind=lab.counter").json()["items"][0]
    assert str(detail["id"]) == receipt and detail["detail"] == {"previous": 0, "current": 1}
    assert client.get(response.headers["location"]).status_code == 200
    assert client.get("/lab/counter-result").status_code == 404


def test_evidence_failure_is_counted_once(local, monkeypatch):
    client, s = local
    original = s.db.execute
    def broken(sql, params=()):
        if sql.startswith("INSERT INTO lab_evidence"):
            raise sqlite3.OperationalError("expected fixture failure")
        return original(sql, params)
    diagnostics.reset()
    try:
        monkeypatch.setattr(s.db, "execute", broken)
        health = client.get("/api/health").json()
        assert health["status"] == "degraded"
        assert health["diagnostics"]["evidence_write_failures"] == 1
    finally:
        diagnostics.reset()


def test_chunked_body_accounted_before_parser(local):
    client, s = local
    token = get_csrf(client)
    response = client.post("/api/messages", headers={"X-CSRF-Token": token},
                           content=iter([b"A" * (s.settings.max_body_bytes // 2)] * 3))
    assert response.status_code == 413
    assert s.db.table_count("messages") == 0


def test_adapter_configuration_and_disabled_transport(tmp_path):
    calls = []
    def mock(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"version": "fixture"})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as http:
            app = create_app(make_settings(tmp_path, ollama_base_url="http://localhost:22345"), http_client=http)
            s = app.state.companion
            try:
                status = await s.ollama.check_health()
                assert status.health.value == "disabled"
                with pytest.raises(AdapterError, match="disabled"):
                    await s.ollama.generate(model="fixture", prompt="fixture")
                assert calls == []
                s.db.set_meta("adapters.ollama.enabled", "1")
                assert (await s.ollama.check_health()).health.value == "healthy"
                assert calls == ["http://127.0.0.1:22345/api/version"]
            finally:
                s.db.close()
    asyncio.run(run())


def test_embedding_checks_settings_before_any_write(tmp_path):
    directory = tmp_path / "not-created"
    with pytest.raises(SettingsError, match="loopback"):
        create_app(Settings(data_dir=directory, ollama_base_url="https://example.invalid"))
    assert not directory.exists()


def test_nonlocal_asgi_peer_is_refused_without_creating_session(tmp_path):
    # In-process ASGI metadata only; no external socket, spoofed device or adapter.
    app = create_app(make_settings(tmp_path))
    with TestClient(app, base_url=BASE, client=("192.0.2.1", 50000)) as client:
        response = client.get("/api/health")
        assert response.status_code == 403
        assert not response.cookies and app.state.companion.db.table_count("sessions") == 0


def test_asgi_import_is_read_only(monkeypatch, tmp_path):
    import importlib
    data = tmp_path / "import-only"
    monkeypatch.setenv("SAMWISE_DATA_DIR", str(data))
    entry = importlib.import_module("samwise_companion.app")
    assert callable(entry.app) and not data.exists()


def test_actual_session_is_bound_to_first_visit_and_headers_are_not_identity(local):
    client, _ = local
    agent = "runtime-qualification-fixture/" + "a" * 320
    assert client.get("/lab/session", headers={"User-Agent": agent}).status_code == 200
    obs = client.get("/api/lab/evidence?kind=lab.session").json()["items"][0]
    assert obs["session_id"] and obs["detail"]["created"] is True
    assert obs["user_agent"] == agent
    assert "dot_verified" not in obs
