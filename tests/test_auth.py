import pytest

import auth
import config


def test_password_hash_round_trip():
    stored = auth.hash_password("correct horse")
    assert stored.startswith("scrypt:")
    assert auth.verify_password("correct horse", stored)
    assert not auth.verify_password("wrong", stored)
    # hash format is safe for the settings file
    config.check_value(stored)


@pytest.mark.parametrize("stored", ["", "garbage", "scrypt:1:2", "md5:a:b:c:d:e"])
def test_verify_rejects_malformed_hashes(stored):
    assert not auth.verify_password("x", stored)


def test_no_password_means_open_access():
    assert not auth.password_set()
    assert auth.can_act({}) and auth.can_view({})
    assert not auth.logged_in({})


def test_password_rules_and_sessions():
    with pytest.raises(ValueError):
        auth.set_password("short")
    auth.set_password("correct horse")
    assert auth.password_set()
    session = {"fp": auth.fingerprint()}
    assert auth.logged_in(session) and auth.can_act(session)
    assert not auth.can_act({})
    assert auth.can_view({})  # public view by default


def test_changing_the_password_ends_old_sessions():
    auth.set_password("first password")
    old = {"fp": auth.fingerprint()}
    auth.set_password("second password")
    assert not auth.logged_in(old)


def test_private_view(settings):
    settings(webpublic="false")
    auth.set_password("correct horse")
    assert not auth.can_view({})
    assert auth.can_view({"fp": auth.fingerprint()})


def test_session_secret_is_created_once():
    first = auth.session_secret()
    assert len(first) == 64
    assert auth.session_secret() == first


def test_login_limiter():
    limiter = auth.LoginLimiter()
    for _ in range(auth._MAX_FAILURES):
        assert not limiter.blocked("1.2.3.4")
        limiter.failed("1.2.3.4")
    assert limiter.blocked("1.2.3.4")
    assert not limiter.blocked("5.6.7.8")
    limiter.succeeded("1.2.3.4")
    assert not limiter.blocked("1.2.3.4")
