import json

import pytest

import config
import driveinfo


def test_drives_are_listed_with_their_state(fake_drives):
    fake_drives.add("/dev/sr0", serial="AAA", state="tray-open")
    fake_drives.add("/dev/sr1", serial="BBB", state="no-disc")
    d = driveinfo.snapshot([])
    assert [(x["device"], x["id"], x["state"]) for x in d] == [
        ("/dev/sr0", "serial:AAA", "tray-open"), ("/dev/sr1", "serial:BBB", "no-disc")]
    assert d[0]["model"] == "PIONEER BD-RW" and d[0]["name"] is None


def test_a_ripping_drive_is_not_polled(fake_drives):
    fake_drives.add("/dev/sr0", serial="AAA", state="disc-ok")
    d = driveinfo.snapshot([{"drive": "/dev/sr0", "title": "Movie", "overall_pct": 40.0}])
    assert (d[0]["state"], d[0]["title"], d[0]["pct"]) == ("ripping", "Movie", 40.0)
    assert fake_drives.polled == []


def test_ids_fall_back_to_the_port_then_the_device(fake_drives):
    fake_drives.add("/dev/sr0", port="pci-0000:00:14.0-usb-0:2:1.0-scsi-0:0:0:0")
    fake_drives.add("/dev/sr1")
    ids = [x["id"] for x in driveinfo.snapshot([])]
    assert ids == ["port:pci-0000:00:14.0-usb-0:2:1.0-scsi-0:0:0:0", "dev:/dev/sr1"]


def test_identical_serials_are_told_apart_by_port(fake_drives):
    # some USB enclosures report the same serial number for every drive
    fake_drives.add("/dev/sr0", serial="SAME", port="usb-1")
    fake_drives.add("/dev/sr1", serial="SAME", port="usb-2")
    assert [x["id"] for x in driveinfo.snapshot([])] == ["port:usb-1", "port:usb-2"]


def test_names_and_order_follow_the_drive_not_the_device_name(fake_drives):
    fake_drives.add("/dev/sr0", serial="AAA")
    fake_drives.add("/dev/sr1", serial="BBB")
    fake_drives.add("/dev/sr2", serial="CCC")
    driveinfo.save_layout(["serial:CCC", "serial:AAA", "serial:BBB"],
                          {"serial:AAA": "Middle", "serial:CCC": "  Top\tshelf "})
    d = driveinfo.snapshot([])
    assert [(x["device"], x["name"]) for x in d] == [("/dev/sr2", "Top shelf"), ("/dev/sr0", "Middle"),
                                                     ("/dev/sr1", None)]
    # after a reboot (fresh process) the kernel numbers them differently
    driveinfo._ident.clear()
    fake_drives.props = {"/dev/sr0": fake_drives.props["/dev/sr2"], "/dev/sr1": fake_drives.props["/dev/sr0"],
                         "/dev/sr2": fake_drives.props["/dev/sr1"]}
    d = driveinfo.snapshot([])
    assert [(x["device"], x["name"]) for x in d] == [("/dev/sr0", "Top shelf"), ("/dev/sr1", "Middle"),
                                                     ("/dev/sr2", None)]


def test_unordered_drives_go_last_in_device_order(fake_drives):
    for n, serial in enumerate(["A", "B", "C"]):
        fake_drives.add(f"/dev/sr{n}", serial=serial)
    driveinfo.save_layout(["serial:B"], {})
    assert [x["device"] for x in driveinfo.snapshot([])] == ["/dev/sr1", "/dev/sr0", "/dev/sr2"]


def test_clearing_a_name_and_keeping_others():
    driveinfo.save_layout([], {"serial:A": "Left", "serial:B": "Right"})
    layout = driveinfo.save_layout([], {"serial:A": ""})
    assert layout == {"serial:B": {"name": "Right"}}
    assert json.loads((config.STATE_DIR / "drives.json").read_text()) == layout


@pytest.mark.parametrize("order, names, message", [
    ("serial:A", {}, "order"),
    ([1, 2], {}, "order"),
    ([], ["x"], "names"),
    ([], {"serial:A": "x" * 41}, "at most 40"),
])
def test_bad_layouts_are_refused(order, names, message):
    with pytest.raises(ValueError, match=message):
        driveinfo.save_layout(order, names)


def test_control_characters_are_dropped_from_names():
    assert driveinfo.clean_name("Top\x00\x1b[31m drive\n") == "Top[31m drive"
