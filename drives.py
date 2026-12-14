"""Optical drives: finding them, asking what's in the tray, and watching each
one for discs to rip.

Everything OS-specific is in a backend with three methods (list, status,
eject), so macOS or Windows support means adding a backend, not changing
the watcher.
"""

import asyncio
import errno
import fcntl
import glob
import os
import re
import sys
from typing import ClassVar

import common
from common import log

NO_INFO, NO_DISC, TRAY_OPEN, NOT_READY, DISC_OK, GONE = (
    "no-info", "no-disc", "tray-open", "not-ready", "disc-ok", "gone")


class LinuxDrives:
    """/dev/sr* devices, status via the kernel's CD-ROM ioctl (what setcd
    used), eject via the eject command (which also unmounts)."""

    CDROM_DRIVE_STATUS = 0x5326
    CDSL_CURRENT = 0x7FFFFFFF
    _CODES: ClassVar[dict] = {0: NO_INFO, 1: NO_DISC, 2: TRAY_OPEN, 3: NOT_READY, 4: DISC_OK}

    def list(self):
        return sorted(glob.glob("/dev/sr[0-9]*"), key=lambda d: int(re.sub(r"\D", "", d) or 0))

    def status(self, drive):
        try:
            fd = os.open(drive, os.O_RDONLY | os.O_NONBLOCK)
        except FileNotFoundError:
            return GONE
        except OSError as e:
            return GONE if e.errno in (errno.ENODEV, errno.ENXIO) else NO_INFO
        try:
            return self._CODES.get(fcntl.ioctl(fd, self.CDROM_DRIVE_STATUS, self.CDSL_CURRENT), NO_INFO)
        except OSError:
            return NO_INFO
        finally:
            os.close(fd)

    async def eject(self, drive):
        return await common.eject(drive)


def backend():
    if sys.platform.startswith("linux"):
        return LinuxDrives()
    raise SystemExit(f"Ripping isn't supported on {sys.platform} yet (the dashboard is: run web_status.py)")


class Watcher:
    """Polls one drive and rips each disc that's inserted, one at a time."""

    # how long to wait before polling again, per state
    DELAYS: ClassVar[dict] = {DISC_OK: 10, NOT_READY: 5, TRAY_OPEN: 5, NO_DISC: 15, NO_INFO: 5}
    QUIET_AFTER = 3  # stop repeating "tray open"/"tray empty" after this many

    def __init__(self, drive, drives, rip, poll_scale=1.0):
        self.drive = drive
        self.drives = drives
        self.rip = rip          # async callable(drive)
        self.scale = poll_scale
        self.ripping = False

    async def run(self):
        repeats = {}
        while True:
            state = await asyncio.to_thread(self.drives.status, self.drive)
            if state == GONE:
                log.warning("%s: drive disappeared, no longer watching it", self.drive)
                return
            if state == DISC_OK:
                repeats.clear()
                log.info("%s: disc is ready", self.drive)
                self.ripping = True
                try:
                    await self.rip(self.drive)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("%s: rip crashed, ejecting", self.drive)
                    await self.drives.eject(self.drive)
                finally:
                    self.ripping = False
            elif state == NOT_READY:
                log.info("%s: waiting for the drive to be ready", self.drive)
            elif state in (TRAY_OPEN, NO_DISC):
                n = repeats.get(state, 0)
                if n < self.QUIET_AFTER:
                    if state == TRAY_OPEN:
                        log.info("%s: tray is open", self.drive)
                    else:
                        log.warning("%s: tray is closed but empty", self.drive)
                repeats = {state: n + 1}
            else:
                log.error("%s: drive won't report its status, ejecting", self.drive)
                repeats.clear()
                await self.drives.eject(self.drive)
            await asyncio.sleep(self.DELAYS.get(state, 5) * self.scale)


class DriveManager:
    """Starts a Watcher for every drive, including ones plugged in later."""

    RESCAN = 30

    def __init__(self, rip, drives=None, poll_scale=1.0):
        self.drives = drives or backend()
        self.rip = rip
        self.scale = poll_scale
        self.tasks = {}

    def watching(self):
        return sorted(self.tasks)

    async def run(self, startup=None):
        """startup: async callable(list of drives) run once before watching,
        e.g. ejecting all trays and posting to Slack."""
        first = True
        while True:
            for drive, task in list(self.tasks.items()):
                if task.done():
                    del self.tasks[drive]
            found = [d for d in self.drives.list() if d not in self.tasks]
            if first:
                if found:
                    log.info("found drives: %s", ", ".join(found))
                else:
                    log.error("no optical drives (/dev/sr*) found; checking again every %ss", self.RESCAN)
                if startup:
                    await startup(found)
                first = False
            elif found:
                log.info("new drives: %s", ", ".join(found))
            for drive in found:
                w = Watcher(drive, self.drives, self.rip, self.scale)
                self.tasks[drive] = asyncio.create_task(w.run(), name=f"watch {drive}")
            await asyncio.sleep(self.RESCAN * self.scale)
