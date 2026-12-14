import os
import stat

import pytest

import config
from conftest import ROOT


def test_parse_strips_comments_quotes_and_whitespace(settings):
    (ROOT / "settings.cfg").write_text(
        'license=T-abc-123 # my key\n'
        'outputdir="/srv/my rips"   # quoted, with a space\n'
        "cache=-1 # in MB; auto=-1\n"
        "empty=\n"
        "webport = 9000\n"
        "# commented=out\n"
        "license=second-one-ignored\n")
    assert config.get("license") == "T-abc-123"
    assert config.get("outputdir") == "/srv/my rips"
    assert config.get("cache") == "-1"
    assert config.get("empty") == ""
    assert config.get("webport") == "9000"
    assert config.get("commented") is None
    assert config.get("missing", "dflt") == "dflt"


def test_keys_match_exactly():
    (ROOT / "settings.cfg").write_text("clusterpeers=a,b\n")
    assert config.get("cluster") is None


def test_local_file_overrides_settings_cfg(settings):
    settings(slackwebhook="https://hooks.example/x", minlength=250)
    config.update({"minlength": "600", "slackwebhook": ""})
    assert config.get("minlength") == "600"
    assert config.source("minlength") == "local"
    # present-but-empty deliberately overrides
    assert config.get("slackwebhook") == ""
    assert config.source("webport") == "file"
    assert config.source("nonexistent") is None


def test_update_none_removes_the_override(settings):
    settings(minlength=250)
    config.update({"minlength": "600"})
    config.update({"minlength": None})
    assert config.get("minlength") == "250"
    assert config.source("minlength") == "file"


def test_values_with_spaces_round_trip():
    config.update({"outputdir": "/srv/my rips"})
    assert config.get("outputdir") == "/srv/my rips"
    assert 'outputdir="/srv/my rips"' in config.LOCAL_FILE.read_text()


def test_update_keeps_other_lines_and_is_private():
    config.update({"a": "1"})
    config.LOCAL_FILE.write_text(config.LOCAL_FILE.read_text() + "# a note\nb=2\n")
    config.update({"a": "3"})
    text = config.LOCAL_FILE.read_text()
    assert "# a note" in text and "b=2" in text and "a=3" in text and "a=1" not in text
    assert stat.S_IMODE(os.stat(config.LOCAL_FILE).st_mode) == 0o600


@pytest.mark.parametrize("bad", ["a#b", 'say "hi"', "it's", "a\\b", "x\ny"])
def test_update_rejects_values_that_cannot_round_trip(bad):
    with pytest.raises(ValueError):
        config.update({"outputdir": bad})


def test_update_rejects_bad_keys():
    with pytest.raises(ValueError):
        config.update({"bad key": "1"})
