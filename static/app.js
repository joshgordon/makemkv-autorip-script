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
