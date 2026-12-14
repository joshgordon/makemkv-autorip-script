"""Opt-in multi-host support for web_status.py.

Every host runs its own web_status.py, which builds a snapshot of the rips on
*that* host (its "local state"). This module shares those snapshots between
hosts so any dashboard can show every ripping station.

Modes (``cluster=`` in settings.cfg):

  off    Single host. Nothing in this module talks to the network.
  peers  Static list. This dashboard opens a WebSocket to ``/ws/node`` on each
         host in ``clusterpeers`` and merges what they push. Peers only ever
         send their *own* state, so a full mesh, a hub-and-spoke layout or a
         drive-less "dashboard only" host all work without loops.
  zmq    Discovery + gossip. Each host publishes its state on a ZeroMQ PUB
         socket, finds other hosts with UDP broadcast beacons (and/or the
         ``clusterpeers`` seeds) and subscribes to them. Messages carry the
         endpoints of the peers each host can see, so hosts that can't hear
         each other's beacons (different subnets) still find each other
         through a common seed.

Only the standard library is imported at module level; ``websockets`` and
``pyzmq`` are imported when their mode starts.
"""

import asyncio
import hashlib
import hmac
import http.client
import json
import logging
import socket
import ssl
import time
import urllib.parse
import uuid
from datetime import datetime

log = logging.getLogger("ultimaterip.cluster")

STALE_AFTER = 10      # seconds without an update before a node is shown offline
FORGET_AFTER = 300    # seconds before an offline node is dropped entirely
PUBLISH_EVERY = 1.0   # seconds between state publications (zmq mode)
BEACON_EVERY = 2.0    # seconds between discovery beacons (zmq mode)
RETRY_EVERY = 3.0     # seconds between reconnect attempts (peers mode)
HISTORY_SINGLE = 10   # completions shown on a single-host dashboard (as before)
HISTORY_CLUSTER = 20  # completions shown when several hosts are merged

TOPIC_PREFIX = b"mkv1/"
# Wire-protocol id, deliberately unchanged by the rename to UltimateRip so
# hosts on old and new versions still find each other.
BEACON_SVC = "makemkv-autorip"
TOKEN_HEADER = "X-Cluster-Token"  # noqa: S105 - a header name, not a secret


# --------------------------------------------------------------------------
# helpers

def guess_ip():
    """Best guess at this host's LAN address (no packets are actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return socket.gethostname()
    finally:
        s.close()


def parse_hostport(entry, default_port):
    """'host', 'host:port' or 'http://host:port' -> (host, port)."""
    entry = entry.strip()
    for prefix in ("http://", "https://", "ws://", "wss://", "tcp://"):
        if entry.startswith(prefix):
            entry = entry[len(prefix):]
    entry = entry.rstrip("/")
    if entry.startswith("["):  # [ipv6]:port
        host, _, rest = entry[1:].partition("]")
        port = rest.lstrip(":")
    elif entry.count(":") == 1:
        host, port = entry.split(":")
    else:
        host, port = entry, ""
    return host, int(port) if port.isdigit() else default_port


def parse_peer(entry, default_port, default_scheme):
    """'host[:port]' or 'http(s)://host[:port]' -> (scheme, host, port)."""
    scheme = default_scheme
    low = entry.strip().lower()
    if low.startswith(("https://", "wss://")):
        scheme = "https"
    elif low.startswith(("http://", "ws://")):
        scheme = "http"
    host, port = parse_hostport(entry, default_port)
    return scheme, host, port


def client_ssl_context(verify=True):
    """For connections to other hosts. verify=False encrypts but doesn't
    check who's on the other end (self-signed certificates)."""
    ctx = ssl.create_default_context()
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def http_request(method, url, body=None, headers=None, pin=None, verify=True, timeout=15):
    """Blocking HTTP(S) request -> (status, body bytes).

    pin: sha256 of the server certificate, learned over the encrypted, signed
    ZeroMQ channel. When given, the certificate is checked against it instead
    of against CAs, so self-signed certificates are safe to use."""
    u = urllib.parse.urlsplit(url)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    if u.scheme == "https":
        ctx = client_ssl_context(verify=verify and not pin)
        conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout, context=ctx)
    else:
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        conn.connect()
        if pin and u.scheme == "https":
            der = conn.sock.getpeercert(binary_form=True)
            if not der or hashlib.sha256(der).hexdigest() != pin:
                raise ssl.SSLError(f"certificate of {u.hostname} doesn't match the one it announced")
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def curve_keys(token):
    """CURVE keypair (z85) derived from the cluster token: every host with the
    token gets the same keys, so no key files need handing out. The server key
    is also the only client key the ZAP handler accepts."""
    import zmq
    from zmq.utils import z85
    seed = hashlib.sha256(b"ultimaterip-curve-v1:" + token.encode()).digest()
    secret = z85.encode(seed)
    return zmq.curve_public(secret), secret


def split_list(value):
    return [p.strip() for p in (value or "").replace(";", ",").replace(" ", ",").split(",") if p.strip()]


def _ts(iso):
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0.0


def sign(token, body):
    if not token:
        return b""
    return hmac.new(token.encode(), body, hashlib.sha256).hexdigest().encode()


def verify(token, body, sig):
    if not token:
        return True
    return hmac.compare_digest(sign(token, body), sig or b"")


def token_ok(token, presented):
    """Check a token presented over HTTP/WebSocket (no-op when none is configured)."""
    if not token:
        return True
    return hmac.compare_digest(token.encode(), (presented or "").encode())


# --------------------------------------------------------------------------
# peer state

class PeerStore:
    """Latest snapshot received from each other node, keyed by node name."""

    def __init__(self, self_name):
        self.self_name = self_name
        self.nodes = {}

    def update(self, state, web=None, endpoint=None, instance=None, pin=None):
        name = state.get("node")
        if not name:
            return
        if name == self.self_name:
            if instance is None:  # peers mode: someone listed us as our own peer
                return
            log.warning("another host is also using node name %r; set nodename= on one of them", name)
            return
        prev = self.nodes.get(name)
        if prev and instance and prev.get("instance") not in (None, instance) \
                and time.monotonic() - prev["seen"] < STALE_AFTER:
            log.warning("two hosts are using node name %r; set nodename= on one of them", name)
        self.nodes[name] = {
            "state": state,
            "seen": time.monotonic(),
            "web": web or (prev or {}).get("web"),
            "endpoint": endpoint or (prev or {}).get("endpoint"),
            "instance": instance,
            "pin": pin,
        }

    def prune(self):
        now = time.monotonic()
        gone = [n for n, e in self.nodes.items() if now - e["seen"] > FORGET_AFTER]
        for n in gone:
            del self.nodes[n]
        return gone

    def entries(self):
        now = time.monotonic()
        for name, e in sorted(self.nodes.items()):
            age = now - e["seen"]
            yield name, e, age < STALE_AFTER, age

    def web_url(self, name):
        e = self.nodes.get(name)
        return e["web"] if e else None

    def pin(self, name):
        e = self.nodes.get(name)
        return e.get("pin") if e else None

    def online_endpoints(self):
        now = time.monotonic()
        return sorted({e["endpoint"] for e in self.nodes.values()
                       if e.get("endpoint") and now - e["seen"] < STALE_AFTER})


def merge(self_name, local, store, clustered):
    """Combine the local snapshot with every peer's into one dashboard payload.

    Keeps the original keys (active, history, disk) so existing /api/status
    consumers keep working, and adds node, cluster, nodes and disks.
    """
    nodes = [{"name": self_name, "online": True, "self": True, "age": 0}]
    active = list(local.get("active", []))
    history = list(local.get("history", []))
    drives = [dict(d, node=self_name) for d in local.get("drives", [])]
    disks = {}

    def add_disk(disk, node):
        if not disk:
            return
        # Hosts writing to the same NAS share report identical totals: show it once.
        key = (disk.get("path"), disk.get("total"))
        if key in disks:
            disks[key]["nodes"].append(node)
        else:
            disks[key] = dict(disk, nodes=[node])

    add_disk(local.get("disk"), self_name)

    if store is not None:
        for name, entry, online, age in store.entries():
            st = entry["state"]
            nodes.append({"name": name, "online": online, "self": False, "age": int(age)})
            for rip in st.get("active", []):
                item = dict(rip, node=name)
                if online and item.get("elapsed_seconds") is not None:
                    item["elapsed_seconds"] += int(age)
                if not online:
                    item["stale"] = True
                active.append(item)
            history.extend(dict(h, node=name) for h in st.get("history", []))
            drives.extend(dict(d, node=name, stale=not online) for d in st.get("drives", []))
            add_disk(st.get("disk"), name)

    active.sort(key=lambda a: (a.get("node") != self_name, a.get("node") or "", a.get("drive") or ""))
    history.sort(key=lambda h: _ts(h.get("start_time")), reverse=True)
    history = history[:HISTORY_CLUSTER if len(nodes) > 1 else HISTORY_SINGLE]

    return {
        "node": self_name,
        "cluster": clustered,
        "nodes": nodes,
        "active": active,
        "history": history,
        "disk": local.get("disk"),
        "disks": list(disks.values()),
        "drives": drives,  # this host first, each host's in its saved order
    }


# --------------------------------------------------------------------------
# cluster

class Cluster:
    """Shares local state with other hosts. ``mode`` is off, peers or zmq."""

    def __init__(self, settings, node_name, web_port, local_state, tls=None):
        """settings: callable(key) -> str|None; local_state: callable() -> dict;
        tls: this dashboard's TLS setup (tlsutil.setup()) or None."""
        self.node = node_name
        self.web_port = web_port
        self.tls = tls
        self.scheme = "https" if tls else "http"
        def flag(key, default):
            return (settings(key) or default).lower() not in ("false", "no", "0", "off")
        self.tls_verify = flag("clustertlsverify", "true")
        self.encrypt = flag("clusterencrypt", "true")
        self.local_state = local_state
        mode = (settings("cluster") or "off").strip().lower()
        if mode in ("", "false", "no", "0", "none"):
            mode = "off"
        if mode not in ("off", "peers", "zmq"):
            log.error("unknown cluster=%r (expected off, peers or zmq); running single-host", mode)
            mode = "off"
        self.mode = mode
        self.token = settings("clustertoken") or ""
        self.peers = split_list(settings("clusterpeers"))
        self.name = settings("clustername") or "default"
        self.zmq_port = int(settings("clusterport") or 5556)
        self.beacon_port = int(settings("clusterbeaconport") or 5670)
        self.discovery = (settings("clusterdiscovery") or "true").lower() not in ("false", "no", "0", "off")
        self.broadcast = settings("clusterbroadcast") or "255.255.255.255"
        self.advertise = settings("clusteradvertise") or guess_ip()
        self.instance = uuid.uuid4().hex
        self.store = PeerStore(node_name) if mode != "off" else None
        self._tasks = []
        self._connected = set()
        self._sub = None
        self.own_endpoint = None

    @property
    def enabled(self):
        return self.mode != "off"

    def payload(self, local):
        return merge(self.node, local, self.store, self.enabled)

    async def start(self):
        if self.mode == "peers":
            if not self.peers:
                log.warning("cluster=peers but clusterpeers is empty; only this host will be shown")
            for p in self.peers:
                self._tasks.append(asyncio.create_task(self._follow_peer(p)))
        elif self.mode == "zmq":
            self._tasks.append(asyncio.create_task(self._zmq_main()))
        if self.enabled:
            self._tasks.append(asyncio.create_task(self._pruner()))
            log.info("cluster mode %s as node %r", self.mode, self.node)

    async def stop(self):
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _pruner(self):
        while True:
            await asyncio.sleep(30)
            for name in self.store.prune():
                log.info("forgot node %r (no updates for %ss)", name, FORGET_AFTER)

    # ---- routing drive actions to the host that owns the drive -------------

    async def forward(self, node, path, payload):
        """POST a drive action (eject, layout) to the host that owns the drive.
        Returns (ok, error)."""
        base = self.store.web_url(node) if self.store else None
        if not base:
            return False, f"unknown node {node!r}"
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers[TOKEN_HEADER] = self.token
        try:
            status, raw = await asyncio.to_thread(
                http_request, "POST", base + path, body, headers,
                pin=self.store.pin(node), verify=self.tls_verify)
        except ssl.SSLError as e:
            return False, (f"{node}'s certificate wasn't trusted ({e.reason or e}). For self-signed "
                           "certificates use cluster=zmq, or set clustertlsverify=false")
        except Exception as e:  # unreachable host, timeout
            return False, f"could not reach {node}: {e}"
        if status == 401:
            return False, f"{node} requires a login for this; set the same clustertoken on both hosts"
        try:
            res = json.loads(raw or b"{}")
        except ValueError:
            return False, f"HTTP {status} from {node}"
        return bool(res.get("ok")), res.get("error")

    # ---- peers mode: follow each peer's /ws/node ----------------------------

    async def _follow_peer(self, entry):
        # Peers without an explicit http:// or https:// are assumed to be set
        # up like this host.
        scheme, host, port = parse_peer(entry, 8080, self.scheme)
        base = f"{scheme}://{host}:{port}"
        try:
            import websockets
        except ImportError:
            log.warning("python websockets package not found; polling %s instead", base)
            return await self._poll_peer(base)

        url = f"{'wss' if scheme == 'https' else 'ws'}://{host}:{port}/ws/node"
        extra = {"ssl": client_ssl_context(self.tls_verify)} if scheme == "https" else {}
        headers = {TOKEN_HEADER: self.token} if self.token else {}
        # websockets 14 renamed extra_headers to additional_headers. Older
        # versions (Debian/Ubuntu ship 10.x) only reject the unknown name once
        # the connection is opened, so pick by version rather than by TypeError.
        try:
            ws_major = int(websockets.__version__.split(".")[0])
        except (AttributeError, ValueError):
            ws_major = 0
        header_arg = "additional_headers" if ws_major >= 14 else "extra_headers"
        failing = False
        while True:
            try:
                conn = websockets.connect(url, open_timeout=5, **{header_arg: headers}, **extra)
                async with conn as ws:
                    if failing:
                        log.info("reconnected to %s", url)
                    failing = False
                    async for msg in ws:
                        self.store.update(json.loads(msg), web=base)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if not failing:
                    log.warning("lost peer %s (%s); retrying every %ss", url, e, RETRY_EVERY)
                failing = True
            await asyncio.sleep(RETRY_EVERY)

    async def _poll_peer(self, base):
        headers = {TOKEN_HEADER: self.token} if self.token else {}

        def get():
            status, raw = http_request("GET", base + "/api/node", headers=headers,
                                       verify=self.tls_verify, timeout=5)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            return json.loads(raw)

        while True:
            try:
                self.store.update(await asyncio.to_thread(get), web=base)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(2)

    # ---- zmq mode -----------------------------------------------------------

    def _endpoint(self, host, port):
        return f"tcp://[{host}]:{port}" if ":" in host else f"tcp://{host}:{port}"

    def _connect(self, endpoint):
        if not endpoint or endpoint == self.own_endpoint or endpoint in self._connected:
            return
        try:
            self._sub.connect(endpoint)
        except Exception as e:
            log.warning("cannot subscribe to %s: %s", endpoint, e)
            return
        self._connected.add(endpoint)
        log.info("subscribed to %s", endpoint)

    async def _zmq_main(self):
        try:
            import zmq
            import zmq.asyncio
        except ImportError:
            log.error("cluster=zmq needs pyzmq (apt install python3-zmq); running single-host")
            self.mode = "off"
            return
        self.own_endpoint = self._endpoint(self.advertise, self.zmq_port)
        self.topic = TOPIC_PREFIX + self.name.encode()
        ctx = zmq.asyncio.Context.instance()
        pub = ctx.socket(zmq.PUB)
        pub.setsockopt(zmq.LINGER, 0)
        self._sub = ctx.socket(zmq.SUB)
        self._sub.setsockopt(zmq.LINGER, 0)

        authenticator = None
        if self.token and self.encrypt:
            if not zmq.has("curve"):
                log.error("this libzmq has no CURVE support, so cluster traffic can't be encrypted; "
                          "set clusterencrypt=false to run unencrypted. Running single-host.")
                self.mode = "off"
                return
            public, secret = curve_keys(self.token)
            # Only clients holding the token-derived key may subscribe.
            from zmq.auth.asyncio import AsyncioAuthenticator

            class _TokenHolders:
                def callback(self, domain, key):
                    return hmac.compare_digest(key, public)

            authenticator = AsyncioAuthenticator(ctx)
            authenticator.start()
            authenticator.configure_curve_callback("*", credentials_provider=_TokenHolders())
            pub.curve_server = True
            pub.curve_secretkey = secret
            pub.curve_publickey = public
            self._sub.curve_serverkey = public
            self._sub.curve_publickey = public
            self._sub.curve_secretkey = secret
            log.info("cluster traffic is encrypted (CURVE, keys derived from clustertoken)")
        elif not self.token:
            log.warning("no clustertoken: cluster traffic is neither authenticated nor encrypted")
        else:
            log.warning("clusterencrypt=false: cluster traffic is signed but not encrypted")

        pub.bind(f"tcp://*:{self.zmq_port}")
        self._sub.setsockopt(zmq.SUBSCRIBE, self.topic)
        for seed in self.peers:
            self._connect(self._endpoint(*parse_hostport(seed, self.zmq_port)))

        tasks = [self._zmq_publish(pub), self._zmq_receive(), self._beacon()]
        try:
            await asyncio.gather(*tasks)
        finally:
            pub.close()
            self._sub.close()
            if authenticator:
                authenticator.stop()

    async def _zmq_publish(self, pub):
        while True:
            msg = {
                "node": self.node,
                "instance": self.instance,
                "web": f"{self.scheme}://{self.advertise}:{self.web_port}",
                # lets other hosts pin our (possibly self-signed) certificate
                "tls_fp": self.tls["fingerprint"] if self.tls else None,
                "zmq": self.own_endpoint,
                "peers": self.store.online_endpoints(),
                "state": self.local_state(),
            }
            body = json.dumps(msg).encode()
            await pub.send_multipart([self.topic, body, sign(self.token, body)])
            await asyncio.sleep(PUBLISH_EVERY)

    async def _zmq_receive(self):
        while True:
            frames = await self._sub.recv_multipart()
            if len(frames) < 2 or frames[0] != self.topic:
                continue
            body, sig = frames[1], frames[2] if len(frames) > 2 else b""
            if not verify(self.token, body, sig):
                continue
            try:
                msg = json.loads(body)
            except ValueError:
                continue
            if msg.get("instance") == self.instance:
                continue
            state = dict(msg.get("state") or {}, node=msg.get("node"))
            self.store.update(state, web=msg.get("web"), endpoint=msg.get("zmq"),
                              instance=msg.get("instance"), pin=msg.get("tls_fp"))
            # gossip: subscribe to whoever that peer can see
            self._connect(msg.get("zmq"))
            for ep in msg.get("peers") or []:
                self._connect(ep)

    async def _beacon(self):
        """Announce ourselves: broadcast on the LAN (clusterdiscovery=true) and
        unicast to every seed, so seeds subscribe back to us even across subnets
        (PUB/SUB alone is one-way: a publisher never learns who subscribed)."""
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", self.beacon_port))
        sock.setblocking(False)

        cluster = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                cluster._on_beacon(data, addr)

        transport, _ = await loop.create_datagram_endpoint(Proto, sock=sock)
        body = json.dumps({"svc": BEACON_SVC, "v": 1, "cluster": self.name,
                           "instance": self.instance, "node": self.node,
                           "zmq": self.zmq_port}).encode()
        packet = body + b"\n" + sign(self.token, body)
        seeds = [parse_hostport(p, self.zmq_port)[0] for p in self.peers]
        warned = set()
        try:
            while True:
                targets = [self.broadcast] if self.discovery else []
                for host in seeds:
                    try:
                        info = await loop.getaddrinfo(host, self.beacon_port, family=socket.AF_INET,
                                                      type=socket.SOCK_DGRAM)
                        targets.append(info[0][4][0])
                    except OSError as e:
                        if host not in warned:
                            log.warning("cannot resolve seed %s: %s", host, e)
                        warned.add(host)
                for addr in targets:
                    try:
                        transport.sendto(packet, (addr, self.beacon_port))
                        warned.discard(addr)
                    except OSError as e:
                        if addr not in warned:
                            log.warning("beacon to %s failed: %s", addr, e)
                        warned.add(addr)
                await asyncio.sleep(BEACON_EVERY)
        finally:
            transport.close()

    def _on_beacon(self, data, addr):
        body, _, sig = data.partition(b"\n")
        if not verify(self.token, body, sig):
            return
        try:
            b = json.loads(body)
        except ValueError:
            return
        if b.get("svc") != BEACON_SVC or b.get("cluster") != self.name or b.get("instance") == self.instance:
            return
        port = b.get("zmq")
        if isinstance(port, int):
            self._connect(self._endpoint(addr[0], port))
