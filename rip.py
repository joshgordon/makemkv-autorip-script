"""Rip whatever disc is in a drive: work out what it is, then hand it to the
right ripper."""

import common
import detect
import rip_audio
import rip_data
import rip_video
from common import log


async def rip_disc(drive):
    """Returns the result: complete, incomplete, failed or skipped."""
    disc_type = await detect.detect(drive)
    log.info("%s: disc type: %s", drive, disc_type)
    if disc_type == "audio":
        if not common.flag("audiorip", True):
            # MakeMKV can't read audio CDs, so don't hand it over: just eject.
            log.info("%s: audio CD, but audio CD ripping is turned off; ejecting", drive)
            await common.eject(drive)
            return "skipped"
        return await rip_audio.rip(drive)
    if disc_type == "data":
        return await rip_data.rip(drive)
    # video, or unknown: MakeMKV decides (and hands discs with no titles back
    # to the data ripper)
    return await rip_video.rip(drive, disc_type, rip_data.rip)
