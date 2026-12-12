"""Layered settings, used by everything: the dashboard and the rippers.

Two files, first match wins:

  state/settings.local.cfg  written by the web UI. A key that is present but
                            empty here deliberately overrides settings.cfg.
  settings.cfg              edited by hand (/etc/ultimaterip/settings.cfg in
                            the Debian package, a dpkg conffile).

state/ is a symlink to /var/lib/ultimaterip in the package and a plain
directory next to the code in a git checkout. Text after '#' is a comment;
surrounding whitespace and quotes are dropped.
"""

import contextlib
import os
import re
import shlex
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# Where settings.cfg, state/ and logs/ live: next to the code unless
# ULTIMATERIP_ROOT says otherwise (the tests use this for a scratch folder).
DATA_DIR = Path(os.environ.get("ULTIMATERIP_ROOT") or SCRIPT_DIR)
SETTINGS_FILE = DATA_DIR / "settings.cfg"
STATE_DIR = DATA_DIR / "state"
LOCAL_FILE = STATE_DIR / "settings.local.cfg"

_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_]*)[ \t]*=(.*)$")
# Characters that can't be written back safely (comment marker, quoting).
_BAD_VALUE = re.compile(r"[#\"'\n\r\\]")


def clean(raw):
    """Value text after '=' -> the setting's value."""
    v = raw.split("#", 1)[0].strip()
    try:
        return " ".join(shlex.split(v))
    except ValueError:  # unbalanced quotes: xargs would fail, be lenient
        return v.strip("\"'")


def parse(path):
    """{key: value} for the first occurrence of each key in a settings file."""
    out = {}
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        m = _KEY_RE.match(line)
        if m and m.group(1) not in out:
            out[m.group(1)] = clean(m.group(2))
    return out


def layers():
    """(local, file) dicts, read fresh each call (files are tiny)."""
    return parse(LOCAL_FILE), parse(SETTINGS_FILE)


def get(key, default=None):
    local, base = layers()
    if key in local:
        return local[key]
    if key in base:
        return base[key]
    return default


def source(key):
    """'local' (web UI), 'file' (settings.cfg) or None (built-in default)."""
    local, base = layers()
    if key in local:
        return "local"
    if key in base:
        return "file"
    return None


def check_value(value):
    if _BAD_VALUE.search(value):
        raise ValueError("values can't contain # quotes backslashes or newlines")


def _format(key, value):
    if value == "" or not re.search(r"\s", value):
        return f"{key}={value}"
    return f'{key}="{value}"'


def update(changes):
    """Write {key: value} into settings.local.cfg; value None removes the
    override so settings.cfg applies again. Keeps other lines and comments,
    replaces the file atomically and keeps it private (it may hold secrets)."""
    for key, value in changes.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
            raise ValueError(f"bad setting name {key!r}")
        if value is not None:
            check_value(str(value))
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        lines = LOCAL_FILE.read_text().splitlines()
    except FileNotFoundError:
        lines = ["# Written by the UltimateRip web UI. Overrides settings.cfg."]
    pending = dict(changes)
    out = []
    for line in lines:
        m = _KEY_RE.match(line)
        if m and m.group(1) in changes:
            key = m.group(1)
            if key in pending and pending[key] is not None:
                out.append(_format(key, str(pending[key])))
            pending.pop(key, None)  # drop duplicates / removed keys
            continue
        out.append(line)
    for key, value in pending.items():
        if value is not None:
            out.append(_format(key, str(value)))
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".settings.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(out) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, LOCAL_FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
