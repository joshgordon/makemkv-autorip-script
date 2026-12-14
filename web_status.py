#!/usr/bin/env python3
"""UltimateRip status dashboard web server."""

import asyncio
import json
import logging
import re
import shutil
import socket
import subprocess
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from cluster import TOKEN_HEADER, Cluster, token_ok

SCRIPT_DIR = Path(__file__).parent
LOGS_DIR = SCRIPT_DIR / "logs"
SETTINGS_FILE = SCRIPT_DIR / "settings.cfg"
STATIC_DIR = SCRIPT_DIR / "static"

connected: set[WebSocket] = set()
node_watchers: set[WebSocket] = set()


def read_setting(key):
    # Match the key exactly, so e.g. "cluster" doesn't pick up "clusterpeers".
    pattern = re.compile(rf"^{re.escape(key)}\s*=")
    try:
        for line in SETTINGS_FILE.read_text().splitlines():
            if pattern.match(line):
                val = line.split("=", 1)[1].split("#")[0].strip().strip('"')
                return val
    except Exception:
        pass
    return None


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


def get_status_data():
    """Snapshot of the rips on this host only."""
    active = []
    history = []

    if not LOGS_DIR.exists():
        return {"node": NODE_NAME, "active": active, "history": history, "disk": get_disk_usage()}

    for f in LOGS_DIR.glob("status_*.json"):
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue

        if data.get("status") == "ripping" and data.get("kind") in ("audio", "data"):
            # audiorip.sh / datarip.sh write their progress straight into the status file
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

    return {"node": NODE_NAME, "active": active, "history": history, "disk": get_disk_usage()}


# Latest local snapshot, refreshed once a second and shared by the dashboard
# broadcast and the cluster (so the logs are read once per tick, not per peer).
_local = {"node": NODE_NAME, "active": [], "history": [], "disk": None}


def local_state():
    return _local


cluster = Cluster(read_setting, NODE_NAME, read_webport(), local_state)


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
        _local = await asyncio.to_thread(get_status_data)
        if connected:
            await _send_all(connected, dashboard_data())
        if node_watchers:
            await _send_all(node_watchers, _local)
        await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _local
    _local = get_status_data()
    task = asyncio.create_task(broadcaster())
    await cluster.start()
    yield
    task.cancel()
    await cluster.stop()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")




@app.get("/", include_in_schema=False)
async def dashboard():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
async def api_status():
    """Everything this dashboard shows (all nodes when clustered)."""
    return JSONResponse(dashboard_data())


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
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
# They only ever return this host's own rips, so peers can't loop.

def _cluster_token(request_or_ws):
    return request_or_ws.headers.get(TOKEN_HEADER) or request_or_ws.query_params.get("token")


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


@app.post("/api/eject")
async def api_eject(request: Request):
    body = await request.json()
    drive = body.get("drive", "")
    node = body.get("node") or NODE_NAME
    # Only allow /dev/sr*, /dev/dvd*, /dev/cdrom* to prevent injection
    if not re.fullmatch(r"/dev/(sr\d+|dvd\w*|cdrom\w*)", drive):
        return JSONResponse({"ok": False, "error": "Invalid drive path"}, status_code=400)
    if node != NODE_NAME:
        # The drive is on another host: hand the request to that host's dashboard.
        if not cluster.enabled:
            return JSONResponse({"ok": False, "error": f"unknown node {node!r}"}, status_code=404)
        ok, err = await cluster.forward_eject(node, drive)
        return JSONResponse({"ok": ok, "error": err}, status_code=200 if ok else 502)
    try:
        subprocess.run(["eject", drive], check=True, timeout=10)
        return JSONResponse({"ok": True})
    except subprocess.CalledProcessError as e:
        return JSONResponse({"ok": False, "error": f"eject failed: {e}"}, status_code=500)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)


if __name__ == "__main__":
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(name)s: %(message)s")
    port = read_webport()
    print(f"[INFO] Dashboard running at http://0.0.0.0:{port}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
