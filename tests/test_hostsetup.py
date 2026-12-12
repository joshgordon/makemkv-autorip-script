import os

import pytest

import hostsetup
from conftest import REPO, ROOT


@pytest.mark.parametrize("key,value,expected", [
    ("minlength", " 600 ", "600"),
    ("audiorip", "False", "false"),
    ("datarip", "files", "files"),
    ("outputdir", "/srv/rips", "/srv/rips"),
    ("outputdir", "~/rips", "~/rips"),
    ("musicdir", "", ""),
    ("cache", "-1", "-1"),
    ("slackwebhook", None, None),
])
def test_validate_accepts(key, value, expected):
    assert hostsetup.validate(key, value) == expected


@pytest.mark.parametrize("key,value,message", [
    ("minlength", "abc", "whole number"),
    ("webport", "70000", "at most 65535"),
    ("cache", "-5", "at least -1"),
    ("datarip", "burn", "one of iso, files, eject"),
    ("audiorip", "maybe", "true or false"),
    ("outputdir", "relative/path", "full path"),
    ("webpasswordhash", "x", "can't be changed"),
    ("slackwebhook", "https://x#y", "can't contain"),
])
def test_validate_rejects(key, value, message):
    with pytest.raises(ValueError, match=message):
        hostsetup.validate(key, value)


def test_every_field_is_documented_in_settings_example():
    keys = set(line.split("=", 1)[0] for line in (REPO / "settings-example.cfg").read_text().splitlines()
               if line and not line.startswith("#") and "=" in line)
    missing = [f[1] for f in hostsetup.FIELDS if f[1] not in keys]
    assert not missing, f"settings page fields missing from settings-example.cfg: {missing}"


def checks_by_id():
    return {c["id"]: c for c in hostsetup.checks()}


def test_checks_output_folder(settings):
    settings(outputdir=ROOT / "nope")
    c = checks_by_id()["outputdir"]
    assert not c["ok"] and "mkdir -p" in c["fix"]
    settings()
    assert checks_by_id()["outputdir"]["ok"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_checks_unwritable_output_folder(settings):
    locked = ROOT / "out" / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    settings(outputdir=locked)
    c = checks_by_id()["outputdir"]
    assert not c["ok"] and "chown" in c["fix"]


def test_checks_cluster_without_token(settings):
    settings(cluster="zmq")
    assert checks_by_id()["clustertoken"]["level"] == "warn"
    settings(cluster="zmq", clustertoken="t")
    assert checks_by_id()["clustertoken"]["ok"]
    settings()
    assert "clustertoken" not in checks_by_id()


def test_capabilities_name_debian_packages(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")
    caps = {c["id"]: c for c in hostsetup.capabilities()}
    assert not caps["video"]["ok"] and caps["video"]["install"] is None  # MakeMKV: link, not apt
    assert caps["data"]["install"] == "sudo apt install gddrescue genisoimage p7zip-full"
    assert "abcde" in caps["audio"]["install"]
