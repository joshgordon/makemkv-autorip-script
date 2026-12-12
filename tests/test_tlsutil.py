import os
import stat
import subprocess

import pytest

import tlsutil
from conftest import ROOT, needs


def test_off_by_default():
    assert tlsutil.setup() is None


@needs("openssl")
def test_self_signed_certificate_is_generated_once(settings):
    settings(tls="on")
    first = tlsutil.setup()
    assert first["self_signed"] and os.path.exists(first["cert"])
    assert stat.S_IMODE(os.stat(first["key"]).st_mode) == 0o600
    names = subprocess.run(["openssl", "x509", "-in", first["cert"], "-noout", "-ext", "subjectAltName"],
                           capture_output=True, text=True, check=True).stdout
    assert "localhost" in names and "127.0.0.1" in names
    again = tlsutil.setup()
    assert again["fingerprint"] == first["fingerprint"]


@needs("openssl")
def test_own_certificate(settings):
    settings(tls="on")
    gen = tlsutil.setup()
    settings(tls="on", tlscert=gen["cert"], tlskey=gen["key"])
    own = tlsutil.setup()
    assert not own["self_signed"] and own["fingerprint"] == gen["fingerprint"]


@pytest.mark.parametrize("extra,message", [
    ({"tlscert": "/nope.crt", "tlskey": "/nope.key"}, "doesn't exist"),
    ({"tlscert": "/nope.crt"}, "set both"),
])
def test_bad_setups_fail_clearly(settings, extra, message):
    settings(tls="on", **extra)
    with pytest.raises(RuntimeError, match=message):
        tlsutil.setup()


@needs("openssl")
def test_key_that_does_not_match(settings):
    settings(tls="on")
    one = tlsutil.setup()
    other = ROOT / "other.key"
    subprocess.run(["openssl", "ecparam", "-genkey", "-name", "prime256v1", "-noout", "-out", str(other)],
                   check=True, capture_output=True)
    settings(tls="on", tlscert=one["cert"], tlskey=other)
    with pytest.raises(RuntimeError, match="can't use"):
        tlsutil.setup()
