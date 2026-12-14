"""What this host can rip, what's left to set up, and the settings the web UI
can edit. Used by the /settings page.

Everything here reflects the dashboard's own process, which runs as the same
user as the rip scripts, so "can write outputdir" means the rips can too.
"""

import getpass
import glob
import importlib.util
import os
import re
import shutil
import subprocess

import auth
import config

MAKEMKV_DOCS = "https://www.makemkv.com/forum/viewtopic.php?t=224"


# --------------------------------------------------------------------------
# installed tools

def _have(cmd):
    return shutil.which(cmd) is not None


def _have_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _have_perl_module(name):
    if not _have("perl"):
        return False
    try:
        return subprocess.run(["perl", f"-M{name}", "-e", "1"], capture_output=True, timeout=10,
                              check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# (what, how to check, Debian package that provides it)
def _tool(cmd, package):
    return {"name": cmd, "ok": _have(cmd), "package": package}


def _module(name, package):
    return {"name": f"python3 {name}", "ok": _have_module(name), "package": package}


def _perl(name, package):
    return {"name": name, "ok": _have_perl_module(name), "package": package}


def capabilities():
    """One entry per kind of ripping or feature, with what it needs."""
    caps = [
        {
            "id": "video", "label": "DVDs and Blu-rays (MakeMKV)", "required": True,
            "needs": [{"name": "makemkvcon", "ok": _have("makemkvcon"), "package": None,
                       "hint": "MakeMKV isn't packaged for Debian/Ubuntu.", "link": MAKEMKV_DOCS}],
        },
        {
            "id": "audio", "label": "Audio CDs to FLAC", "setting": "audiorip",
            "needs": [
                _tool("abcde", "abcde"), _tool("cdparanoia", "cdparanoia"),
                _tool("flac", "flac"), _tool("metaflac", "flac"),
                _tool("cd-discid", "cd-discid"), _tool("wget", "wget"),
                _perl("MusicBrainz::DiscID", "libmusicbrainz-discid-perl"),
                _perl("WebService::MusicBrainz", "libwebservice-musicbrainz-perl"),
            ],
        },
        {
            "id": "coverart", "label": "Album cover art", "optional": True,
            "needs": [_tool("glyrc", "glyrc"), _tool("convert", "imagemagick")],
        },
        {
            "id": "data", "label": "Data discs (ISO images)", "optional": True,
            "note": "Works with plain dd; these add bad-sector retries and reliable disc detection.",
            "needs": [_tool("ddrescue", "gddrescue"), _tool("isoinfo", "genisoimage"), _tool("7z", "p7zip-full")],
        },
        {
            "id": "datafiles", "label": "Data discs (copy files out)", "optional": True,
            "note": "Only for datarip=files when not running as root.",
            "needs": [_tool("udisksctl", "udisks2")],
        },
        {
            "id": "peers", "label": "Cluster: peers mode", "optional": True,
            "note": "Without it, peers are polled over HTTP every 2 seconds.",
            "needs": [_module("websockets", "python3-websockets")],
        },
        {
            "id": "zmq", "label": "Cluster: ZeroMQ mode", "optional": True,
            "needs": [_module("zmq", "python3-zmq")],
        },
    ]
    for cap in caps:
        missing = [n for n in cap["needs"] if not n["ok"]]
        cap["ok"] = not missing
        pkgs = sorted({n["package"] for n in missing if n.get("package")})
        cap["install"] = f"sudo apt install {' '.join(pkgs)}" if pkgs else None
    return caps


def drives():
    """Optical drives with their model names from udev."""
    out = []
    for dev in sorted(glob.glob("/dev/sr[0-9]*"), key=lambda d: int(re.sub(r"\D", "", d) or 0)):
        props = {}
        try:
            text = subprocess.run(["udevadm", "info", "--query=property", f"--name={dev}"],
                                  capture_output=True, text=True, timeout=5, check=False).stdout
            props = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        except (OSError, subprocess.TimeoutExpired):
            pass
        model = " ".join(filter(None, [props.get("ID_VENDOR", "").replace("_", " "),
                                       props.get("ID_MODEL", "").replace("_", " ")])).strip()
        out.append({
            "device": dev,
            "model": model or None,
            "has_disc": props.get("ID_CDROM_MEDIA") == "1",
            "accessible": os.access(dev, os.R_OK),
        })
    return out


# --------------------------------------------------------------------------
# onboarding checklist

def _expand(path):
    return os.path.expanduser(path) if path else path


def checks():
    """Things that stop rips from working, each with how to fix it."""
    user = getpass.getuser()
    items = []

    def add(id_, ok, label, fix=None, link=None, warn=False):
        items.append({"id": id_, "ok": ok, "label": label, "fix": None if ok else fix,
                      "link": None if ok else link, "level": "ok" if ok else ("warn" if warn else "error")})

    add("password", auth.password_set(), "Admin password set",
        "Anyone who can reach the dashboard can eject drives and change settings until you set one.")
    add("makemkv", _have("makemkvcon"), "MakeMKV installed",
        "Install MakeMKV; makemkvcon must be on PATH.", MAKEMKV_DOCS)
    add("license", bool(config.get("license")), "MakeMKV license key set",
        "Enter your key (or the current beta key) under MakeMKV below.",
        "https://www.makemkv.com/forum/viewtopic.php?t=1053")

    outdir = _expand(config.get("outputdir") or "")
    if not outdir:
        add("outputdir", False, "Output folder set", "Choose where rips go under Ripping below.")
    elif not os.path.isdir(outdir):
        add("outputdir", False, f"Output folder {outdir} exists",
            f"Create it: sudo mkdir -p {outdir} && sudo chown {user}: {outdir}")
    else:
        add("outputdir", os.access(outdir, os.W_OK | os.X_OK), f"Output folder {outdir} is writable",
            f"The rips run as '{user}'. Either: sudo chown {user}: {outdir} "
            f"or run the service as the folder's owner (systemctl edit ultimaterip, set User= and Group=).")

    found = drives()
    add("drives", bool(found), "Optical drive found" if len(found) < 2 else f"{len(found)} optical drives found",
        "No /dev/sr* devices. Check the drive is connected (lsblk, dmesg).")
    unreadable = [d["device"] for d in found if not d["accessible"]]
    if found:
        add("drive_access", not unreadable, "Drives accessible",
            f"'{user}' can't open {', '.join(unreadable)}. Add it to the cdrom group: "
            f"sudo adduser {user} cdrom, then restart.")

    mode = (config.get("cluster") or "off").lower()
    if mode in ("peers", "zmq"):
        add("clustertoken", bool(config.get("clustertoken")), "Cluster token set",
            "Without one, other hosts' traffic isn't authenticated or encrypted and anyone on the "
            "network can join. Set the same token on every host.", warn=True)

    if (config.get("audiorip") or "true").lower() != "false":
        audio = next(c for c in capabilities() if c["id"] == "audio")
        add("audio", audio["ok"], "Audio CD tools installed",
            (audio["install"] or "") + "  (or turn off audio CD ripping below)", warn=True)
    return items


# --------------------------------------------------------------------------
# editable settings

# restart: only read when the service starts (the rest are read per disc,
# or per request by the dashboard).
FIELDS = [
    # section, key, label, type, default, help, extra
    ("Ripping", "outputdir", "Output folder", "path", "/data/ripping",
     "Where ripped movies and shows go.", {}),
    ("Ripping", "autoeject", "Eject all drives at startup", "bool", "true",
     "Opens every tray when the service starts.", {"restart": True}),
    ("MakeMKV", "license", "License key", "secret", "",
     "Your MakeMKV key, or the current free beta key.", {"restart": True}),
    ("MakeMKV", "minlength", "Minimum title length (seconds)", "int", "250",
     "Titles shorter than this are skipped.", {"min": 0}),
    ("MakeMKV", "cache", "Read cache (MB)", "int", "-1",
     "-1 lets MakeMKV choose.", {"min": -1}),
    ("Audio CDs", "audiorip", "Rip audio CDs to FLAC", "bool", "true",
     "When off, audio CDs are just ejected.", {}),
    ("Audio CDs", "musicdir", "Music folder", "path", "",
     "Default: <output folder>/music", {}),
    ("Audio CDs", "flaccompression", "FLAC compression level", "select", "8",
     "Lossless either way; higher is smaller and slower.", {"options": [str(i) for i in range(9)]}),
    ("Audio CDs", "htoa", "Rip hidden track one audio", "bool", "true",
     "Rips audio hidden in the pregap before track 1, when there is any.", {}),
    ("Data discs", "datarip", "What to do with data discs", "select", "iso",
     "", {"options": ["iso", "files", "eject"]}),
    ("Data discs", "dataripper", "Imaging tool", "select", "auto",
     "auto uses ddrescue when installed, dd otherwise.", {"options": ["auto", "ddrescue", "dd"]}),
    ("Data discs", "ddrescueretries", "ddrescue retry passes", "int", "3",
     "Extra passes over unreadable sectors.", {"min": 0}),
    ("Data discs", "datadir", "Data disc folder", "path", "",
     "Default: <output folder>/data", {}),
    ("Notifications", "slackwebhook", "Slack webhook URL", "secret", "",
     "Posts when rips start, finish or fail. Leave empty to turn off.", {}),
    ("Dashboard", "webpublic", "Anyone can watch without logging in", "bool", "true",
     "Ejecting and settings always need a login.", {}),
    ("Dashboard", "nodename", "Host name shown on the dashboard", "text", "",
     "Default: this machine's hostname. Must be unique in a cluster.", {"restart": True}),
    ("Dashboard", "webport", "Dashboard port", "int", "8080",
     "", {"restart": True, "min": 1, "max": 65535}),
    ("Dashboard", "tls", "HTTPS", "select", "off",
     "on: serve the dashboard over HTTPS, with the certificate below or a generated self-signed one.",
     {"restart": True, "options": ["off", "on"]}),
    ("Dashboard", "tlscert", "Certificate (PEM)", "path", "",
     "Leave both empty for a self-signed certificate (browsers will warn about it).", {"restart": True}),
    ("Dashboard", "tlskey", "Certificate key (PEM)", "path", "", "", {"restart": True}),
    ("Cluster", "cluster", "Cluster mode", "select", "off",
     "Show several ripping hosts on one dashboard.", {"restart": True, "options": ["off", "peers", "zmq"]}),
    ("Cluster", "clusterpeers", "Peers / seeds", "text", "",
     "peers: other dashboards as host:port. zmq: optional seed hosts. Comma-separated.", {"restart": True}),
    ("Cluster", "clustertoken", "Cluster token", "secret", "",
     "Shared secret; must match on every host. Also encrypts ZeroMQ traffic.", {"restart": True}),
    ("Cluster", "clusterencrypt", "Encrypt ZeroMQ traffic", "bool", "true",
     "Uses keys derived from the cluster token. Turn off only while upgrading hosts one at a time.",
     {"restart": True}),
    ("Cluster", "clustertlsverify", "Check other hosts' HTTPS certificates (peers mode)", "bool", "true",
     "Turn off for self-signed certificates in peers mode: still encrypted, but not protected against "
     "impersonation. ZeroMQ mode doesn't need this.", {"restart": True}),
    ("Cluster", "clustername", "Cluster name (zmq)", "text", "default",
     "Hosts only join others with the same name.", {"restart": True}),
    ("Cluster", "clusterport", "ZeroMQ port", "int", "5556", "", {"restart": True, "min": 1, "max": 65535}),
    ("Cluster", "clusterbeaconport", "Discovery port (UDP)", "int", "5670", "",
     {"restart": True, "min": 1, "max": 65535}),
    ("Cluster", "clusterdiscovery", "Find hosts by LAN broadcast", "bool", "true", "", {"restart": True}),
    ("Cluster", "clusterbroadcast", "Broadcast address", "text", "255.255.255.255", "", {"restart": True}),
    ("Cluster", "clusteradvertise", "Address other hosts use to reach this one", "text", "",
     "Default: auto-detected LAN address.", {"restart": True}),
]
FIELD_INDEX = {f[1]: f for f in FIELDS}


def settings_view():
    """Settings for the web UI. Secrets are never sent back, only whether
    they're set: the page can replace or clear them but not show them."""
    out = []
    for section, key, label, typ, default, help_, extra in FIELDS:
        value = config.get(key, "")
        secret = typ == "secret"
        out.append({
            "section": section, "key": key, "label": label, "type": typ, "default": default,
            "help": help_, "value": "" if secret else value, "is_set": bool(value),
            "source": config.source(key),
            "restart": bool(extra.get("restart")), "options": extra.get("options"),
            "min": extra.get("min"), "max": extra.get("max"),
        })
    return out


def validate(key, value):
    """Normalized value for a setting, or ValueError with a message for the UI."""
    if key not in FIELD_INDEX:
        raise ValueError(f"{key} can't be changed here")
    if value is None:
        return None  # reset to settings.cfg / default
    _, _, label, typ, _, _, extra = FIELD_INDEX[key]
    value = str(value).strip()
    config.check_value(value)
    if typ == "bool":
        if value.lower() not in ("true", "false"):
            raise ValueError(f"{label}: must be true or false")
        return value.lower()
    if typ == "int":
        if not re.fullmatch(r"-?\d+", value):
            raise ValueError(f"{label}: must be a whole number")
        n = int(value)
        lo, hi = extra.get("min"), extra.get("max")
        if lo is not None and n < lo:
            raise ValueError(f"{label}: must be at least {lo}")
        if hi is not None and n > hi:
            raise ValueError(f"{label}: must be at most {hi}")
        return str(n)
    if typ == "select":
        if value not in extra["options"]:
            raise ValueError(f"{label}: must be one of {', '.join(extra['options'])}")
        return value
    if typ == "path" and value and not (value.startswith("/") or value.startswith("~")):
        raise ValueError(f"{label}: use a full path starting with /")
    return value


def running_under_systemd():
    return bool(os.environ.get("INVOCATION_ID"))
