import asyncio
import subprocess

import pytest

import detect
from conftest import ROOT, needs


def make_iso(name, layout, label="TEST DISC", udf=False):
    src = ROOT / "isosrc" / name
    for path, data in layout.items():
        f = src / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    iso = ROOT / f"{name}.iso"
    args = ["genisoimage", "-quiet", "-V", label, "-o", str(iso)] + (["-udf"] if udf else ["-r", "-J"]) + [str(src)]
    subprocess.run(args, check=True, capture_output=True)
    return str(iso)


pytestmark = needs("genisoimage", "isoinfo")


def test_dvd_video():
    assert asyncio.run(detect.detect(make_iso("dvd", {"VIDEO_TS/VIDEO_TS.IFO": b"x"}))) == "video"


@needs("7z")
def test_blu_ray_udf():
    iso = make_iso("bd", {"BDMV/index.bdmv": b"x", "BDMV/STREAM/00000.m2ts": b"\0" * 4096}, udf=True)
    assert asyncio.run(detect.detect(iso)) == "video"


def test_data_disc():
    assert asyncio.run(detect.detect(make_iso("data", {"docs/readme.txt": b"hi"}))) == "data"


def test_folder_named_like_video_deeper_down_is_still_data():
    assert asyncio.run(detect.detect(make_iso("nested", {"backup/VIDEO_TS/x.txt": b"x"}))) == "data"


def test_audio_cd(monkeypatch):
    # no udev info for an image file, so the cdparanoia fallback decides
    monkeypatch.setenv("FAKE_AUDIO_DEVS", "cd.iso")
    iso = make_iso("cd", {"x.txt": b"x"})
    assert asyncio.run(detect.detect(iso)) == "audio"


def test_unreadable_is_unknown():
    junk = ROOT / "junk.bin"
    junk.write_bytes(b"\0" * 65536)
    assert asyncio.run(detect.detect(str(junk))) in ("unknown", "data")


def test_dvd_or_blu_ray_without_visible_video_folders_goes_to_makemkv(monkeypatch):
    # Blu-rays use UDF 2.50, which the listing tools don't always read: a
    # missing BDMV isn't proof of a data disc, so MakeMKV gets to decide
    # (it hands discs with no titles back to the data ripper).
    iso = make_iso("bdlike", {"readme.txt": b"x"})
    monkeypatch.setattr(detect, "udev_props", lambda d: {"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_BD": "1"})
    assert asyncio.run(detect.detect(iso)) == "unknown"
    monkeypatch.setattr(detect, "udev_props", lambda d: {"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_CD": "1"})
    assert asyncio.run(detect.detect(iso)) == "data"


@pytest.mark.parametrize("props,expected", [
    ({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_CD": "1", "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO": "12"}, True),
    ({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_CD": "1", "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO": "0"}, False),
    ({"ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_DVD": "1", "ID_CDROM_MEDIA_TRACK_COUNT_AUDIO": "1"}, False),
])
def test_audio_tracks_from_udev(props, expected):
    assert asyncio.run(detect.has_audio_tracks("/dev/sr0", props)) is expected
