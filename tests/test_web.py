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
    web_status.refresh_local()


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
        # the first message can be a snapshot taken just before the file was
        # written; the next push (a second later) has it
        for _ in range(3):
            active = ws.receive_json()["active"]
            if active:
                break
        assert active[0]["title"] == "Live"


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


def test_secrets_are_never_sent_to_the_browser(client, settings):
    settings(license="T-SECRETLICENSEKEY", slackwebhook="https://hooks.slack.com/services/SECRET",
             clustertoken="tokentokentoken")
    login(client)
    r = client.get("/api/settings")
    for secret in ("T-SECRETLICENSEKEY", "hooks.slack.com/services/SECRET", "tokentokentoken"):
        assert secret not in r.text
    fields = {f["key"]: f for f in r.json()["fields"]}
    assert fields["license"]["value"] == "" and fields["license"]["is_set"] is True
    assert fields["slackwebhook"]["is_set"] is True
    assert fields["outputdir"]["value"]  # ordinary settings still come back
    # replacing and clearing still work, and still don't echo
    client.post("/api/settings", json={"changes": {"license": "T-NEWKEY"}})
    r = client.get("/api/settings")
    assert "T-NEWKEY" not in r.text
    client.post("/api/settings", json={"changes": {"slackwebhook": ""}})
    fields = {f["key"]: f for f in client.get("/api/settings").json()["fields"]}
    assert fields["slackwebhook"]["is_set"] is False and fields["license"]["is_set"] is True
    for secret in ("T-NEWKEY", "tokentokentoken"):
        assert secret not in client.get("/api/setup").text


def test_status_lists_every_drive_including_empty_ones(client, fake_drives):
    fake_drives.add("/dev/sr0", serial="AAA", state="no-disc")
    fake_drives.add("/dev/sr1", serial="BBB", state="tray-open")
    write_status("sr1", kind="audio", drive="/dev/sr1", title="Album", status="ripping", overall_pct=5.0)
    drives = client.get("/api/status").json()["drives"]
    assert [(d["device"], d["state"], d["node"]) for d in drives] == [
        ("/dev/sr0", "no-disc", web_status.NODE_NAME), ("/dev/sr1", "ripping", web_status.NODE_NAME)]


def test_eject_and_close_an_empty_drive(client):
    assert client.post("/api/eject", json={"drive": "/dev/sr0"}).json()["ok"]
    assert client.post("/api/eject", json={"drive": "/dev/sr0", "action": "close"}).json()["ok"]
    assert ejects() == ["/dev/sr0", "-t /dev/sr0"]
    r = client.post("/api/eject", json={"drive": "/dev/sr0", "action": "explode"})
    assert r.status_code == 400 and len(ejects()) == 2


def test_closing_a_tray_that_cant_close(client, monkeypatch):
    monkeypatch.setenv("FAKE_EJECT_EXIT", "1")
    r = client.post("/api/eject", json={"drive": "/dev/sr0", "action": "close"})
    assert r.status_code == 500 and "slot-loading" in r.json()["error"]


def test_drive_layout_api(client, fake_drives):
    fake_drives.add("/dev/sr0", serial="AAA")
    fake_drives.add("/dev/sr1", serial="BBB")
    auth.set_password("correct horse")
    anon = TestClient(web_status.app)
    body = {"order": ["serial:BBB", "serial:AAA"], "names": {"serial:BBB": "Top", "serial:AAA": "Bottom"}}
    assert anon.post("/api/drives/layout", json=body).status_code == 401
    login(client)
    assert client.post("/api/drives/layout", json=body).json() == {"ok": True}
    drives = client.get("/api/status").json()["drives"]
    assert [(d["device"], d["name"]) for d in drives] == [("/dev/sr1", "Top"), ("/dev/sr0", "Bottom")]
    r = client.post("/api/drives/layout", json={"order": [], "names": {"serial:AAA": "x" * 99}})
    assert r.status_code == 400
    r = client.post("/api/drives/layout", json={"node": "elsewhere", **body})
    assert r.status_code == 404


def test_drive_actions_are_forwarded_to_the_host_that_owns_the_drive(client, monkeypatch):
    sent = []

    async def forward(node, path, payload):
        sent.append((node, path, payload))
        return True, None
    monkeypatch.setattr(web_status.cluster, "mode", "peers")
    monkeypatch.setattr(web_status.cluster, "forward", forward)
    client.post("/api/eject", json={"drive": "/dev/sr2", "node": "basement", "action": "close"})
    client.post("/api/drives/layout", json={"node": "basement", "order": ["serial:X"], "names": {}})
    assert sent == [
        ("basement", "/api/eject", {"drive": "/dev/sr2", "node": "basement", "action": "close"}),
        ("basement", "/api/drives/layout", {"node": "basement", "order": ["serial:X"], "names": {}}),
    ]
    assert ejects() == []


def test_pages_link_static_files_by_content_hash(client):
    import re
    import assets
    html = client.get("/login").text
    m = re.search(r'href="/static/app\.css\?v=([0-9a-f]{10})"', html)
    assert m and m.group(1) == assets.file_hash(web_status.STATIC_DIR / "app.css")
    assert not re.search(r'(href|src)="/static/[^"?]+"', html)  # nothing left unversioned
    assert client.get("/login").headers["cache-control"] == "no-cache"


def test_static_cache_headers(client):
    versioned = client.get("/static/app.css?v=whatever")
    assert versioned.status_code == 200 and "immutable" in versioned.headers["cache-control"]
    assert client.get("/static/app.css").headers["cache-control"] == "no-cache"
    assert "immutable" not in client.get("/static/nope.css?v=1").headers.get("cache-control", "")


def test_version_changes_when_the_file_does(tmp_path):
    import assets
    (tmp_path / "a.css").write_text("one")
    html = '<link href="/static/a.css"><img src="/static/missing.svg">'
    first = assets.version_refs(html, tmp_path)
    assert 'src="/static/missing.svg"' in first          # unknown files left alone
    import os
    import time
    (tmp_path / "a.css").write_text("two!")
    os.utime(tmp_path / "a.css", ns=(time.time_ns(), time.time_ns() + 10**9))
    assert assets.version_refs(html, tmp_path) != first
