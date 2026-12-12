import asyncio
import json

import pytest

import rip
import rip_video
from conftest import ROOT, ejects, makemkv_calls


@pytest.fixture
def disc(monkeypatch, settings, slack):
    """A "drive" (an image file with no filesystem label) the fake makemkvcon knows."""
    drive = ROOT / "sr0"
    drive.write_bytes(b"\0" * 4096)
    monkeypatch.setenv("FAKE_MKV_DRIVE", str(drive))
    settings(slackwebhook=slack.url)
    return str(drive)


def rip_video_disc(drive, disc_type="video"):
    import rip_data
    return asyncio.run(rip_video.rip(drive, disc_type, rip_data.rip))


def status(drive):
    return json.loads((ROOT / "logs" / f"status_{drive.rsplit('/', 1)[-1]}.json").read_text())


def test_normal_rip(disc, slack, settings):
    settings(slackwebhook=slack.url, cache=512, minlength=600)
    assert rip_video_disc(disc) == "complete"
    call = makemkv_calls()[-1]
    assert call[0] == "mkv"
    assert "--cache=512" in call and "--minlength=600" in call  # cache used to be ignored
    assert "disc:1" in call  # exact device match, not the look-alike at index 0
    out = list((ROOT / "out").iterdir())
    assert len(out) == 1 and out[0].name.startswith("MKV_NAME_-_")  # no blkid label: MakeMKV's name
    assert (out[0] / "title_t00.mkv").exists()
    st = status(disc)
    assert st["kind"] == "video" and st["status"] == "complete" and st["exit_code"] == 0
    assert ejects() == [disc]
    assert slack.messages[0].startswith("Starting rip of *MKV_NAME*")
    assert slack.messages[-1].startswith("Ripping finished for *MKV_NAME*")


def test_decoy_titles_switch_to_backup(disc, monkeypatch):
    monkeypatch.setenv("FAKE_MKV_MODE", "decoy")
    assert rip_video_disc(disc) == "complete"
    call = makemkv_calls()[-1]
    assert call[:2] == ["backup", "--decrypt"]


def test_tv_episodes_do_not_count_as_decoys(disc, monkeypatch):
    monkeypatch.setenv("FAKE_MKV_MODE", "tv")
    rip_video_disc(disc)
    assert makemkv_calls()[-1][0] == "mkv"


def test_exit_code_1_is_still_complete(disc, monkeypatch):
    monkeypatch.setenv("FAKE_MKV_EXIT", "1")
    assert rip_video_disc(disc) == "complete"


def test_failure_sends_the_log_tail(disc, monkeypatch, slack):
    monkeypatch.setenv("FAKE_MKV_EXIT", "2")
    assert rip_video_disc(disc) == "failed"
    assert status(disc)["status"] == "failed"
    assert slack.messages[-2].startswith(":x: Ripping FAILED")
    assert "Scsi error" in slack.messages[-1]
    assert ejects() == [disc]


def test_unknown_disc_without_titles_goes_to_the_data_ripper(disc, monkeypatch):
    monkeypatch.setenv("FAKE_MKV_MODE", "empty")
    result = rip_video_disc(disc, "unknown")
    assert result == "complete"
    assert status(disc)["kind"] == "data"
    assert list((ROOT / "out" / "data").glob("*.iso"))


def test_drive_unknown_to_makemkv(disc, monkeypatch, slack):
    monkeypatch.setenv("FAKE_MKV_DRIVE", "/dev/elsewhere")
    assert rip_video_disc(disc) == "failed"
    assert "can't see the drive" in slack.messages[-1]
    assert ejects() == [disc]


def test_missing_output_folder(disc, settings):
    settings(outputdir=ROOT / "gone")
    assert rip_video_disc(disc) == "failed"
    assert makemkv_calls() == []  # gave up before touching MakeMKV
    assert ejects() == [disc]


def test_dispatcher_routes_video(disc, monkeypatch):
    monkeypatch.setattr(rip.detect, "detect", lambda d: asyncio.sleep(0, "video"))
    assert asyncio.run(rip.rip_disc(disc)) == "complete"


@pytest.mark.parametrize("lengths,expected", [
    ([f"2:01:{i:02d}" for i in range(12)], True),
    ([f"2:01:{i:02d}" for i in range(9)], False),        # too few
    ([f"0:44:{i:02d}" for i in range(30)], False),       # TV episodes
    (["1:30:00"] * 6 + ["2:30:00"] * 6, False),          # varied lengths
    (["2:00:00"] * 12 + ["0:00:30"] * 100, True),        # short clips don't hide the cluster
])
def test_looks_like_decoys(lengths, expected):
    info = "\n".join(f'TINFO:{i},9,0,"{length}"' for i, length in enumerate(lengths))
    assert rip_video.looks_like_decoys(info) is expected


def test_title_count_uses_the_last_tcount():
    assert rip_video.title_count("TCOUNT:3\nTCOUNT:7\n") == 7
    assert rip_video.title_count("nothing") is None


@pytest.mark.parametrize("values,expected", [
    ({}, ["--minlength=0"]),
    ({"cache": "-1", "minlength": "250"}, ["--minlength=250"]),
    ({"cache": "1024", "debug": "true", "minlength": "x"}, ["--cache=1024", "--debug", "--minlength=0"]),
])
def test_makemkv_args(settings, values, expected):
    settings(**values)
    assert rip_video.makemkv_args() == expected


def test_sync_license(settings):
    conf = ROOT / "home" / ".MakeMKV" / "settings.conf"
    rip_video.sync_license()
    assert not conf.exists()  # no key, nothing written
    settings(license="T-ONE")
    rip_video.sync_license()
    assert conf.read_text() == 'app_Key = "T-ONE"\n'
    conf.write_text('app_DestinationType = "2"\napp_Key = "T-ONE"\n')
    settings(license="T-TWO")
    rip_video.sync_license()
    assert conf.read_text() == 'app_DestinationType = "2"\napp_Key = "T-TWO"\n'
    settings()
    rip_video.sync_license()  # empty license= leaves the key alone
    assert 'app_Key = "T-TWO"' in conf.read_text()
