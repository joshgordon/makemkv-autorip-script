"""Work out what kind of disc is in a drive.

  audio    audio tracks (audio CD, or Enhanced CD with a data session too)
  video    DVD-Video, Blu-ray (BDMV) or HD DVD folder structure
  data     readable filesystem without a video structure (includes VCDs,
           which MakeMKV can't rip)
  unknown  let MakeMKV decide: the filesystem couldn't be listed, or it's a
           DVD/Blu-ray whose listing didn't show video folders. Listing tools
           don't always read the UDF 2.50 that commercial Blu-rays use, so a
           missing BDMV there isn't proof of a data disc. MakeMKV hands discs
           with no video titles back to the data ripper.
"""

import re

from common import have, log, output, udev_props

VIDEO_DIRS = ("VIDEO_TS", "BDMV", "HVDVD_TS")

# isoinfo -f prints paths like /VIDEO_TS or /BDMV;1
_ISO_VIDEO = re.compile(r"^/({})(/|;|$)".format("|".join(VIDEO_DIRS)), re.I | re.M)
# 7z l prints a table whose last column is the path, e.g. "BDMV" or "BDMV/index.bdmv"
_7Z_VIDEO = re.compile(r"(^|\s)({})([/\\]|$)".format("|".join(VIDEO_DIRS)), re.I | re.M)
_TRACK_LINE = re.compile(r"^ +\d+\. ", re.M)
_VIDEO_MEDIA = ("ID_CDROM_MEDIA_DVD", "ID_CDROM_MEDIA_BD", "ID_CDROM_MEDIA_HDDVD")


def is_dvd_or_bd(props):
    return any(k.startswith(_VIDEO_MEDIA) for k in props)


async def has_audio_tracks(drive, props):
    """True/False, or None if there's no way to tell."""
    if props.get("ID_CDROM_MEDIA") == "1":
        if is_dvd_or_bd(props):
            return False
        try:
            return int(props.get("ID_CDROM_MEDIA_TRACK_COUNT_AUDIO", "0")) > 0
        except ValueError:
            return False
    if have("cdparanoia"):
        _, out = await output("cdparanoia", "-Q", "-d", drive, merge_stderr=True, timeout=60)
        return bool(_TRACK_LINE.search(out))
    return None


async def detect(drive):
    kind, why = await _detect(drive)
    log.info("%s: detected %s (%s)", drive, kind, why)
    return kind


async def _detect(drive):
    """(kind, reason)"""
    props = udev_props(drive)
    audio = await has_audio_tracks(drive, props)
    if audio:
        return "audio", "audio tracks"
    if audio is None:
        log.warning("%s: no udev media info and cdparanoia isn't installed; can't check for audio tracks", drive)

    # List the filesystem without mounting it. isoinfo reads ISO9660 (data CDs
    # and the bridge filesystem on DVDs); 7z also reads UDF 2.5 (Blu-rays).
    iso_says_data = False
    if have("isoinfo"):
        rc, listing = await output("isoinfo", "-f", "-i", drive, timeout=120)
        if rc == 0 and listing.strip():
            if _ISO_VIDEO.search(listing):
                return "video", "video folder in the ISO9660 listing"
            # Could still be a Blu-ray with an ISO9660 bridge: only trust
            # "data" if 7z can't look at the UDF side, or agrees.
            iso_says_data = True

    # 7z picks the ISO9660 bridge over UDF when a disc has both, so ask for UDF
    # first, then let it choose.
    seven_says_data = False
    for tool in ("7z", "7zz"):
        if have(tool):
            for args in (["-tudf"], []):
                rc, listing = await output(tool, "l", *args, drive, timeout=180)
                if rc == 0:
                    if _7Z_VIDEO.search(listing):
                        return "video", f"video folder in the {tool} listing"
                    seven_says_data = True
            break

    if not (iso_says_data or seven_says_data):
        if not (have("isoinfo") or have("7z") or have("7zz")):
            log.info("%s: install genisoimage and/or p7zip-full for data disc detection", drive)
        return "unknown", "couldn't list the filesystem"
    if is_dvd_or_bd(props):
        return "unknown", "DVD/Blu-ray with no video folder in the listing; MakeMKV will check"
    return "data", "filesystem without video folders"
