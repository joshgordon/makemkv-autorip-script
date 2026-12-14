"""HTTPS for the dashboard.

Settings:
  tls       off (default) or on
  tlscert   certificate chain (PEM) and
  tlskey    its private key, e.g. from your own CA or Let's Encrypt. When tls=on
            and these are empty, a self-signed certificate is generated once in
            state/tls/ (browsers will warn about it; delete the files to make a
            new one, e.g. after renaming the host).
"""

import hashlib
import logging
import os
import socket
import ssl
import subprocess
from pathlib import Path

import config

log = logging.getLogger("ultimaterip.tls")

TLS_DIR = config.STATE_DIR / "tls"
SELF_CERT = TLS_DIR / "selfsigned.crt"
SELF_KEY = TLS_DIR / "selfsigned.key"


def enabled():
    return (config.get("tls") or "off").lower() in ("on", "true", "yes", "1")


def fingerprint(certfile):
    """sha256 of the (first) certificate, as other hosts will see it."""
    pem = Path(certfile).read_text()
    begin = pem.index("-----BEGIN CERTIFICATE-----")
    end = pem.index("-----END CERTIFICATE-----", begin) + len("-----END CERTIFICATE-----")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem[begin:end])).hexdigest()


def _names():
    host = socket.gethostname()
    names = {f"DNS:{host}", f"DNS:{host}.local", "DNS:localhost", "IP:127.0.0.1"}
    if "." in host:
        names.add(f"DNS:{host.split('.')[0]}")
    try:
        from cluster import guess_ip
        ip = guess_ip()
        if ip and ip[0].isdigit():
            names.add(f"IP:{ip}")
    except Exception:
        pass
    return host, ",".join(sorted(names))


def _generate():
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    host, san = _names()
    tmp_key = SELF_KEY.with_suffix(".key.tmp")
    old = os.umask(0o077)
    try:
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-nodes", "-days", "3650", "-subj", f"/CN={host}/O=UltimateRip",
            "-addext", f"subjectAltName={san}",
            "-keyout", str(tmp_key), "-out", str(SELF_CERT),
        ], check=True, capture_output=True, timeout=60)
    finally:
        os.umask(old)
    os.replace(tmp_key, SELF_KEY)
    log.info("generated a self-signed certificate for %s (%s)", host, san)


def setup():
    """None when TLS is off, else {"cert", "key", "self_signed", "fingerprint"}.
    Raises RuntimeError with a readable message when it can't be set up."""
    if not enabled():
        return None
    cert, key = config.get("tlscert") or "", config.get("tlskey") or ""
    self_signed = not (cert or key)
    if self_signed:
        if not (SELF_CERT.exists() and SELF_KEY.exists()):
            try:
                _generate()
            except FileNotFoundError as e:
                raise RuntimeError("tls=on needs openssl to make a self-signed certificate (apt install openssl), "
                                   "or set tlscert and tlskey") from e
            except subprocess.CalledProcessError as e:
                stderr = e.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"couldn't generate a certificate: {stderr}") from e
        cert, key = str(SELF_CERT), str(SELF_KEY)
    elif not (cert and key):
        raise RuntimeError("set both tlscert and tlskey (or neither, for a self-signed certificate)")
    cert, key = os.path.expanduser(cert), os.path.expanduser(key)
    for label, path in (("tlscert", cert), ("tlskey", key)):
        if not os.access(path, os.R_OK):
            raise RuntimeError(f"{label} {path} doesn't exist or isn't readable by {os.getenv('USER') or 'this user'}")
    # Fail now with a clear message rather than inside uvicorn.
    try:
        ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(cert, key)
    except (ssl.SSLError, OSError) as e:
        raise RuntimeError(f"can't use {cert} / {key}: {e}") from e
    return {"cert": cert, "key": key, "self_signed": self_signed, "fingerprint": fingerprint(cert)}
