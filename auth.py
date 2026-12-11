"""Dashboard login: one admin password, signed session cookies.

Settings (state/settings.local.cfg, written here):
  webpasswordhash   scrypt hash of the admin password; unset = no login yet
  websecret         key that signs session cookies; generated on first start
Settings (either file, set by hand or in the settings page):
  webpublic         true (default): anyone can watch the dashboard, login is
                    needed to eject or change settings. false: login for all.

With no password set everything stays open, as before this feature existed,
and the dashboard shows a banner asking for one, so upgrading never locks
anyone out.
"""

import hashlib
import hmac
import secrets
import time

import config

# scrypt cost: ~16 MiB and well under a second, fine for a single admin login.
_N, _R, _P = 2 ** 14, 8, 1
MIN_PASSWORD = 8
_MAX_FAILURES = 10          # per client address...
_LOCKOUT_SECONDS = 300      # ...before refusing logins for this long


def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    # hex only: the settings file can't hold quotes, '#' or '=' safely
    return f"scrypt:{_N}:{_R}:{_P}:{salt.hex()}:{dk.hex()}"


def verify_password(password, stored):
    try:
        scheme, n, r, p, salt, dk = stored.split(":")
        if scheme != "scrypt":
            return False
        test = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                              n=int(n), r=int(r), p=int(p), dklen=len(dk) // 2)
        return hmac.compare_digest(test.hex(), dk)
    except (ValueError, AttributeError):
        return False


def password_hash():
    return config.get("webpasswordhash") or ""


def password_set():
    return bool(password_hash())


def public_view():
    return (config.get("webpublic") or "true").lower() not in ("false", "no", "0", "off")


def fingerprint():
    """Changes whenever the password does, so old sessions stop working."""
    return hashlib.sha256(password_hash().encode()).hexdigest()[:16]


def session_secret():
    """The cookie-signing key, created and saved on first use."""
    secret = config.get("websecret")
    if not secret:
        secret = secrets.token_hex(32)
        config.update({"websecret": secret})
    return secret


def set_password(password):
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"use at least {MIN_PASSWORD} characters")
    config.update({"webpasswordhash": hash_password(password)})


def logged_in(session):
    return password_set() and session.get("fp") == fingerprint()


def can_act(session):
    """Eject, change settings."""
    return not password_set() or logged_in(session)


def can_view(session):
    return not password_set() or public_view() or logged_in(session)


class LoginLimiter:
    """Slows down password guessing: after too many failures from one
    address, refuse logins from it for a while."""

    def __init__(self):
        self.failures = {}

    def blocked(self, addr):
        count, since = self.failures.get(addr, (0, 0.0))
        if count >= _MAX_FAILURES and time.monotonic() - since < _LOCKOUT_SECONDS:
            return True
        if count >= _MAX_FAILURES:
            self.failures.pop(addr, None)
        return False

    def failed(self, addr):
        count, _ = self.failures.get(addr, (0, 0.0))
        self.failures[addr] = (count + 1, time.monotonic())

    def succeeded(self, addr):
        self.failures.pop(addr, None)
