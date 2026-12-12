import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import auth
import web_status
from conftest import ROOT, ejects


@pytest.fixture
def client(monkeypatch):
    web_status.limiter = auth.LoginLimiter()
    monkeypatch.setattr(web_status, "LOGIN_FAIL_DELAY", 0)
    with TestClient(web_status.app) as c:
        yield c


def login(client, password="correct horse"):  # noqa: S107 - test password
    if not auth.password_set():
        assert client.post("/api/password", json={"new": password}).status_code == 200
    else:
        assert client.post("/api/login", json={"password": password}).status_code == 200


def write_status(name, **fields):
    (ROOT / "logs" / f"status_{name}.json").write_text(json.dumps(fields))
    # the dashboard rebuilds its snapshot once a second; don't wait for it
    web_status._local = web_status.get_status_data()


def test_pages_and_static_files(client):
    assert client.get("/").status_code == 200
    assert client.get("/login").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/alpine.min.js").status_code == 200
    assert client.get("/static/../settings.cfg").status_code == 404
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_status_reads_rip_status_files(client):
    write_status("sr0", kind="audio", drive="/dev/sr0", title="An Album", status="ripping",
                 start_time="2026-12-11T10:00:00-06:00", track_pct=42.0, overall_pct=10.0)
    write_status("sr1", drive="/dev/sr1", title="Old Movie", status="complete",
                 start_time="2026-12-10T10:00:00-06:00", end_time="2026-12-10T10:30:00-06:00")
    d = client.get("/api/status").json()
    assert [a["title"] for a in d["active"]] == ["An Album"]
    assert d["active"][0]["title_pct"] == 42.0
    assert d["history"][0]["duration_seconds"] == 1800
    assert d["nodes"][0]["self"] and d["cluster"] is False


def test_video_progress_comes_from_makemkvs_progress_file(client):
    (ROOT / "logs" / "p.log").write_text('PRGC:5057,0,"Saving"\nPRGV:16384,8192,65536\nPRGC:5057,0,"Saving"\n')
    (ROOT / "logs" / "m.log").write_text('MSG:5014,0,2,"Saving 4 titles","%1","4","file:///x"\n')
    write_status("sr0", kind="video", drive="/dev/sr0", title="M", status="ripping",
                 start_time="2026-12-11T10:00:00-06:00", progress_file="p.log", log_file="m.log")
    a = client.get("/api/status").json()["active"][0]
    assert (a["title_pct"], a["overall_pct"], a["title_current"], a["title_total"]) == (25.0, 12.5, 2, 4)


def test_websocket_pushes_status(client):
    write_status("sr0", kind="audio", drive="/dev/sr0", title="Live", status="ripping")
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["active"][0]["title"] == "Live"


def test_no_password_keeps_everything_open(client):
    a = client.get("/api/auth").json()
    assert a["password_set"] is False and a["can_act"] is True
    assert client.post("/api/eject", json={"drive": "/dev/sr0"}).json() == {"ok": True}
    assert ejects() == ["/dev/sr0"]


def test_eject_validates_the_drive(client):
    r = client.post("/api/eject", json={"drive": "/dev/sda; rm -rf /"})
    assert r.status_code == 400 and ejects() == []


def test_login_flow(client):
    login(client)
    assert client.get("/api/auth").json()["logged_in"] is True
    other = TestClient(web_status.app)
    assert other.post("/api/eject", json={"drive": "/dev/sr0"}).status_code == 401
    assert other.post("/api/password", json={"new": "hijack attempt"}).status_code == 401
    assert other.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert other.post("/api/login", json={"password": "correct horse"}).status_code == 200
    assert other.post("/api/eject", json={"drive": "/dev/sr0"}).status_code == 200
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/auth").json()["logged_in"] is False


def test_password_change_needs_the_current_one(client):
    login(client)
    assert client.post("/api/password", json={"current": "nope", "new": "new password"}).status_code == 401
    assert client.post("/api/password", json={"current": "correct horse", "new": "new password"}).status_code == 200
    assert auth.verify_password("new password", auth.password_hash())


def test_too_many_wrong_passwords(client):
    login(client)
    other = TestClient(web_status.app)
    codes = [other.post("/api/login", json={"password": f"guess {i}"}).status_code for i in range(11)]
    assert codes[-1] == 429
    assert other.post("/api/login", json={"password": "correct horse"}).status_code == 429


def test_private_view(client, settings):
    settings(webpublic="false")
    auth.set_password("correct horse")
    anon = TestClient(web_status.app)
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert anon.get("/api/status").status_code == 401
    with pytest.raises(WebSocketDisconnect), anon.websocket_connect("/ws") as ws:
        ws.receive_json()
    login(client)
    assert client.get("/api/status").status_code == 200


def test_settings_api(client):
    r = client.get("/settings", follow_redirects=False)
    assert r.status_code == 303 and "next=/settings" in r.headers["location"]
    assert client.get("/api/settings").status_code == 401
    login(client)
    fields = {f["key"]: f for f in client.get("/api/settings").json()["fields"]}
    assert fields["outputdir"]["source"] == "file"
    r = client.post("/api/settings", json={"changes": {"minlength": "abc"}})
    assert r.status_code == 400 and "whole number" in r.json()["error"]
    r = client.post("/api/settings", json={"changes": {"minlength": "600", "cluster": "peers"}})
    assert r.json() == {"ok": True, "restart": ["cluster"]}
    fields = {f["key"]: f for f in client.get("/api/settings").json()["fields"]}
    assert (fields["minlength"]["value"], fields["minlength"]["source"]) == ("600", "local")
    client.post("/api/settings", json={"changes": {"minlength": None}})
    assert {f["key"]: f for f in client.get("/api/settings").json()["fields"]}["minlength"]["source"] is None


def test_setup_api(client):
    d = client.get("/api/setup").json()
    ids = {c["id"] for c in d["checks"]}
    assert {"password", "makemkv", "license", "outputdir", "drives"} <= ids
    assert {c["id"] for c in d["capabilities"]} >= {"video", "audio", "data"}


def test_node_endpoints_need_the_cluster_token(client, monkeypatch):
    monkeypatch.setattr(web_status.cluster, "token", "s3cret")
    assert client.get("/api/node").status_code == 403
    assert client.get("/api/node", headers={"X-Cluster-Token": "s3cret"}).status_code == 200


def test_forwarded_eject_is_accepted_with_the_cluster_token(client, monkeypatch):
    auth.set_password("correct horse")
    anon = TestClient(web_status.app)
    assert anon.post("/api/eject", json={"drive": "/dev/sr0"}).status_code == 401
    monkeypatch.setattr(web_status.cluster, "token", "s3cret")
    r = anon.post("/api/eject", json={"drive": "/dev/sr0"}, headers={"X-Cluster-Token": "s3cret"})
    assert r.status_code == 200


def test_eject_for_an_unknown_node(client):
    r = client.post("/api/eject", json={"drive": "/dev/sr0", "node": "elsewhere"})
    assert r.status_code == 404 and ejects() == []


def test_startup_runs_background_jobs():
    """The drive watchers start through this hook; FastAPI versions that
    ignore the lifespan argument would leave them silently not running."""
    import asyncio
    started = []

    async def job():
        started.append(True)
        await asyncio.sleep(3600)

    web_status.background.append(job)
    try:
        with TestClient(web_status.app):
            pass
    finally:
        web_status.background.remove(job)
    assert started == [True]
