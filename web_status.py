#!/usr/bin/env python3
"""UltimateRip status dashboard web server."""

import asyncio
import inspect
import json
import logging
import re
import shutil
import socket
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

import assets
import auth
import common
import config
import driveinfo
import hostsetup
import tlsutil
from cluster import TOKEN_HEADER, Cluster, token_ok

SCRIPT_DIR = Path(__file__).parent
LOGS_DIR = common.LOGS_DIR
STATIC_DIR = SCRIPT_DIR / "static"

connected: set[WebSocket] = set()
node_watchers: set[WebSocket] = set()


def read_setting(key):
    """Layered: state/settings.local.cfg (web UI), then settings.cfg."""
    return config.get(key)


def read_webport():
    val = read_setting("webport")
    if val and val.isdigit():
        return int(val)
    return 8080


def get_disk_usage():
    path = read_setting("outputdir") or "/"
    try:
        usage = shutil.disk_usage(path)
        return {
            "path": path,
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
            "pct_used": round(usage.used / usage.total * 100, 1),
        }
    except Exception:
        return None


def parse_progress(progress_file_path):
    result = {
        "prgv_current": None, "prgv_total": None, "prgv_max": None,
        "prgc": None, "prgt": None, "title_current": None,
    }
    try:
        p = LOGS_DIR / progress_file_path
        if not p.exists():
            return result
        title_count = 0
        for line in p.read_text(errors="replace").splitlines():
            if line.startswith("PRGV:"):
                parts = line[5:].split(",")
                if len(parts) >= 3:
                    try:
                        result["prgv_current"] = int(parts[0])
                        result["prgv_total"] = int(parts[1])
                        result["prgv_max"] = int(parts[2])
                    except ValueError:
                        pass
            elif line.startswith("PRGC:"):
                parts = line[5:].split(",", 2)
                if parts and parts[0] == "5057":
                    title_count += 1
                m = re.search(r'"([^"]*)"', line)
                if m:
                    result["prgc"] = m.group(1)
            elif line.startswith("PRGT:"):
                m = re.search(r'"([^"]*)"', line)
                if m:
                    result["prgt"] = m.group(1)
        if title_count > 0:
            result["title_current"] = title_count
    except Exception:
        pass
    return result


def get_title_total(log_file_path):
    try:
        p = LOGS_DIR / log_file_path
        if not p.exists():
            return None
        for line in p.read_text(errors="replace").splitlines():
            if line.startswith("MSG:5014,"):
                m = re.search(r',"(\d+)","(?:file|disc):', line)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    return None


def elapsed_since(start_time):
    if not start_time:
        return None
    try:
        st = datetime.fromisoformat(start_time)
        return int((datetime.now(timezone.utc) - st).total_seconds())
    except Exception:
        return None


NODE_NAME = read_setting("nodename") or socket.gethostname()

# HTTPS (tls=on). A broken TLS setup stops the dashboard with a clear message
# rather than silently falling back to plain HTTP.
try:
    TLS = tlsutil.setup()
except RuntimeError as e:
    print(f"[ERROR] HTTPS: {e}", file=sys.stderr, flush=True)
    raise SystemExit(1) from None


def _drive_list(active):
    try:
        return driveinfo.snapshot(active)
    except Exception:
        logging.getLogger("ultimaterip").exception("couldn't list the drives")
        return []


def get_status_data():
    """Snapshot of the rips and drives on this host only."""
    active = []
    history = []

    if not LOGS_DIR.exists():
        return {"node": NODE_NAME, "active": active, "history": history, "disk": get_disk_usage(),
                "drives": _drive_list(active)}

    for f in LOGS_DIR.glob("status_*.json"):
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue

        if data.get("status") == "ripping" and data.get("kind") in ("audio", "data"):
            # the audio and data rippers write their progress straight into the status file
            active.append({
                "node": NODE_NAME,
                "kind": data.get("kind"),
                "subtitle": data.get("subtitle"),
                "drive": data.get("drive"),
                "title": data.get("title"),
                "start_time": data.get("start_time"),
                "elapsed_seconds": elapsed_since(data.get("start_time")),
                "current_op": data.get("current_op"),
                "overall_op": data.get("overall_op"),
                "title_pct": data.get("track_pct"),
                "overall_pct": data.get("overall_pct"),
                "title_current": data.get("track_current"),
                "title_total": data.get("track_total"),
            })
        elif data.get("status") == "ripping":
            progress = parse_progress(data.get("progress_file", ""))
            prgv_max = progress["prgv_max"] or 65536
            title_pct = None
            overall_pct = None
            if progress["prgv_current"] is not None:
                title_pct = round(progress["prgv_current"] / prgv_max * 100, 1)
            if progress["prgv_total"] is not None:
                overall_pct = round(progress["prgv_total"] / prgv_max * 100, 1)

            title_total = get_title_total(data.get("log_file", ""))

            start_time = data.get("start_time")
            active.append({
                "node": NODE_NAME,
                "kind": "video",
                "drive": data.get("drive"),
                "title": data.get("title"),
                "start_time": start_time,
                "elapsed_seconds": elapsed_since(start_time),
                "current_op": progress["prgc"],
                "overall_op": progress["prgt"],
                "title_pct": title_pct,
                "overall_pct": overall_pct,
                "title_current": progress["title_current"],
                "title_total": title_total,
            })
        else:
            history.append(dict(data, node=NODE_NAME))

    history.sort(key=lambda x: x.get("start_time", ""), reverse=True)
    history = history[:10]

    for item in history:
        try:
            st = datetime.fromisoformat(item["start_time"])
            et = datetime.fromisoformat(item["end_time"])
            item["duration_seconds"] = int((et - st).total_seconds())
        except Exception:
            item["duration_seconds"] = None

    return {"node": NODE_NAME, "active": active, "history": history, "disk": get_disk_usage(),
                "drives": _drive_list(active)}


# Latest local snapshot, refreshed once a second and shared by the dashboard
# broadcast and the cluster (so the logs are read once per tick, not per peer).
_local = {"node": NODE_NAME, "active": [], "history": [], "disk": None, "drives": []}


_generation = 0  # bumped by refresh_local(), so a slower tick can't overwrite it


def local_state():
    return _local


def refresh_local():
    """Rebuild the snapshot now (after a change the dashboard should show at once)."""
    global _local, _generation
    _generation += 1
    _local = get_status_data()


cluster = Cluster(read_setting, NODE_NAME, read_webport(), local_state, tls=TLS)


def dashboard_data():
    return cluster.payload(_local)


async def _send_all(sockets, data):
    for ws in sockets.copy():
        try:
            await ws.send_json(data)
        except Exception:
            sockets.discard(ws)


async def broadcaster():
    global _local
    while True:
        gen = _generation
        snap = await asyncio.to_thread(get_status_data)
        if gen == _generation:  # else refresh_local() ran meanwhile and is newer
            _local = snap
        if connected:
            await _send_all(connected, dashboard_data())
        if node_watchers:
            await _send_all(node_watchers, _local)
        await asyncio.sleep(1)


# Extra jobs to run alongside the dashboard (async callables), e.g. the drive
# watchers when started by ultimaterip.py.
background = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _local
    _local = get_status_data()
    tasks = [asyncio.create_task(broadcaster())]
    tasks += [asyncio.create_task(job()) for job in background]
    await cluster.start()
    yield
    for t in tasks:
        t.cancel()
    await cluster.stop()


def _make_app():
    # No auto-generated API docs: they'd be an unauthenticated map of the API.
    opts = dict(docs_url=None, redoc_url=None, openapi_url=None)
    if "lifespan" in inspect.signature(FastAPI.__init__).parameters:
        return FastAPI(lifespan=lifespan, **opts)
    # FastAPI < 0.93 (Debian 12 ships 0.92) silently ignores lifespan=, which
    # would leave the drive watchers and live updates not running. Drive the
    # same context manager from the older startup/shutdown events instead.
    running = {}

    async def start():
        running["cm"] = lifespan(None)
        await running["cm"].__aenter__()

    async def stop():
        if "cm" in running:
            await running.pop("cm").__aexit__(None, None, None)

    return FastAPI(on_startup=[start], on_shutdown=[stop], **opts)


app = _make_app()
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    """Static files linked with ?v=<hash> never change, so browsers may keep
    them for good; anything else is revalidated (a cheap 304 when unchanged),
    so an upgrade never leaves a browser with stale styles or scripts."""
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        versioned = "v" in request.query_params and response.status_code in (200, 304)
        response.headers["Cache-Control"] = assets.IMMUTABLE if versioned else assets.REVALIDATE
    return response


def _page(name):
    html = (STATIC_DIR / name).read_text()
    return HTMLResponse(assets.version_refs(html, STATIC_DIR), headers={"Cache-Control": assets.REVALIDATE})
# Cookies are shared by every port on a host, so name the session per port.
app.add_middleware(
    SessionMiddleware,
    secret_key=auth.session_secret(),
    session_cookie=f"ultimaterip_session_{read_webport()}",
    max_age=30 * 24 * 3600,
    same_site="strict",   # other sites can't make the browser eject drives
    https_only=bool(TLS),
)

limiter = auth.LoginLimiter()
LOGIN_FAIL_DELAY = 1  # seconds added to every wrong password


def _client(request):
    return request.client.host if request.client else "?"


def _cluster_token(request_or_ws):
    return request_or_ws.headers.get(TOKEN_HEADER) or request_or_ws.query_params.get("token")


def _peer_authorized(request):
    """Another UltimateRip host forwarding a request with the cluster token."""
    return bool(cluster.token) and token_ok(cluster.token, request.headers.get(TOKEN_HEADER))


def _denied():
    return JSONResponse({"ok": False, "error": "login required", "login": True}, status_code=401)


# ---- pages ------------------------------------------------------------------

@app.get("/", include_in_schema=False)
async def dashboard(request: Request):
    if not auth.can_view(request.session):
        return RedirectResponse("/login", status_code=303)
    return _page("index.html")


@app.get("/login", include_in_schema=False)
async def login_page():
    return _page("login.html")


@app.get("/settings", include_in_schema=False)
async def settings_page(request: Request):
    # Settings include secrets (cluster token, Slack webhook), so they need a
    # real login: with no password yet, /login creates one first.
    if not auth.logged_in(request.session):
        return RedirectResponse("/login?next=/settings", status_code=303)
    return _page("settings.html")


# ---- auth API ---------------------------------------------------------------

@app.get("/api/auth")
async def api_auth(request: Request):
    return {
        "password_set": auth.password_set(),
        "logged_in": auth.logged_in(request.session),
        "public_view": auth.public_view(),
        "can_view": auth.can_view(request.session),
        "can_act": auth.can_act(request.session),
        "node": NODE_NAME,
    }


@app.post("/api/login")
async def api_login(request: Request):
    addr = _client(request)
    if limiter.blocked(addr):
        return JSONResponse({"ok": False, "error": "too many attempts, try again in a few minutes"}, status_code=429)
    body = await request.json()
    password = str(body.get("password", ""))
    if not auth.password_set():
        return JSONResponse({"ok": False, "error": "no password set yet"}, status_code=400)
    ok = await asyncio.to_thread(auth.verify_password, password, auth.password_hash())
    if not ok:
        limiter.failed(addr)
        await asyncio.sleep(LOGIN_FAIL_DELAY)  # slow down guessing
        return JSONResponse({"ok": False, "error": "wrong password"}, status_code=401)
    limiter.succeeded(addr)
    request.session.clear()
    request.session["fp"] = auth.fingerprint()
    return {"ok": True}


@app.post("/api/logout")
async def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.post("/api/password")
async def api_password(request: Request):
    """Set the first password (open until one exists), or change it (needs the
    current one). Changing it logs out every other session."""
    body = await request.json()
    new = str(body.get("new", ""))
    if auth.password_set():
        if not auth.logged_in(request.session):
            return _denied()
        current = str(body.get("current", ""))
        if not await asyncio.to_thread(auth.verify_password, current, auth.password_hash()):
            limiter.failed(_client(request))
            return JSONResponse({"ok": False, "error": "current password is wrong"}, status_code=401)
    try:
        await asyncio.to_thread(auth.set_password, new)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    request.session.clear()
    request.session["fp"] = auth.fingerprint()
    return {"ok": True}


# ---- setup and settings -----------------------------------------------------

@app.get("/api/setup")
async def api_setup(request: Request):
    """Onboarding checklist, installed tools and drives for this host."""
    if not auth.can_act(request.session):
        return _denied()
    checks, caps, drives = await asyncio.to_thread(
        lambda: (hostsetup.checks(), hostsetup.capabilities(), hostsetup.drives()))
    return {"node": NODE_NAME, "checks": checks, "capabilities": caps, "drives": drives,
            "systemd": hostsetup.running_under_systemd()}


@app.get("/api/settings")
async def api_settings(request: Request):
    if not auth.logged_in(request.session):
        return _denied()
    return {"node": NODE_NAME, "fields": hostsetup.settings_view(),
            "local_file": str(config.LOCAL_FILE), "settings_file": str(config.SETTINGS_FILE.resolve())}


@app.post("/api/settings")
async def api_settings_save(request: Request):
    """Body: {"changes": {key: value, or null to go back to settings.cfg}}."""
    if not auth.logged_in(request.session):
        return _denied()
    body = await request.json()
    changes = body.get("changes") or {}
    if not isinstance(changes, dict):
        return JSONResponse({"ok": False, "error": "changes must be an object"}, status_code=400)
    try:
        clean = {k: hostsetup.validate(k, v) for k, v in changes.items()}
        config.update(clean)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except OSError as e:
        return JSONResponse({"ok": False, "error": f"couldn't save: {e}"}, status_code=500)
    restart = [k for k in clean if hostsetup.FIELD_INDEX[k][6].get("restart")]
    return {"ok": True, "restart": restart}


# ---- status -----------------------------------------------------------------

@app.get("/api/status")
async def api_status(request: Request):
    """Everything this dashboard shows (all nodes when clustered)."""
    if not auth.can_view(request.session):
        return _denied()
    return JSONResponse(dashboard_data())


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    if not auth.can_view(websocket.session):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    connected.add(websocket)
    try:
        await websocket.send_json(dashboard_data())
        async for _ in websocket.iter_text():
            pass  # ignore client messages, just keep connection alive
    except WebSocketDisconnect:
        pass
    finally:
        connected.discard(websocket)


# ---- endpoints other dashboards read in cluster=peers mode ------------------
# They only ever return this host's own rips, so peers can't loop. They are
# guarded by clustertoken (when set), not by the login.

@app.get("/api/node")
async def api_node(request: Request):
    if not token_ok(cluster.token, _cluster_token(request)):
        return JSONResponse({"error": "bad cluster token"}, status_code=403)
    return JSONResponse(_local)


@app.websocket("/ws/node")
async def ws_node(websocket: WebSocket):
    if not token_ok(cluster.token, _cluster_token(websocket)):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    node_watchers.add(websocket)
    try:
        await websocket.send_json(_local)
        async for _ in websocket.iter_text():
            pass
    except WebSocketDisconnect:
        pass
    finally:
        node_watchers.discard(websocket)


async def _forward(node, path, body):
    """Hand a request for another host's drives to that host's dashboard."""
    if not cluster.enabled:
        return JSONResponse({"ok": False, "error": f"unknown node {node!r}"}, status_code=404)
    ok, err = await cluster.forward(node, path, body)
    return JSONResponse({"ok": ok, "error": err}, status_code=200 if ok else 502)


@app.post("/api/eject")
async def api_eject(request: Request):
    """Body: {"drive": "/dev/sr0", "node": optional, "action": "eject" (default) or "close"}.
    Works with or without a disc in the drive."""
    if not (auth.can_act(request.session) or _peer_authorized(request)):
        return _denied()
    body = await request.json()
    drive = body.get("drive", "")
    node = body.get("node") or NODE_NAME
    action = body.get("action") or "eject"
    # Only allow /dev/sr*, /dev/dvd*, /dev/cdrom* to prevent injection
    if not re.fullmatch(r"/dev/(sr\d+|dvd\w*|cdrom\w*)", drive):
        return JSONResponse({"ok": False, "error": "Invalid drive path"}, status_code=400)
    if action not in ("eject", "close"):
        return JSONResponse({"ok": False, "error": "action must be eject or close"}, status_code=400)
    if node != NODE_NAME:
        return await _forward(node, "/api/eject", {"drive": drive, "node": node, "action": action})
    if action == "close":
        if await common.close_tray(drive):
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "error": "this drive can't close its tray (slot-loading?)"},
                            status_code=500)
    if await common.eject(drive):
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False, "error": "eject failed"}, status_code=500)


@app.post("/api/drives/layout")
async def api_drive_layout(request: Request):
    """Names and order for one host's drives.
    Body: {"node": optional, "order": [drive ids], "names": {drive id: name}}."""
    if not (auth.can_act(request.session) or _peer_authorized(request)):
        return _denied()
    body = await request.json()
    node = body.get("node") or NODE_NAME
    order, names = body.get("order") or [], body.get("names") or {}
    if node != NODE_NAME:
        return await _forward(node, "/api/drives/layout", {"node": node, "order": order, "names": names})
    try:
        await asyncio.to_thread(driveinfo.save_layout, order, names)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except OSError as e:
        return JSONResponse({"ok": False, "error": f"couldn't save: {e}"}, status_code=500)
    await asyncio.to_thread(refresh_local)  # show it now, not on the next tick
    return {"ok": True}


def serve():
    """Run the dashboard (and any background jobs) until stopped."""
    import uvicorn
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(name)s: %(message)s")
    port = read_webport()
    ssl_args = {}
    if TLS:
        ssl_args = {"ssl_certfile": TLS["cert"], "ssl_keyfile": TLS["key"]}
        kind = "self-signed certificate" if TLS["self_signed"] else TLS["cert"]
        print(f"[INFO] Dashboard running at https://0.0.0.0:{port} ({kind}, sha256 {TLS['fingerprint']})", flush=True)
    else:
        print(f"[INFO] Dashboard running at http://0.0.0.0:{port}", flush=True)
    # all interfaces on purpose: the dashboard is meant to be reached over the LAN
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", **ssl_args)  # noqa: S104


if __name__ == "__main__":
    # Dashboard only (no drive watching), e.g. on a machine that just shows
    # other hosts in cluster mode. ultimaterip.py runs both.
    serve()
