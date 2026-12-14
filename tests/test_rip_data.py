import asyncio
import json
import os
import stat

from pathlib import Path

import pytest

import rip_data
from conftest import ROOT, ejects, needs


@pytest.fixture
def image(settings, slack):
    """A data "disc": 1 MiB of patterned bytes."""
    drive = ROOT / "sr1"
    drive.write_bytes(bytes(range(256)) * 4096)
    settings(slackwebhook=slack.url)
    return str(drive)


def status(drive):
    return json.loads((ROOT / "logs" / f"status_{os.path.basename(drive)}.json").read_text())


@pytest.mark.parametrize("ripper", [pytest.param("ddrescue", marks=needs("ddrescue")), "dd"])
def test_iso_is_identical_to_the_disc(image, settings, slack, ripper):
    settings(slackwebhook=slack.url, dataripper=ripper)
    assert asyncio.run(rip_data.rip(image)) == "complete"
    isos = list((ROOT / "out" / "data").glob("*.iso"))
    assert len(isos) == 1 and isos[0].name.startswith("DataDisc_-_")
    assert isos[0].read_bytes() == Path(image).read_bytes()
    assert not list((ROOT / "out" / "data").glob("*.mapfile"))
    st = status(image)
    assert (st["status"], st["bad_bytes"], st["overall_pct"]) == ("complete", 0, 100.0)
    assert ripper in st["subtitle"]
    assert ejects() == [image]
    assert slack.messages[-1].startswith("Data rip finished")


def test_eject_mode(image, settings):
    settings(datarip="eject")
    assert asyncio.run(rip_data.rip(image)) == "skipped"
    assert ejects() == [image] and not (ROOT / "out" / "data").exists()


@pytest.mark.parametrize("values,message", [
    ({"datarip": "burn"}, "unknown datarip"),
    ({"dataripper": "magic"}, "unknown dataripper"),
])
def test_bad_settings_fail(image, settings, slack, values, message):
    settings(slackwebhook=slack.url, **values)
    assert asyncio.run(rip_data.rip(image)) == "failed"
    assert message in slack.messages[-1] and ejects() == [image]


def test_ddrescue_missing(image, settings, monkeypatch):
    settings(dataripper="ddrescue")
    monkeypatch.setattr(rip_data.common, "have", lambda t: False)
    assert asyncio.run(rip_data.rip(image)) == "failed"


def test_unread_bytes_from_a_mapfile(tmp_path):
    m = tmp_path / "map"
    m.write_text("# Mapfile\n# current_pos  current_status  current_pass\n0x0  +  1\n"
                 "#  pos  size  status\n0x00000000 0x00100000 +\n0x00100000 0x00001000 -\n"
                 "0x00101000 0x00000800 *\n0x00101800 0x00200000 +\n")
    assert rip_data.unread_bytes(m) == 0x1000 + 0x800
    assert rip_data.unread_bytes(tmp_path / "missing") == 0


def test_copy_files_carries_on_past_unreadable_files(tmp_path):
    src = tmp_path / "disc"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "a.txt").write_text("ok")
    os.mkfifo(src / "sub" / "unreadable")  # can't be copied, like a bad file
    (src / "sub" / "a.txt").chmod(0o444)
    (src / "sub").chmod(0o555)
    log = tmp_path / "log"
    assert rip_data.copy_files(str(src), str(tmp_path / "out"), log) == 1
    copied = tmp_path / "out" / "sub" / "a.txt"
    assert copied.read_text() == "ok"
    assert os.stat(copied).st_mode & stat.S_IWUSR  # made writable
    assert "unreadable" in log.read_text()


def test_disc_size_and_mount_point(tmp_path):
    f = tmp_path / "img"
    f.write_bytes(b"\0" * 12345)
    assert rip_data.disc_size(str(f)) == 12345
    assert rip_data.mount_point("proc") == "/proc"
    assert rip_data.mount_point(str(f)) is None
