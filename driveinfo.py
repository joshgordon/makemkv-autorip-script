"""The drives panel on the dashboard: every optical drive on this host, what's
in it, and the name and position you gave it.

Device names (sr0, sr1, ...) can swap between boots or when drives are
plugged in, so names and order are stored against a stable id instead: the
drive's serial number from udev, or the port it's plugged into when it
doesn't report one. They live in state/drives.json on the host that owns
the drives, so every dashboard in a cluster shows the same names.
"""

import json
import os
import re
import sys
import threading
import time
import unicodedata

import common
import config

LAYOUT_FILE = config.STATE_DIR / "drives.json"
NAME_MAX = 40
STATUS_EVERY = 3  # seconds between tray checks of an idle drive

_lock = threading.Lock()
_ident = {}    # (device, node ctime) -> {"id", "model", "port"}
_status = {}   # device -> (monotonic time, state)
_devices = ()


def _list_devices():
    if not sys.platform.startswith("linux"):
        return []
    import drives  # Linux only (ioctl)
    return drives.LinuxDrives().list()


def _tray_state(device):
    import drives
    return drives.LinuxDrives().status(device)


def _node_key(device):
    # udev recreates /dev/srN whenever a drive is plugged in, so a replug that
    # reuses the same name (two drives swapped between checks) gets a new key
    try:
        return device, os.stat(device).st_ctime_ns
    except OSError:
        return device, None


def identity(device):
    """{"id": stable id, "model": "Vendor Model" or None, "port": udev ID_PATH}."""
    key = _node_key(device)
    if key not in _ident:
        props = common.udev_props(device)
        serial = (props.get("ID_SERIAL_SHORT") or props.get("ID_SERIAL") or "").strip()
        port = (props.get("ID_PATH") or "").strip()
        if serial:
            ident = f"serial:{serial}"
        elif port:
            ident = f"port:{port}"
        else:
            ident = f"dev:{device}"
        model = " ".join(filter(None, [props.get("ID_VENDOR", "").replace("_", " "),
                                       props.get("ID_MODEL", "").replace("_", " ")])).strip()
        _ident[key] = {"id": ident, "model": model or None, "port": port}
    return _ident[key]


def load_layout():
    """{id: {"name": str, "position": int}}"""
    try:
        data = json.loads(LAYOUT_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def clean_name(name):
    name = unicodedata.normalize("NFC", str(name or ""))
    name = re.sub(r"\s+", " ", name)  # tabs and newlines become spaces
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    if len(name) > NAME_MAX:
        raise ValueError(f"drive names can be at most {NAME_MAX} characters")
    return name


def save_layout(order, names):
    """order: list of drive ids, first shown first. names: {id: name}, ""
    to go back to the device name. Ids not mentioned keep what they had."""
    if not isinstance(order, list) or not all(isinstance(i, str) for i in order) or len(order) > 64:
        raise ValueError("order must be a list of drive ids")
    if not isinstance(names, dict) or len(names) > 64:
        raise ValueError("names must be an object")
    clean = {str(k): clean_name(v) for k, v in names.items()}
    with _lock:
        layout = load_layout()
        for pos, ident in enumerate(order):
            layout.setdefault(ident, {})["position"] = pos
        for ident, name in clean.items():
            entry = layout.setdefault(ident, {})
            if name:
                entry["name"] = name
            else:
                entry.pop("name", None)
        layout = {k: v for k, v in layout.items() if v}
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = LAYOUT_FILE.with_name(LAYOUT_FILE.name + ".tmp")
        tmp.write_text(json.dumps(layout, indent=1, sort_keys=True))
        os.replace(tmp, LAYOUT_FILE)
    return layout


def snapshot(active):
    """This host's drives for the dashboard, in the saved order.

    active: this host's active rips (from the status files). A drive that's
    ripping isn't asked for its tray state, so rips aren't disturbed."""
    global _devices
    devices = _list_devices()
    if tuple(devices) != _devices:  # plugged or unplugged: sr numbers may now mean other drives
        _ident.clear()
        _status.clear()
        _devices = tuple(devices)
    ripping = {a.get("drive"): a for a in active}
    ids = {dev: identity(dev)["id"] for dev in devices}
    taken = list(ids.values())
    for dev, ident in ids.items():
        if taken.count(ident) > 1:  # two drives claim the same serial number
            port = identity(dev)["port"]
            ids[dev] = f"port:{port}" if port else f"dev:{dev}"
    layout = load_layout()
    now = time.monotonic()
    out = []
    for dev in devices:
        ident = dict(identity(dev), id=ids[dev])
        rip = ripping.get(dev)
        if rip:
            state = "ripping"
        else:
            last = _status.get(dev)
            if last and now - last[0] < STATUS_EVERY:
                state = last[1]
            else:
                state = _tray_state(dev)
                _status[dev] = (now, state)
        saved = layout.get(ident["id"], {})
        out.append({
            "device": dev,
            "id": ident["id"],
            "model": ident["model"],
            "name": saved.get("name") or None,
            "position": saved.get("position"),
            "state": state,
            "title": rip.get("title") if rip else None,
            "pct": rip.get("overall_pct") if rip else None,
        })
    out.sort(key=lambda d: (d["position"] is None, d["position"] or 0,
                            int(re.sub(r"\D", "", d["device"]) or 0)))
    return out
