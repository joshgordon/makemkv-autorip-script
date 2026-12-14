// Shared helpers ------------------------------------------------------------

async function loadAuth() {
  try { return await (await fetch('/api/auth')).json(); } catch (e) { return {}; }
}

async function postJSON(url, body) {
  const resp = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {})
  });
  let data = {};
  try { data = await resp.json(); } catch (e) {}
  return { status: resp.status, ok: resp.ok && data.ok !== false, data };
}

// Only follow ?next= to a path on this site (no //evil.example).
function nextPath() {
  const n = new URLSearchParams(location.search).get('next') || '/';
  return /^\/(?![\/\\])/.test(n) ? n : '/';
}

// Login page: log in, or create the first admin password ----------------------

function loginPage() {
  return {
    auth: {},
    password: '',
    confirm: '',
    error: '',
    busy: false,

    async init() {
      this.auth = await loadAuth();
      if (this.auth.password_set && this.auth.logged_in) location.href = nextPath();
    },

    async submit() {
      this.error = '';
      if (!this.auth.password_set && this.password !== this.confirm) {
        this.error = "The passwords don't match.";
        return;
      }
      this.busy = true;
      const r = this.auth.password_set
        ? await postJSON('/api/login', { password: this.password })
        : await postJSON('/api/password', { new: this.password });
      this.busy = false;
      if (r.ok) { location.href = nextPath(); return; }
      this.error = (r.data && r.data.error) || 'Something went wrong.';
      this.password = this.confirm = '';
    },
  };
}

// Dashboard -------------------------------------------------------------------

function dashboard() {
  return {
    active: [],
    history: [],
    disk: null,
    disks: [],
    nodes: [],
    drives: [],
    arranging: null,   // {node: [drive copies]} while names/order are being edited
    arrangeError: '',
    pendingEject: null,
    lastUpdated: '',
    connStatus: 'Connecting...',
    auth: {},

    setupProblems: 0,

    async init() {
      this.auth = await loadAuth();
      this.connect();
      if (this.auth.can_act) this.checkSetup();
    },

    async checkSetup() {
      try {
        const d = await (await fetch('/api/setup')).json();
        // the password has its own banner
        this.setupProblems = d.checks.filter(c => !c.ok && c.level === 'error' && c.id !== 'password').length;
      } catch (e) {}
    },

    async logout() {
      await fetch('/api/logout', { method: 'POST' });
      location.reload();
    },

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
          this.drives = d.drives || [];
          this.lastUpdated = 'Updated: ' + new Date().toLocaleTimeString();
        } catch(e) {}
      };
      ws.onclose = async () => {
        // A refused connection looks like any other drop: check whether we
        // were logged out (or the password changed) before retrying.
        const a = await loadAuth();
        if (a.can_view === false) { location.href = '/login'; return; }
        if (a.can_view) this.auth = a;
        this.connStatus = 'Disconnected \u2014 reconnecting...';
        setTimeout(() => this.connect(), 3000);
      };
      ws.onerror = () => ws.close();
    },

    multi() { return this.nodes.length > 1; },

    // ---- drives panel ----

    shortDev(dev) { return (dev || '').replace(/^\/dev\//, ''); },

    driveLabel(node, dev) {
      const d = this.drives.find(x => x.device === dev && (!node || x.node === node));
      return d && d.name ? d.name + ' (' + this.shortDev(dev) + ')' : (dev || '');
    },

    stateLabel(d) {
      if (d.state === 'ripping') return 'Ripping ' + (d.title || '') + (d.pct != null ? ' \u00b7 ' + d.pct.toFixed(0) + '%' : '');
      return {
        'disc-ok': 'Disc inserted', 'not-ready': 'Reading disc\u2026', 'tray-open': 'Tray open',
        'no-disc': 'Empty', 'gone': 'Unplugged',
      }[d.state] || 'Not responding';
    },

    // Drives grouped by host, this host first; each host's already in its saved order.
    driveGroups() {
      if (this.arranging) {
        return Object.entries(this.arranging).map(([node, drives]) => ({ node, drives, stale: drives.some(d => d.stale) }));
      }
      const groups = [];
      for (const d of this.drives) {
        let g = groups.find(x => x.node === d.node);
        if (!g) { g = { node: d.node, drives: [], stale: false }; groups.push(g); }
        g.drives.push(d);
        g.stale = g.stale || !!d.stale;
      }
      return groups;
    },

    startArrange() {
      const a = {};
      for (const g of this.driveGroups()) a[g.node] = g.drives.map(d => ({ ...d, name: d.name || '' }));
      this.arrangeError = '';
      this.arranging = a;
    },

    move(g, i, step) {
      const list = this.arranging[g.node];
      const [d] = list.splice(i, 1);
      list.splice(i + step, 0, d);
    },

    async saveArrange() {
      this.arrangeError = '';
      for (const [node, drives] of Object.entries(this.arranging)) {
        if (drives.every(d => d.stale)) continue;  // offline host: can't save there
        const r = await postJSON('/api/drives/layout', {
          node,
          order: drives.map(d => d.id),
          names: Object.fromEntries(drives.map(d => [d.id, d.name || ''])),
        });
        if (r.status === 401) { location.href = '/login'; return; }
        if (!r.ok) { this.arrangeError = node + ': ' + ((r.data && r.data.error) || 'could not save'); return; }
      }
      this.arranging = null;
    },

    // Eject (or close an open tray). Only a drive that's ripping asks first.
    trayAction(d, ejectOnly) {
      const target = { node: d.node, drive: d.device };
      if (!ejectOnly && d.state === 'tray-open') return this.sendTray(target, 'close');
      if (d.state === 'ripping') { this.pendingEject = target; return; }
      this.sendTray(target, 'eject');
    },

    async sendTray({ node, drive }, action) {
      try {
        const r = await postJSON('/api/eject', { drive, node, action });
        if (r.status === 401) { location.href = '/login'; return; }
        if (!r.ok) alert((action === 'close' ? 'Close' : 'Eject') + ' failed: ' + ((r.data && r.data.error) || 'unknown error'));
      } catch (e) { console.error('Eject request failed:', e); }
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

// Settings page ---------------------------------------------------------------

function settingsPage() {
  return {
    node: '',
    checks: [],
    capabilities: [],
    drives: [],
    systemd: false,
    fields: [],
    values: {},
    original: {},
    shown: {},
    localFile: '',
    settingsFile: '',
    restartKeys: [],
    savedNote: '',
    saveError: '',
    loadError: '',
    saving: false,
    pw: { current: '', new: '', confirm: '', error: '', done: false },

    async init() {
      await Promise.all([this.loadSettings(), this.loadSetup()]);
      window.addEventListener('beforeunload', e => { if (this.dirtyKeys().length) e.preventDefault(); });
    },

    async loadSetup() {
      const resp = await fetch('/api/setup');
      if (resp.status === 401) { location.href = '/login?next=/settings'; return; }
      const d = await resp.json();
      this.node = d.node; this.checks = d.checks; this.capabilities = d.capabilities;
      this.drives = d.drives; this.systemd = d.systemd;
    },

    async loadSettings() {
      const resp = await fetch('/api/settings');
      if (resp.status === 401) { location.href = '/login?next=/settings'; return; }
      if (!resp.ok) { this.loadError = 'Could not load settings.'; return; }
      const d = await resp.json();
      this.fields = d.fields;
      this.localFile = d.local_file; this.settingsFile = d.settings_file;
      const v = {};
      for (const f of d.fields) {
        // secrets come back empty: typing in the box replaces the saved value
        v[f.key] = f.type === 'secret' ? '' : (f.value === '' && f.source === null) ? f.default : f.value;
      }
      this.shown = {};
      // a value nobody has set shows its default but isn't "changed"
      this.values = { ...v };
      this.original = { ...v };
    },

    sections() { return [...new Set(this.fields.map(f => f.section))]; },
    problems() { return this.checks.filter(c => !c.ok && c.level === 'error').length; },
    sourceLabel(f) { return f.source === 'local' ? 'set here' : f.source === 'file' ? 'settings.cfg' : 'default'; },
    dirtyKeys() { return Object.keys(this.values).filter(k => String(this.values[k] ?? '') !== String(this.original[k] ?? '')); },
    discard() { this.values = { ...this.original }; this.saveError = ''; },
    restartLabel() {
      const labels = this.restartKeys.map(k => (this.fields.find(f => f.key === k) || {}).label || k);
      const list = labels.length === 1 ? labels[0] : labels.slice(0, -1).join(', ') + ' and ' + labels.slice(-1);
      return list + (labels.length === 1 ? ' only takes effect' : ' only take effect');
    },

    async save(changesOverride) {
      this.saveError = ''; this.savedNote = '';
      const changes = changesOverride || Object.fromEntries(this.dirtyKeys().map(k => [k, String(this.values[k] ?? '')]));
      this.saving = true;
      const r = await postJSON('/api/settings', { changes });
      this.saving = false;
      if (r.status === 401) { location.href = '/login?next=/settings'; return; }
      if (!r.ok) { this.saveError = (r.data && r.data.error) || 'Could not save.'; return; }
      this.restartKeys = r.data.restart || [];
      this.savedNote = 'Saved. New rips use these settings.';
      await Promise.all([this.loadSettings(), this.loadSetup()]);
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },

    async reset(f) { await this.save({ [f.key]: null }); },

    async clearSecret(f) {
      if (!confirm('Remove the saved ' + f.label + '?')) return;
      // "" in settings.local.cfg also overrides a value from settings.cfg
      await this.save({ [f.key]: '' });
    },

    async changePassword() {
      this.pw.error = ''; this.pw.done = false;
      if (this.pw.new !== this.pw.confirm) { this.pw.error = "The new passwords don't match."; return; }
      const r = await postJSON('/api/password', { current: this.pw.current, new: this.pw.new });
      if (!r.ok) { this.pw.error = (r.data && r.data.error) || 'Could not change the password.'; return; }
      this.pw = { current: '', new: '', confirm: '', error: '', done: true };
    },

    async copy(text, evt) {
      try { await navigator.clipboard.writeText(text); evt.target.textContent = 'Copied'; }
      catch (e) { evt.target.textContent = 'Select & copy'; }
      setTimeout(() => { evt.target.textContent = 'Copy'; }, 1500);
    },

    async logout() { await fetch('/api/logout', { method: 'POST' }); location.href = '/'; },
  };
}
