#!/usr/bin/env python3
"""MakeMKV AutoRip status dashboard web server."""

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
from fastapi.responses import HTMLResponse, JSONResponse

from cluster import TOKEN_HEADER, Cluster, token_ok

SCRIPT_DIR = Path(__file__).parent
LOGS_DIR = SCRIPT_DIR / "logs"
SETTINGS_FILE = SCRIPT_DIR / "settings.cfg"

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


DASHBOARD_HTML = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>MakeMKV AutoRip Dashboard</title>
<style>
  [x-cloak] { display: none !important; }
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #0d1117; color: #c9d1d9; font-family: 'Segoe UI', system-ui, sans-serif; padding: 24px; min-height: 100vh; }
  h1 { font-size: 1.5rem; font-weight: 600; color: #e6edf3; margin-bottom: 24px; display: flex; align-items: center; gap: 10px; }
  h1 span.dot { width: 10px; height: 10px; border-radius: 50%; background: #3fb950; display: inline-block; animation: pulse 2s infinite; }
  @keyframes pulse { 0%,100%{opacity:1} 50%{opacity:0.4} }
  h2 { font-size: 1rem; color: #8b949e; text-transform: uppercase; letter-spacing: .08em; margin-bottom: 14px; margin-top: 28px; }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; }
  .card { background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 20px; }
  .card-title { font-size: 1.05rem; font-weight: 600; color: #e6edf3; margin-bottom: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card-drive { font-size: 0.8rem; color: #8b949e; margin-bottom: 6px; }
  .title-counter { font-size: 0.82rem; color: #58a6ff; font-weight: 500; margin-bottom: 14px; }
  .progress-label { font-size: 0.78rem; color: #8b949e; margin-bottom: 4px; display: flex; justify-content: space-between; }
  .progress-bar-bg { background: #21262d; border-radius: 4px; height: 8px; margin-bottom: 12px; overflow: hidden; }
  .progress-bar-fill { height: 100%; border-radius: 4px; background: #238636; transition: width 0.5s ease; }
  .progress-bar-fill.overall { background: #1f6feb; }
  .op-label { font-size: 0.82rem; color: #8b949e; margin-top: 4px; }
  .op-value { font-size: 0.88rem; color: #c9d1d9; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .elapsed { font-size: 0.78rem; color: #8b949e; margin-top: 10px; }
  .no-active { color: #8b949e; font-style: italic; padding: 16px 0; }
  table { width: 100%; border-collapse: collapse; font-size: 0.88rem; }
  th { text-align: left; padding: 8px 12px; color: #8b949e; border-bottom: 1px solid #21262d; font-weight: 500; }
  td { padding: 10px 12px; border-bottom: 1px solid #21262d; }
  tr:last-child td { border-bottom: none; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.75rem; font-weight: 600; }
  .badge.complete { background: #1a4731; color: #3fb950; }
  .badge.incomplete { background: #3d2e00; color: #d29922; }
  .badge.failed { background: #3d1a1a; color: #f85149; }
  #footer { font-size: 0.75rem; color: #484f58; margin-top: 24px; display: flex; gap: 16px; }
  #conn-status { color: #f0883e; }
  .disk-bar { margin-bottom: 24px; }
  .disk-info { display: flex; justify-content: space-between; font-size: 0.82rem; color: #8b949e; margin-bottom: 6px; }
  .disk-info .disk-path { color: #c9d1d9; }
  .disk-bar-bg { background: #21262d; border-radius: 4px; height: 10px; overflow: hidden; }
  .disk-bar-fill { height: 100%; border-radius: 4px; background: #238636; transition: width 0.5s ease; }
  .disk-bar-fill.warn { background: #d29922; }
  .disk-bar-fill.danger { background: #f85149; }
  .card-header { display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 4px; }
  .card-header .card-title { margin-bottom: 0; flex: 1; min-width: 0; }
  .btn-eject { background: #21262d; border: 1px solid #30363d; color: #8b949e; font-size: 0.75rem; font-weight: 600; padding: 4px 10px; border-radius: 6px; cursor: pointer; white-space: nowrap; margin-left: 10px; flex-shrink: 0; transition: background 0.15s, color 0.15s, border-color 0.15s; }
  .btn-eject:hover { background: #3d1a1a; border-color: #f85149; color: #f85149; }
  .modal-overlay { display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.6); z-index: 100; align-items: center; justify-content: center; }
  .modal-overlay.active { display: flex; }
  .modal { background: #161b22; border: 1px solid #30363d; border-radius: 12px; padding: 28px 28px 24px; max-width: 380px; width: 90%; }
  .modal h3 { font-size: 1rem; font-weight: 600; color: #e6edf3; margin-bottom: 8px; }
  .modal p { font-size: 0.88rem; color: #8b949e; margin-bottom: 20px; line-height: 1.5; }
  .modal-drive { color: #c9d1d9; font-family: monospace; }
  .modal-actions { display: flex; gap: 10px; justify-content: flex-end; }
  .btn-cancel { background: #21262d; border: 1px solid #30363d; color: #c9d1d9; font-size: 0.85rem; font-weight: 600; padding: 7px 16px; border-radius: 6px; cursor: pointer; }
  .btn-cancel:hover { background: #30363d; }
  .btn-confirm-eject { background: #3d1a1a; border: 1px solid #f85149; color: #f85149; font-size: 0.85rem; font-weight: 600; padding: 7px 16px; border-radius: 6px; cursor: pointer; }
  .btn-confirm-eject:hover { background: #f85149; color: #fff; }
  .nodes { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 20px; }
  .node-chip { display: inline-flex; align-items: center; gap: 6px; background: #161b22; border: 1px solid #30363d; border-radius: 14px; padding: 3px 12px; font-size: 0.8rem; color: #c9d1d9; }
  .node-chip .ndot { width: 8px; height: 8px; border-radius: 50%; background: #3fb950; }
  .node-chip.offline { color: #8b949e; }
  .node-chip.offline .ndot { background: #f85149; }
  .node-chip .nself { color: #8b949e; font-size: 0.72rem; }
  .card.stale { opacity: 0.55; }
  .stale-note { font-size: 0.78rem; color: #f85149; margin-bottom: 8px; }
  .node-name { color: #58a6ff; }
</style>
<script defer src="https://cdn.jsdelivr.net/npm/alpinejs@3/dist/cdn.min.js"></script>
</head>
<body x-data="dashboard()" x-cloak>
<h1><span class="dot"></span> MakeMKV AutoRip Dashboard</h1>

<div class="nodes" x-show="multi()">
  <template x-for="n in nodes" :key="n.name">
    <span class="node-chip" :class="{ offline: !n.online }" :title="n.online ? 'online' : 'no updates for ' + fmtDur(n.age)">
      <span class="ndot"></span><span x-text="n.name"></span><span class="nself" x-show="n.self">(this host)</span>
    </span>
  </template>
</div>

<template x-for="d in disks" :key="(d.nodes || []).join(',') + d.path">
  <div class="disk-bar">
    <div class="disk-info">
      <span class="disk-path"><span class="node-name" x-show="multi()" x-text="(d.nodes || []).join(', ') + ': '"></span><span x-text="d.path"></span></span>
      <span x-text="diskSummary(d)"></span>
    </div>
    <div class="disk-bar-bg">
      <div class="disk-bar-fill" :class="diskClass(d)" :style="'width:' + Math.min(100, d.pct_used) + '%'"></div>
    </div>
  </div>
</template>

<h2>Active Rips</h2>
<div x-show="active.length === 0" class="no-active">No active rips.</div>
<div class="cards" x-show="active.length > 0">
  <template x-for="r in active" :key="(r.node || '') + '|' + r.drive">
    <div class="card" :class="{ stale: r.stale }">
      <div class="card-header">
        <div class="card-title" x-text="r.title || 'Unknown'"></div>
        <button class="btn-eject" x-show="r.drive && !r.stale" @click="pendingEject = { node: r.node, drive: r.drive }">Eject</button>
      </div>
      <div class="card-drive"><span class="node-name" x-show="multi()" x-text="r.node + ' \u00b7 '"></span><span x-text="(r.drive || '') + (r.subtitle ? ' \u00b7 ' + r.subtitle : '')"></span></div>
      <div class="stale-note" x-show="r.stale">Host offline &mdash; last known state</div>
      <div class="title-counter" x-show="r.title_current != null" x-text="titleCounter(r)"></div>
      <template x-if="r.kind !== 'data'">
        <div>
          <div class="progress-label"><span x-text="r.kind === 'audio' ? 'Track progress' : 'Title progress'"></span><span x-text="fmtPct(r.title_pct)"></span></div>
          <div class="progress-bar-bg"><div class="progress-bar-fill" :style="'width:' + clamp(r.title_pct) + '%'"></div></div>
        </div>
      </template>
      <div class="progress-label"><span>Overall progress</span><span x-text="fmtPct(r.overall_pct)"></span></div>
      <div class="progress-bar-bg"><div class="progress-bar-fill overall" :style="'width:' + clamp(r.overall_pct) + '%'"></div></div>
      <template x-if="r.current_op">
        <div><div class="op-label">Current operation</div><div class="op-value" x-text="r.current_op"></div></div>
      </template>
      <template x-if="r.overall_op">
        <div><div class="op-label">Overall</div><div class="op-value" x-text="r.overall_op"></div></div>
      </template>
      <div class="elapsed" x-text="'Elapsed: ' + fmtDur(r.elapsed_seconds)"></div>
    </div>
  </template>
</div>

<h2>Recent Completions</h2>
<div x-show="history.length === 0" class="no-active">No completed rips yet.</div>
<table x-show="history.length > 0">
  <thead><tr><th>Title</th><th x-show="multi()">Host</th><th>Drive</th><th>Started</th><th>Duration</th><th>Status</th></tr></thead>
  <tbody>
    <template x-for="r in history" :key="(r.node || '') + '|' + r.start_time + '|' + r.drive">
      <tr>
        <td x-text="r.title || '\u2014'"></td>
        <td x-show="multi()" x-text="r.node || '\u2014'"></td>
        <td x-text="r.drive || '\u2014'"></td>
        <td x-text="fmtTime(r.start_time)"></td>
        <td x-text="fmtDur(r.duration_seconds)"></td>
        <td>
          <span class="badge complete" x-show="r.status === 'complete'">Complete</span>
          <span class="badge incomplete" x-show="r.status === 'incomplete'">Incomplete</span>
          <span class="badge failed" x-show="r.status !== 'complete' && r.status !== 'incomplete'">Failed</span>
        </td>
      </tr>
    </template>
  </tbody>
</table>

<div id="footer">
  <span x-text="lastUpdated"></span>
  <span id="conn-status" x-text="connStatus"></span>
</div>

<div class="modal-overlay" :class="{ active: pendingEject }" @click.self="pendingEject = null">
  <div class="modal">
    <h3>Eject Drive?</h3>
    <p>Are you sure you want to eject <span class="modal-drive" x-text="pendingEject ? pendingEject.drive : ''"></span><template x-if="pendingEject && multi()"><span> on <span class="modal-drive" x-text="pendingEject.node"></span></span></template>?</p>
    <div class="modal-actions">
      <button class="btn-cancel" @click="pendingEject = null">Cancel</button>
      <button class="btn-confirm-eject" @click="doEject()">Eject</button>
    </div>
  </div>
</div>

<script>
function dashboard() {
  return {
    active: [],
    history: [],
    disk: null,
    disks: [],
    nodes: [],
    pendingEject: null,
    lastUpdated: '',
    connStatus: 'Connecting...',

    init() { this.connect(); },

    connect() {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(proto + '//' + location.host + '/ws');
      ws.onopen = () => { this.connStatus = ''; };
      ws.onmessage = evt => {
        try {
          const d = JSON.parse(evt.data);
          this.active = d.active || [];
          this.history = d.history || [];
          this.disk = d.disk || null;
          this.disks = d.disks || (d.disk ? [d.disk] : []);
          this.nodes = d.nodes || [];
          this.lastUpdated = 'Updated: ' + new Date().toLocaleTimeString();
        } catch(e) {}
      };
      ws.onclose = () => {
        this.connStatus = 'Disconnected \u2014 reconnecting...';
        setTimeout(() => this.connect(), 3000);
      };
      ws.onerror = () => ws.close();
    },

    multi() { return this.nodes.length > 1; },

    async doEject() {
      const { node, drive } = this.pendingEject;
      this.pendingEject = null;
      try {
        const resp = await fetch('/api/eject', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ drive, node })
        });
        const data = await resp.json();
        if (!data.ok) console.error('Eject failed:', data.error);
      } catch(e) { console.error('Eject request failed:', e); }
    },

    fmtBytes(b) {
      if (b == null) return '\u2014';
      const units = ['B', 'KB', 'MB', 'GB', 'TB'];
      let i = 0;
      while (b >= 1024 && i < units.length - 1) { b /= 1024; i++; }
      return b.toFixed(1) + '\u00a0' + units[i];
    },
    fmtDur(s) {
      if (s == null) return '\u2014';
      const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
      if (h > 0) return h + 'h ' + m + 'm';
      if (m > 0) return m + 'm ' + sec + 's';
      return sec + 's';
    },
    fmtPct(v) { return v != null ? v.toFixed(1) + '%' : '\u2014'; },
    fmtTime(iso) {
      if (!iso) return '\u2014';
      try { return new Date(iso).toLocaleString(); } catch(e) { return iso; }
    },
    clamp(v) { return v != null ? Math.min(100, Math.max(0, v)) : 0; },
    titleCounter(r) {
      return (r.kind === 'audio' ? 'Track ' : 'Title ') + r.title_current + (r.title_total != null ? ' of ' + r.title_total : '');
    },
    diskClass(d) {
      if (!d) return '';
      return d.pct_used >= 90 ? 'danger' : d.pct_used >= 75 ? 'warn' : '';
    },
    diskSummary(d) {
      if (!d) return '';
      return this.fmtBytes(d.used) + ' used of ' + this.fmtBytes(d.total) + ' \u2014 ' + this.fmtBytes(d.free) + ' free (' + d.pct_used + '% used)';
    },
  };
}
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    return DASHBOARD_HTML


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
