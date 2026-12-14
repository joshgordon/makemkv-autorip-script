"""Helpers shared by the rippers: settings, logging, Slack, status files,
udev and running external tools."""

import asyncio
import json
import logging
import os
import pwd
import re
import shutil
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path

import config

LOGS_DIR = config.DATA_DIR / "logs"

# blkid, udevadm and friends live in sbin, which cron and non-root users on
# Debian often don't have in PATH. Children (abcde, ...) inherit this too.
for _d in ("/usr/local/sbin", "/usr/sbin", "/sbin"):
    if _d not in os.environ.get("PATH", "").split(":"):
        os.environ["PATH"] = os.environ.get("PATH", "") + ":" + _d

log = logging.getLogger("ultimaterip")


def setting(key, default=""):
    value = config.get(key)
    return default if value is None or value == "" else value


def flag(key, default=True):
    value = config.get(key)
    if value is None or value == "":
        return default
    return value.strip().lower() not in ("false", "no", "0", "off")


def int_setting(key, default):
    value = setting(key)
    return int(value) if re.fullmatch(r"-?\d+", value) else default


def user_home():
    """Home of the user who started us (the sudo caller, if any)."""
    user = os.environ.get("SUDO_USER")
    if user:
        try:
            return pwd.getpwnam(user).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def expand_home(path):
    if path == "~":
        path = user_home()
    elif path.startswith("~/"):
        path = os.path.join(user_home(), path[2:])
    return path.rstrip("/") or path


def output_dir():
    return expand_home(setting("outputdir"))


def now_stamp():
    """Timestamp used in output and log names, e.g. 2026-12-11_14-03-22."""
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def have(cmd):
    return shutil.which(cmd) is not None


def safe_name(text, fallback):
    """Disc label -> something usable in a file name."""
    text = re.sub(r"[\x00-\x1f/\\]", "_", (text or "").strip()).replace(" ", "_")
    return text or fallback


# --------------------------------------------------------------------------
# Slack

def _slack_post(webhook, text):
    # urlopen would also follow file:// and other schemes; webhooks are http(s)
    if not webhook.lower().startswith(("https://", "http://")):
        log.warning("Slack notification skipped: slackwebhook must start with https://")
        return
    data = json.dumps({"text": text}).encode()
    req = urllib.request.Request(webhook, data=data, headers={"Content-Type": "application/json"})  # noqa: S310
    try:
        urllib.request.urlopen(req, timeout=15).close()  # noqa: S310 - scheme checked above
    except Exception as e:
        log.warning("Slack notification failed: %s", e)


async def slack(text):
    webhook = setting("slackwebhook")
    if webhook:
        await asyncio.to_thread(_slack_post, webhook, text)


# --------------------------------------------------------------------------
# dashboard status files (logs/status_<drive>.json)

class Status:
    """The JSON file the dashboard reads for one drive's current/last rip."""

    def __init__(self, drive):
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOGS_DIR / f"status_{Path(drive).name}.json"

    def start(self, **fields):
        self._write(dict(fields, start_time=now_iso(), status="ripping"))

    def update(self, **fields):
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        data.update(fields)
        self._write(data)

    def finish(self, status, exit_code, **fields):
        self.update(status=status, exit_code=exit_code, end_time=now_iso(), **fields)

    def get(self, key, default=None):
        try:
            return json.loads(self.path.read_text()).get(key, default)
        except (OSError, ValueError):
            return default

    def _write(self, data):
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------
# udev and disc info

def udev_props(drive):
    try:
        out = subprocess.run(["udevadm", "info", "--query=property", f"--name={drive}"],
                             capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def media_name(props):
    """udev properties -> "Blu-ray", "HD DVD", "DVD", "CD" or "disc"."""
    keys = " ".join(props)
    for prefix, name in (("ID_CDROM_MEDIA_BD", "Blu-ray"), ("ID_CDROM_MEDIA_HDDVD", "HD DVD"),
                         ("ID_CDROM_MEDIA_DVD", "DVD"), ("ID_CDROM_MEDIA_CD", "CD")):
        if prefix in keys:
            return name
    return "disc"


def disc_label(drive):
    """Filesystem label of the disc, or "" (blkid reads ISO9660 and UDF)."""
    try:
        return subprocess.run(["blkid", "-o", "value", "-s", "LABEL", drive],
                              capture_output=True, text=True, timeout=30, check=False).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


# --------------------------------------------------------------------------
# external tools

async def run(*args, log_to=None):
    """Run a command, appending its output to log_to (a Path) if given.
    Returns the exit code, or 127 if the command can't be started."""
    try:
        if log_to is not None:
            with open(log_to, "ab") as f:
                proc = await asyncio.create_subprocess_exec(*args, stdout=f, stderr=subprocess.STDOUT,
                                                            stdin=subprocess.DEVNULL)
                return await proc.wait()
        proc = await asyncio.create_subprocess_exec(*args, stdout=subprocess.DEVNULL,
                                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        return await proc.wait()
    except OSError as e:
        log.error("can't run %s: %s", args[0], e)
        return 127


async def output(*args, timeout=None, merge_stderr=False):
    """(exit code, stdout text) of a command; (127, "") if it can't be run."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL)
    except OSError:
        return 127, ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, ""
    return proc.returncode, out.decode(errors="replace")


async def eject(drive):
    rc = await run("eject", drive)
    if rc != 0:
        log.warning("%s: eject failed (exit code %s)", drive, rc)
    return rc == 0


async def close_tray(drive):
    """Pull the tray back in. Slot-loading and most laptop drives can't."""
    rc = await run("eject", "-t", drive)
    if rc != 0:
        log.warning("%s: closing the tray failed (exit code %s)", drive, rc)
    return rc == 0


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
