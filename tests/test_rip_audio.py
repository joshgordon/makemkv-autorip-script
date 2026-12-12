import asyncio
import json
import subprocess
from pathlib import Path

import pytest

import rip_audio
from conftest import ROOT, ejects, needs

pytestmark = needs("flac", "metaflac")
ALBUM = ROOT / "out" / "music" / "Test Artist" / "Test Album"


@pytest.fixture
def cd(monkeypatch, settings, slack):
    drive = ROOT / "sr2"
    drive.write_bytes(b"\0" * 4096)
    monkeypatch.setenv("FAKE_AUDIO_DEVS", "sr2")
    settings(slackwebhook=slack.url, flaccompression=5)
    return str(drive)


def tags(path):
    out = subprocess.run(["metaflac", "--export-tags-to=-", str(path)], capture_output=True, text=True,
                         check=True).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


def test_rip_with_hidden_track(cd, slack):
    assert asyncio.run(rip_audio.rip(cd)) == "complete"
    files = sorted(p.name for p in ALBUM.iterdir())
    assert files == ["00 - Hidden Track.flac", "01 - Song 1.flac", "02 - Song 2.flac",
                     "03 - Song 3.flac", "Test Album.m3u"]
    hidden = tags(ALBUM / "00 - Hidden Track.flac")
    assert hidden["TITLE"] == "Hidden Track" and hidden["TRACKNUMBER"] == "0"
    assert hidden["ALBUM"] == "Test Album" and hidden["ARTIST"] == "Test Artist"
    assert (ALBUM / "Test Album.m3u").read_text().splitlines()[0] == "00 - Hidden Track.flac"
    st = json.loads((ROOT / "logs" / "status_sr2.json").read_text())
    assert (st["status"], st["title"], st["kind"]) == ("complete", "Test Artist - Test Album", "audio")
    assert not (ROOT / "out" / ".audiorip-work" / "sr2").exists()  # cleaned up
    assert ejects() == [cd]
    assert "plus a hidden track" in slack.messages[-1]
    assert not list((ROOT / "out" / ".audiorip-work").glob("*.conf"))


def test_silent_pregap_is_not_a_hidden_track(cd, monkeypatch):
    monkeypatch.setenv("FAKE_SILENT", "1")
    assert asyncio.run(rip_audio.rip(cd)) == "complete"
    assert not (ALBUM / "00 - Hidden Track.flac").exists()


@pytest.mark.parametrize("env", [{"FAKE_PREGAP": "40"}, {"FAKE_PREGAP_FAIL": "1"}])
def test_short_or_unreadable_pregap(cd, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert asyncio.run(rip_audio.rip(cd)) == "complete"
    assert not (ALBUM / "00 - Hidden Track.flac").exists()


def test_htoa_setting_off(cd, settings):
    settings(htoa="false")
    assert asyncio.run(rip_audio.rip(cd)) == "complete"
    assert not (ALBUM / "00 - Hidden Track.flac").exists()


@pytest.mark.parametrize("env", [{"FAKE_ABCDE_EXIT": "1"}, {"FAKE_ABCDE_ERRORS": "track 2 failed"}])
def test_abcde_failure_keeps_the_work_folder(cd, monkeypatch, slack, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert asyncio.run(rip_audio.rip(cd)) == "failed"
    assert (ROOT / "out" / ".audiorip-work" / "sr2").exists()
    assert slack.messages[-1].startswith(":x: Audio CD rip FAILED")
    if "FAKE_ABCDE_ERRORS" in env:
        log = next((ROOT / "logs").glob("*_AudioCD_sr2.log")).read_text()
        assert "track 2 failed" in log


def test_missing_tools(cd, monkeypatch, slack):
    monkeypatch.setattr(rip_audio.common, "have", lambda t: t not in ("abcde", "flac"))
    assert asyncio.run(rip_audio.rip(cd)) == "failed"
    assert "missing abcde flac" in slack.messages[-1] and ejects() == [cd]


def test_audio_off_just_ejects(cd, settings, monkeypatch):
    import rip
    settings(audiorip="false")
    assert asyncio.run(rip.rip_disc(cd)) == "skipped"
    assert ejects() == [cd] and not ALBUM.exists()


def test_generated_abcde_config(cd, monkeypatch):
    seen = {}
    real_write = Path.write_text

    def capture(self, text, *a, **k):
        if self.suffix == ".conf":
            seen["conf"] = text
        return real_write(self, text, *a, **k)

    monkeypatch.setattr(Path, "write_text", capture)
    asyncio.run(rip_audio.rip(cd))
    conf = seen["conf"]
    assert 'FLACOPTS="-s -V -5"' in conf
    assert "OUTPUTFORMAT='${ARTISTFILE}/${ALBUMFILE}/${TRACKNUM} - ${TRACKFILE}'" in conf
    assert "tr -d ':><|*/\\\\\"?[:cntrl:]'" in conf
    assert 'a="Unknown Album 20' in conf


def test_read_toc(cd):
    tracks, pregap = asyncio.run(rip_audio.read_toc(cd))
    assert tracks == {1: 750, 2: 750, 3: 750} and pregap == 450


def test_wav_peak(tmp_path):
    import struct
    import wave
    p = tmp_path / "x.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(struct.pack("<hh", 100, -1234) * 10)
    assert rip_audio.wav_peak(p) == 1234
    assert rip_audio.wav_peak(tmp_path / "missing.wav") == -1


def test_progress_from_abcde_status(tmp_path):
    work = tmp_path / "work"
    tmp = work / "abcde.x"
    tmp.mkdir(parents=True)
    assert rip_audio.progress(str(tmp_path / "none"), {}) is None
    (tmp / "status").write_text("cddb-choice=1\nreadtrack-1\nencodetrack-1\n")
    (tmp / "cddbread.1").write_text("DTITLE=Some Band / Some Album\n")
    (tmp / "track02.wav").write_bytes(b"\0" * (44 + 2352 * 375))  # half of track 2
    p = rip_audio.progress(str(work), {1: 750, 2: 750, 3: 750})
    assert p["title"] == "Some Band - Some Album"
    assert (p["track_current"], p["track_pct"], p["current_op"]) == (2, 50.0, "Reading track 2")
    assert p["overall_pct"] == round(((1 + 0.5) * 0.85 + 1 * 0.15) / 3 * 100, 1)
