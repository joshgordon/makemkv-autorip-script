import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import cluster
import tlsutil
from conftest import needs


@pytest.mark.parametrize("entry,expected", [
    ("host", ("host", 8080)),
    ("host:9000", ("host", 9000)),
    ("http://host:9000/", ("host", 9000)),
    ("tcp://10.0.0.2:5556", ("10.0.0.2", 5556)),
    ("[fe80::1]:9000", ("fe80::1", 9000)),
])
def test_parse_hostport(entry, expected):
    assert cluster.parse_hostport(entry, 8080) == expected


def test_parse_peer_scheme():
    assert cluster.parse_peer("https://a:1", 8080, "http") == ("https", "a", 1)
    assert cluster.parse_peer("ws://a:1", 8080, "https") == ("http", "a", 1)
    assert cluster.parse_peer("a", 8080, "https") == ("https", "a", 8080)


def test_split_list():
    assert cluster.split_list("a, b;c  d,,") == ["a", "b", "c", "d"]
    assert cluster.split_list(None) == []


def test_sign_and_verify():
    body = b'{"x": 1}'
    sig = cluster.sign("tok", body)
    assert cluster.verify("tok", body, sig)
    assert not cluster.verify("tok", body + b" ", sig)
    assert not cluster.verify("other", body, sig)
    assert cluster.verify("", body, b"")  # no token: nothing to check


def test_token_ok():
    assert cluster.token_ok("", None)
    assert cluster.token_ok("s3cret", "s3cret")
    assert not cluster.token_ok("s3cret", "nope")
    assert not cluster.token_ok("s3cret", None)


def local(node, active=(), history=(), disk=None, drives=()):
    return {"node": node, "active": list(active), "history": list(history), "disk": disk,
            "drives": list(drives)}


def test_merge_single_host_keeps_old_keys():
    out = cluster.merge("a", local("a", disk={"path": "/x", "total": 1}), None, False)
    assert {"active", "history", "disk", "disks", "nodes", "node", "cluster"} <= set(out)
    assert [n["name"] for n in out["nodes"]] == ["a"]


def test_merge_combines_nodes_and_shares_disks():
    store = cluster.PeerStore("a")
    nas = {"path": "/nas", "total": 100, "used": 1}
    store.update(local("b", active=[{"drive": "/dev/sr0", "elapsed_seconds": 10}],
                       history=[{"title": "old", "start_time": "2026-01-02T00:00:00+00:00"}], disk=nas))
    out = cluster.merge("a", local("a", history=[{"title": "older", "start_time": "2026-01-01T00:00:00+00:00"}],
                                   disk=nas), store, True)
    assert [n["name"] for n in out["nodes"]] == ["a", "b"]
    assert out["active"][0]["node"] == "b"
    assert [h["title"] for h in out["history"]] == ["old", "older"]
    assert len(out["disks"]) == 1 and out["disks"][0]["nodes"] == ["a", "b"]


def test_offline_peer_is_marked_stale(monkeypatch):
    store = cluster.PeerStore("a")
    store.update(local("b", active=[{"drive": "/dev/sr0"}]))
    store.nodes["b"]["seen"] -= cluster.STALE_AFTER + 1
    out = cluster.merge("a", local("a"), store, True)
    assert out["nodes"][1]["online"] is False
    assert out["active"][0]["stale"] is True


def test_store_ignores_itself_and_forgets_old_peers():
    store = cluster.PeerStore("a")
    store.update(local("a"))
    assert store.nodes == {}
    store.update(local("b"))
    store.nodes["b"]["seen"] -= cluster.FORGET_AFTER + 1
    assert store.prune() == ["b"]


@needs("openssl")
def test_curve_keys_are_derived_from_the_token():
    pytest.importorskip("zmq")
    pub1, sec1 = cluster.curve_keys("s3cret")
    pub2, _ = cluster.curve_keys("s3cret")
    pub3, _ = cluster.curve_keys("other")
    assert pub1 == pub2 and pub1 != pub3 and len(pub1) == 40 and len(sec1) == 40


@needs("openssl")
def test_http_request_pins_the_certificate(settings):
    settings(tls="on")
    tls = tlsutil.setup()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hi")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(tls["cert"], tls["key"])
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"https://127.0.0.1:{server.server_address[1]}/"
    try:
        assert cluster.http_request("GET", url, pin=tls["fingerprint"]) == (200, b"hi")
        with pytest.raises(ssl.SSLError):
            cluster.http_request("GET", url, pin="0" * 64)
        with pytest.raises(ssl.SSLError):
            cluster.http_request("GET", url)  # self-signed, CA check on
        assert cluster.http_request("GET", url, verify=False)[0] == 200
    finally:
        server.shutdown()


def test_merge_lists_every_hosts_drives():
    store = cluster.PeerStore("a")
    store.update(local("b", drives=[{"device": "/dev/sr0", "id": "serial:B"}]))
    out = cluster.merge("a", local("a", drives=[{"device": "/dev/sr0", "id": "serial:A"}]), store, True)
    assert [(d["node"], d["id"], d.get("stale")) for d in out["drives"]] == [
        ("a", "serial:A", None), ("b", "serial:B", False)]
    store.nodes["b"]["seen"] -= cluster.STALE_AFTER + 1
    out = cluster.merge("a", local("a"), store, True)
    assert out["drives"] == [{"device": "/dev/sr0", "id": "serial:B", "node": "b", "stale": True}]
