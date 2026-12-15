"""Detection on a real drive, with the tools faked: the cases that need udev
and a block device, which image files can't stand in for."""

import asyncio

import detect


JAR_LISTING = """
Listing archive: /dev/sr1

--
Path = /dev/sr1
Type = zip
Offset = 1234567

   Date      Time    Attr         Size   Compressed  Name
------------------- ----- ------------ ------------  ------------------------
2014-06-26 10:17:56 .R..A          460          299  zf.class
"""


def test_7z_listing_must_be_of_a_disc_filesystem():
    assert detect.seven_zip_disc_listing("Path = /dev/sr1\nType = Udf\n")
    assert detect.seven_zip_disc_listing("Path = x.iso\nType = Iso\n")
    assert not detect.seven_zip_disc_listing(JAR_LISTING)
    assert not detect.seven_zip_disc_listing("")


def fake_tools(monkeypatch, props_seq):
    """A block device whose filesystem isoinfo and 7z -tudf can't read, where
    plain 7z finds a JAR inside the disc (a Blu-ray with BD-J menus).
    udev_props returns each of props_seq in turn, then the last forever."""
    calls = []

    def props(_drive):
        calls.append(1)
        return dict(props_seq[min(len(calls), len(props_seq)) - 1])

    async def output(*args, **_kw):
        if args[0] == "7z" and "-tudf" not in args:
            return 0, JAR_LISTING
        return (0, "") if args[0] == "udevadm" else (1, "")

    async def no_sleep(_s):
        pass

    monkeypatch.setattr(detect, "udev_props", props)
    monkeypatch.setattr(detect, "output", output)
    monkeypatch.setattr(detect, "have", lambda tool: tool in ("isoinfo", "7z", "udevadm"))
    monkeypatch.setattr(detect, "is_block_device", lambda _d: True)
    monkeypatch.setattr(detect.asyncio, "sleep", no_sleep)
    return calls


BD = {"ID_CDROM": "1", "ID_CDROM_MEDIA": "1", "ID_CDROM_MEDIA_BD": "1"}


def test_blu_ray_whose_7z_listing_is_an_embedded_jar_goes_to_makemkv(monkeypatch):
    fake_tools(monkeypatch, [BD])
    assert asyncio.run(detect.detect("/dev/sr1")) == "unknown"


def test_waits_for_udev_to_identify_the_media(monkeypatch):
    # The drive reports the disc ready before udev's cdrom_id has run, so the
    # first reads say nothing about the media.
    calls = fake_tools(monkeypatch, [{"ID_CDROM": "1"}, {"ID_CDROM": "1"}, BD])
    props = asyncio.run(detect.media_props("/dev/sr1"))
    assert props == BD and len(calls) == 3


def test_media_udev_never_identifies_goes_to_makemkv(monkeypatch):
    fake_tools(monkeypatch, [{"ID_CDROM": "1"}])
    monkeypatch.setattr(detect, "MEDIA_WAIT", 0)
    # even if a listing tool had called it data
    monkeypatch.setattr(detect, "seven_zip_disc_listing", lambda _l: True)
    assert asyncio.run(detect.detect("/dev/sr1")) == "unknown"
