// A pretend UltimateRip server for the dashboard demo on the website.
//
// The demo page is the real dashboard (static/index.html + app.js), unchanged.
// This script loads first and stands in for the server: it replaces
// WebSocket and fetch for the dashboard's few endpoints, and runs a small
// simulation of two ripping stations. Nothing leaves the browser.
(function () {
  'use strict';

  const now = () => Date.now() / 1000;
  const iso = (secsAgo) => new Date(Date.now() - secsAgo * 1000).toISOString();
  const GB = 1024 ** 3;

  // ---- the simulated world ----------------------------------------------

  const nodes = ['basement', 'office'];
  const drives = [
    { node: 'basement', device: '/dev/sr0', id: 'serial:DEMO0', model: 'HL-DT-ST BD-RE WH16NS60', name: 'Top', position: 0 },
    { node: 'basement', device: '/dev/sr1', id: 'serial:DEMO1', model: 'HL-DT-ST BD-RE WH16NS60', name: 'Middle', position: 1 },
    { node: 'basement', device: '/dev/sr2', id: 'serial:DEMO2', model: 'PIONEER BD-RW BDR-XD07', name: 'Bottom', position: 2 },
    { node: 'office', device: '/dev/sr0', id: 'serial:DEMO3', model: 'ASUS BW-16D1HT', name: 'Desk', position: 0 },
    { node: 'office', device: '/dev/sr1', id: 'serial:DEMO4', model: 'LG WH16NS40', name: null, position: 1 },
  ];
  drives.forEach(d => { d.state = 'no-disc'; });

  // Discs waiting to be "inserted", in order. kind: video | audio | data.
  const queue = [
    { kind: 'video', title: 'THE_GREAT_RACE', titles: 6, minutes: 14 },
    { kind: 'audio', title: 'Various Artists - Road Trip Mix', subtitle: 'Audio CD', titles: 14, minutes: 6 },
    { kind: 'video', title: 'NATURE_DOCS_S2_D1', titles: 4, minutes: 12 },
    { kind: 'data', title: 'FAMILY_PHOTOS_2009', subtitle: 'Data DVD → ISO (ddrescue)', minutes: 5 },
    { kind: 'video', title: 'SPACE_ODYSSEY_4K', titles: 3, minutes: 16 },
    { kind: 'video', title: 'COOKING_SHOW_S1_D3', titles: 5, minutes: 11 },
  ];
  let next = 0;
  const rips = new Map();   // "node|device" -> rip
  const history = [
    { node: 'office', drive: '/dev/sr0', title: 'MOUNTAIN_FILM', start_time: iso(5400), duration_seconds: 1620, status: 'complete' },
    { node: 'basement', drive: '/dev/sr2', title: 'Classic Jazz Vol. 2', start_time: iso(7200), duration_seconds: 840, status: 'complete' },
    { node: 'basement', drive: '/dev/sr1', title: 'SCRATCHED_DISC', start_time: iso(9000), duration_seconds: 420, status: 'incomplete' },
    { node: 'office', drive: '/dev/sr1', title: 'HOME_MOVIES_1998', start_time: iso(12000), duration_seconds: 900, status: 'complete' },
  ];
  const key = (node, device) => node + '|' + device;
  const disk = { path: '/srv/rips', total: 8 * 1024 * GB, used: 5.1 * 1024 * GB };

  // Demo time runs 20x faster than real time so things visibly happen.
  const SPEED = 20;

  function start(d, disc, alreadySecs) {
    d.state = 'ripping';
    rips.set(key(d.node, d.device), {
      ...disc, node: d.node, drive: d.device,
      started: now() - (alreadySecs || 0) / SPEED, duration: disc.minutes * 60,
    });
  }

  function insertNext(d) {
    start(d, queue[next % queue.length], 0);
    next++;
  }

  // Start a few rips part-way through so the first look isn't empty.
  start(drives[0], queue[next++], 300);
  start(drives[2], queue[next++], 120);
  start(drives[3], queue[next++], 500);
  drives[4].state = 'tray-open';

  function finish(r, status) {
    history.unshift({ node: r.node, drive: r.drive, title: r.title, start_time: iso((now() - r.started) * SPEED),
                      duration_seconds: Math.round((now() - r.started) * SPEED), status });
    history.length = Math.min(history.length, 10);
    rips.delete(key(r.node, r.drive));
    disk.used = Math.min(disk.total * 0.97, disk.used + (r.kind === 'video' ? 30 : 0.5) * GB);
  }

  function tick() {
    const t = now();
    for (const r of [...rips.values()]) {
      const elapsed = (t - r.started) * SPEED;
      if (elapsed >= r.duration) {
        finish(r, 'complete');
        const d = drives.find(x => x.node === r.node && x.device === r.drive);
        d.state = 'tray-open';            // the real thing ejects when done
        d.idleSince = t;
      }
    }
    // Someone wanders by and swaps discs now and then.
    for (const d of drives) {
      if (d.state === 'tray-open' && d.idleSince && t - d.idleSince > 6) { d.state = 'not-ready'; d.idleSince = t; }
      else if (d.state === 'not-ready' && t - d.idleSince > 2) { d.idleSince = null; insertNext(d); }
    }
  }

  function activeView(r) {
    const elapsed = Math.round((now() - r.started) * SPEED);
    const frac = Math.min(0.999, elapsed / r.duration);
    const base = { node: r.node, kind: r.kind, drive: r.drive, title: r.title, subtitle: r.subtitle,
                   start_time: iso(elapsed), elapsed_seconds: elapsed, overall_pct: +(frac * 100).toFixed(1) };
    if (r.kind === 'data') {
      const size = 4.3;
      return { ...base, current_op: `Copied ${(frac * size).toFixed(1)} GB of ${size} GB` };
    }
    const n = r.titles;
    const cur = Math.min(n, Math.floor(frac * n) + 1);
    const inTitle = (frac * n) % 1;
    return { ...base,
      title_current: cur, title_total: n, title_pct: +(inTitle * 100).toFixed(1),
      current_op: r.kind === 'audio' ? `Ripping track ${cur}` : 'Saving to MKV file',
      overall_op: r.kind === 'audio' ? 'Ripping and encoding to FLAC' : 'Saving all titles to MKV files' };
  }

  function status() {
    tick();
    const active = [...rips.values()].map(activeView);
    const byKey = new Map(active.map(a => [key(a.node, a.drive), a]));
    const drivesOut = nodes.flatMap(n => drives.filter(d => d.node === n)
      .sort((a, b) => a.position - b.position)
      .map(d => {
        const a = byKey.get(key(d.node, d.device));
        return { node: d.node, device: d.device, id: d.id, model: d.model, name: d.name, position: d.position,
                 state: d.state, title: a ? a.title : null, pct: a ? a.overall_pct : null };
      }));
    const pct = Math.round(disk.used / disk.total * 100);
    const diskOut = { path: disk.path, total: disk.total, used: disk.used, free: disk.total - disk.used, pct_used: pct };
    return {
      node: nodes[0], cluster: true,
      nodes: nodes.map((n, i) => ({ name: n, online: true, self: i === 0, age: 0 })),
      active, history: history.slice(),
      disk: diskOut, disks: [{ ...diskOut, nodes: nodes.slice() }],
      drives: drivesOut,
    };
  }

  // ---- what the dashboard talks to ----------------------------------------

  class DemoSocket {
    constructor() {
      this.readyState = 0;
      setTimeout(() => {
        this.readyState = 1;
        if (this.onopen) this.onopen();
        this._send();
        this._timer = setInterval(() => this._send(), 1000);
      }, 50);
    }
    _send() { if (this.onmessage) this.onmessage({ data: JSON.stringify(status()) }); }
    send() {}
    close() { clearInterval(this._timer); }
  }
  window.WebSocket = DemoSocket;

  const json = (body, code) => Promise.resolve(new Response(JSON.stringify(body),
    { status: code || 200, headers: { 'Content-Type': 'application/json' } }));

  function eject({ node, drive, action }) {
    const d = drives.find(x => x.node === node && x.device === drive);
    if (!d) return json({ ok: false, error: 'unknown drive' }, 404);
    if (action === 'close') {
      d.state = 'not-ready'; d.idleSince = now();   // closing a tray "inserts" the next disc
    } else {
      const r = rips.get(key(node, drive));
      if (r) finish(r, 'incomplete');
      d.state = 'tray-open'; d.idleSince = null;     // stays open until you close it
    }
    return json({ ok: true });
  }

  function layout({ node, order, names }) {
    (order || []).forEach((id, i) => { const d = drives.find(x => x.node === node && x.id === id); if (d) d.position = i; });
    Object.entries(names || {}).forEach(([id, name]) => {
      const d = drives.find(x => x.node === node && x.id === id);
      if (d) d.name = (name || '').trim().slice(0, 40) || null;
    });
    return json({ ok: true });
  }

  const realFetch = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    const path = typeof url === 'string' ? url : url.url;
    const body = opts && opts.body ? JSON.parse(opts.body) : {};
    switch (path) {
      case '/api/auth': return json({ password_set: true, logged_in: true, can_view: true, can_act: true });
      case '/api/setup': return json({ checks: [] });
      case '/api/eject': return eject(body);
      case '/api/drives/layout': return layout(body);
      default: return realFetch(url, opts);
    }
  };
})();
