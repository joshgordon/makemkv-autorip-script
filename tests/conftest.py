"""Shared test setup.

Settings, state and logs go to a scratch folder (ULTIMATERIP_ROOT), wiped
before every test. tests/fakebin is put first on PATH: it holds stand-ins
for the tools that need real hardware (makemkvcon, cdparanoia, abcde,
cd-discid, eject). Real tools (flac, ddrescue, isoinfo, 7z, genisoimage)
are used when installed; tests that need a missing one are skipped.
"""

import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FAKEBIN = Path(__file__).resolve().parent / "fakebin"
ROOT = Path(tempfile.mkdtemp(prefix="ultimaterip-tests-"))

# Must happen before any of our modules are imported: they read it once.
os.environ["ULTIMATERIP_ROOT"] = str(ROOT)
sys.path.insert(0, str(REPO))


def needs(*tools):
    missing = [t for t in tools if not shutil.which(t)]
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)}")


def write_settings(**values):
    lines = [f"{k}={v}" for k, v in values.items()]
    (ROOT / "settings.cfg").write_text("\n".join(lines) + "\n")


@pytest.fixture(autouse=True)
def root(monkeypatch):
    """A clean ROOT with an output folder and default settings."""
    for name in ("state", "logs", "out", "settings.cfg", "eject.log", "makemkv-calls.log"):
        p = ROOT / name
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    (ROOT / "out").mkdir()
    (ROOT / "logs").mkdir()
    write_settings(outputdir=ROOT / "out", webport=8080)
    monkeypatch.setenv("PATH", f"{FAKEBIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(ROOT / "home"))
    return ROOT


@pytest.fixture(autouse=True)
def no_real_drives(monkeypatch):
    """Never look at the test machine's own /dev/sr* devices."""
    import driveinfo
    monkeypatch.setattr(driveinfo, "_list_devices", list)
    monkeypatch.setattr(driveinfo, "_ident", {})
    monkeypatch.setattr(driveinfo, "_status", {})
    monkeypatch.setattr(driveinfo, "_devices", ())


class FakeDrives:
    """Drives the dashboard sees: .add(device, serial=..., port=..., state=...),
    then change .state[device] to open or close a tray."""

    def __init__(self, monkeypatch):
        import common
        import driveinfo
        self.props, self.state, self.polled = {}, {}, []
        monkeypatch.setattr(driveinfo, "_list_devices", lambda: sorted(self.props))
        monkeypatch.setattr(driveinfo, "STATUS_EVERY", 0)
        monkeypatch.setattr(common, "udev_props", lambda dev: dict(self.props.get(dev, {})))

        def tray(dev):
            self.polled.append(dev)
            return self.state[dev]
        monkeypatch.setattr(driveinfo, "_tray_state", tray)

    def add(self, device, serial=None, port=None, state="no-disc", model="PIONEER BD-RW"):
        props = {"ID_VENDOR": model.split()[0], "ID_MODEL": model.split(None, 1)[1].replace(" ", "_")}
        if serial:
            props["ID_SERIAL_SHORT"] = serial
        if port:
            props["ID_PATH"] = port
        self.props[device] = props
        self.state[device] = state


@pytest.fixture
def fake_drives(monkeypatch):
    return FakeDrives(monkeypatch)


@pytest.fixture
def settings():
    """settings(key=value, ...) rewrites settings.cfg (output folder kept)."""
    def set_(**values):
        write_settings(**{"outputdir": ROOT / "out", "webport": 8080, **values})
    return set_


class SlackServer:
    """A local stand-in for a Slack webhook. .url to configure, .messages
    for what was posted."""

    def __init__(self):
        self.messages = []
        box = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                box.messages.append(json.loads(body)["text"])
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def slack():
    server = SlackServer()
    yield server
    server.server.shutdown()


def ejects():
    try:
        return (ROOT / "eject.log").read_text().splitlines()
    except FileNotFoundError:
        return []


def makemkv_calls():
    try:
        return [json.loads(line) for line in (ROOT / "makemkv-calls.log").read_text().splitlines()]
    except FileNotFoundError:
        return []
