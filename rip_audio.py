"""Audio CDs to FLAC with abcde, tagged from MusicBrainz (gnudb/CDDB as a
fallback), plus "hidden track one audio" from the pregap when there is one."""

import array
import asyncio
import glob
import os
import re
import shutil
import sys
import time
import wave
from pathlib import Path

import common
from common import LOGS_DIR, Status, log

REQUIRED = ("abcde", "cdparanoia", "flac", "metaflac", "cd-discid", "wget")
SECTOR_BYTES = 2352        # CD audio: 1/75 s of 16-bit stereo
SECTORS_PER_SECOND = 75
WAV_HEADER = 44
SILENCE_PEAK = 32          # about -60 dBFS: quieter than this is silence

ABCDE_CONF = """\
# Generated for one rip by UltimateRip; regenerated every time.
CDROMREADERSYNTAX=cdparanoia
CDPARANOIAOPTS="--never-skip=40"
CDDBMETHOD=musicbrainz,cddb
CDDBURL="http://gnudb.gnudb.org/~cddb/cddb.cgi"
CDDBCOPYLOCAL=n
OUTPUTTYPE=flac
FLACENCODERSYNTAX=flac
FLACOPTS="-s -V -{level}"
ACTIONS={actions}
OUTPUTDIR="{musicdir}"
WAVOUTPUTDIR="{workdir}"
OUTPUTFORMAT='${{ARTISTFILE}}/${{ALBUMFILE}}/${{TRACKNUM}} - ${{TRACKFILE}}'
VAOUTPUTFORMAT='Various Artists/${{ALBUMFILE}}/${{TRACKNUM}} - ${{ARTISTFILE}} - ${{TRACKFILE}}'
ONETRACKOUTPUTFORMAT='${{ARTISTFILE}}/${{ALBUMFILE}}/${{ALBUMFILE}}'
VAONETRACKOUTPUTFORMAT='Various Artists/${{ALBUMFILE}}/${{ALBUMFILE}}'
PLAYLISTFORMAT='${{ARTISTFILE}}/${{ALBUMFILE}}/${{ALBUMFILE}}.m3u'
VAPLAYLISTFORMAT='Various Artists/${{ALBUMFILE}}/${{ALBUMFILE}}.m3u'
PADTRACKS=y
MAXPROCS=2
EJECTCD=n
INTERACTIVE=n

# abcde's config is shell, so these hooks are too. Keep spaces in names; drop
# only characters that are unsafe on common filesystems.
mungefilename () {{
	echo "$@" | sed -e 's/^\\.*//' | tr -d ':><|*/\\\\"?[:cntrl:]'
}}
# Discs with no metadata match all come back as "Unknown Album"; make the
# folder unique so a second unknown disc doesn't overwrite the first.
mungealbumname () {{
	local a
	a="$(mungefilename "$@")"
	[ "$a" = "Unknown Album" ] && a="Unknown Album {stamp}"
	echo "$a"
}}
"""


async def read_toc(drive):
    """({track: length in sectors}, sector where track 1 starts)."""
    _, out = await common.output("cdparanoia", "-Q", "-d", drive, merge_stderr=True, timeout=60)
    tracks, pregap = {}, 0
    for m in re.finditer(r"^\s+(\d+)\.\s+(\d+)\s+\[[^\]]*\]\s+(\d+)", out, re.M):
        n, length, begin = int(m.group(1)), int(m.group(2)), int(m.group(3))
        tracks[n] = length
        if n == 1:
            pregap = begin
    return tracks, pregap


def wav_peak(path):
    """Loudest sample in a 16-bit WAV, or -1 if it can't be read."""
    try:
        with wave.open(str(path)) as w:
            peak = 0
            while True:
                frames = w.readframes(SECTORS_PER_SECOND * 60)
                if not frames:
                    return peak
                a = array.array("h", frames)
                if sys.byteorder == "big":
                    a.byteswap()
                peak = max(peak, *(abs(x) for x in a))
    except Exception:
        return -1


async def rip_pregap(drive, pregap, workdir, logfile, status):
    """Path of a non-silent hidden track WAV, or None."""
    if not common.flag("htoa", True) or pregap < SECTORS_PER_SECOND:
        return None  # a pregap under a second is just the normal gap
    log.info("%s: track 1 starts at sector %s, checking the pregap for a hidden track", drive, pregap)
    status.update(current_op="Reading hidden track (pregap)")
    wav = workdir / "htoa.wav"
    # cdparanoia span "0" is track 0: from sector 0 up to the start of track 1.
    if await common.run("cdparanoia", "-d", drive, "--", "0", str(wav), log_to=logfile) != 0:
        log.warning("%s: the drive couldn't read the pregap, skipping the hidden track (see %s)", drive, logfile)
        wav.unlink(missing_ok=True)
        return None
    expected = pregap * SECTOR_BYTES + WAV_HEADER
    size = wav.stat().st_size if wav.exists() else 0
    peak = await asyncio.to_thread(wav_peak, wav)
    if size > expected + SECTOR_BYTES * SECTORS_PER_SECOND:
        # Much more than the pregap: this cdparanoia read something else.
        log.warning("%s: the pregap read returned %s bytes (expected about %s), skipping the hidden track",
                    drive, size, expected)
    elif peak < 0:
        log.warning("%s: couldn't read the pregap WAV, skipping the hidden track", drive)
    elif peak <= SILENCE_PEAK:
        log.info("%s: the pregap is silent, no hidden track", drive)
    else:
        log.info("%s: found a hidden track (%ss in the pregap)", drive, pregap // SECTORS_PER_SECOND)
        return wav
    wav.unlink(missing_ok=True)
    return None


def _album_title(tmp, status_lines):
    choices = [line.split("=", 1)[1] for line in status_lines if line.startswith("cddb-choice=")]
    if not choices:
        return None
    try:
        with open(os.path.join(tmp, "cddbread." + choices[-1]), errors="replace") as f:
            for line in f:
                if line.startswith("DTITLE="):
                    t = line[7:].strip()
                    return "Unknown Audio CD" if t == "Unknown Artist / Unknown Album" else t.replace(" / ", " - ", 1)
    except OSError:
        pass
    return None


def progress(workdir, tracks):
    """Dashboard fields from abcde's work folder (its status file and the WAV
    being read), or None before abcde has created it."""
    dirs = glob.glob(os.path.join(workdir, "abcde.*"))
    if not dirs or not os.path.isdir(dirs[0]):
        return None
    tmp = dirs[0]
    try:
        with open(os.path.join(tmp, "status"), errors="replace") as f:
            lines = [line.strip() for line in f]
    except OSError:
        return None
    total = len(tracks)
    read = {int(m.group(1)) for line in lines if (m := re.fullmatch(r"readtrack-(\d+)", line))}
    encoded = {int(m.group(1)) for line in lines if (m := re.fullmatch(r"encodetrack-(\d+)", line))}
    pending = sorted(set(tracks) - read)
    track_pct, current, op = None, None, None
    if pending:
        current = pending[0]
        op = f"Reading track {current}"
        track_pct = 0.0
        for name in (f"track{current}.wav", f"track{current:02d}.wav"):
            p = os.path.join(tmp, name)
            if os.path.exists(p):
                expected = tracks[current] * SECTOR_BYTES + WAV_HEADER
                track_pct = round(min(100.0, os.path.getsize(p) / expected * 100), 1)
                break
    elif total:
        current, op = total, "Encoding and tagging"
    elif "cddb-choice" not in " ".join(lines):
        op = "Looking up metadata"
    overall = None
    if total:
        partial = (track_pct or 0) / 100 if pending else 0
        # reading is most of the time; encoding the rest
        overall = round(((len(read) + partial) * 0.85 + len(encoded) * 0.15) / total * 100, 1)
    fields = {"current_op": op, "overall_op": f"Encoded {len(encoded)} of {total} tracks" if total else None,
              "track_current": current, "track_total": total or None,
              "track_pct": track_pct, "overall_pct": overall}
    title = _album_title(tmp, lines)
    if title:
        fields["title"] = title
    return fields


async def _tag(f, name):
    _, out = await common.output("metaflac", f"--show-tag={name}", str(f))
    return out.strip().split("=", 1)[1] if "=" in out else ""


async def save_hidden_track(drive, wav, musicdir, started, discid, level, workdir, logfile):
    """Encode the pregap next to this disc's track 1, with its album tags and
    cover. Track 1 is found by the CDDB disc ID abcde writes into each file, so
    a rip finishing on another drive can't be mistaken for it."""
    def new_flacs():
        out = []
        for p in Path(musicdir).rglob("*.flac"):
            try:
                if p.stat().st_mtime >= started:
                    out.append(p)
            except OSError:
                pass
        return out
    candidates = await asyncio.to_thread(new_flacs)
    track1 = None
    for f in candidates:
        if await _tag(f, "CDDB") == discid and re.fullmatch(r"0*1", await _tag(f, "TRACKNUMBER")):
            track1 = f
            break
    if not track1:
        log.warning("%s: couldn't find track 1's file to put the hidden track next to; skipping it", drive)
        return None
    out = track1.parent / "00 - Hidden Track.flac"
    _, tags = await common.output("metaflac", "--export-tags-to=-", str(track1))
    keep = [line for line in tags.splitlines() if line and not re.match(r"(?i)(TITLE|TRACKNUMBER)=", line)]
    tagfile = workdir / "htoa.tags"
    tagfile.write_text("\n".join([*keep, "TITLE=Hidden Track", "TRACKNUMBER=0"]) + "\n")
    if (await common.run("flac", "-s", f"-{level}", "-o", str(out), str(wav), log_to=logfile) != 0
            or await common.run("metaflac", f"--import-tags-from={tagfile}", str(out), log_to=logfile) != 0):
        log.warning("%s: encoding the hidden track failed (see %s)", drive, logfile)
        out.unlink(missing_ok=True)
        return None
    cover = workdir / "cover"
    if await common.run("metaflac", f"--export-picture-to={cover}", str(track1)) == 0:
        await common.run("metaflac", f"--import-picture-from={cover}", str(out), log_to=logfile)
    # Put it first in the album playlist, when that lists bare file names.
    for m3u in track1.parent.glob("*.m3u"):
        text = m3u.read_text(errors="replace")
        if "/" not in text:
            m3u.write_text(out.name + "\n" + text)
    log.info("%s: saved the hidden track as %s", drive, out)
    return out


async def rip(drive):
    level = common.setting("flaccompression")
    level = level if re.fullmatch(r"[0-8]", level) else "8"

    missing = [t for t in REQUIRED if not common.have(t)]
    if missing:
        msg = (f"Audio CD in {drive} not ripped: missing {' '.join(missing)}. "
               "Install them (see the settings page) or turn off audio CD ripping.")
        log.error("%s: %s", drive, msg)
        await common.slack(f":x: {msg}")
        await common.eject(drive)
        return "failed"
    outdir = common.output_dir()
    if not outdir or not os.path.isdir(outdir):
        log.error("%s: the output folder %r doesn't exist", drive, outdir)
        await common.eject(drive)
        return "failed"
    musicdir = common.expand_home(common.setting("musicdir")) or os.path.join(outdir, "music")
    try:
        os.makedirs(musicdir, exist_ok=True)
    except OSError as e:
        log.error("%s: can't create %s: %s", drive, musicdir, e)
        await common.eject(drive)
        return "failed"

    name = Path(drive).name
    stamp = common.now_stamp()
    log_name = f"{stamp}_AudioCD_{name}.log"
    logfile = LOGS_DIR / log_name
    # abcde stages WAVs (~700 MB a disc) here; one folder per drive so parallel
    # rips don't collide, cleared first so a stale run isn't resumed.
    workdir = Path(outdir) / ".audiorip-work" / name
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)

    tracks, pregap = await read_toc(drive)
    _, discid = await common.output("cd-discid", drive)
    discid = discid.split(" ")[0].strip()
    actions = "cddb,read,encode,tag,move,playlist,clean"
    if common.have("glyrc"):
        actions = "cddb,getalbumart,embedalbumart,read,encode,tag,move,playlist,clean"
    conf = workdir.with_name(name + ".conf")
    conf.write_text(ABCDE_CONF.format(level=level, actions=actions, musicdir=musicdir,
                                      workdir=workdir, stamp=stamp))

    status = Status(drive)
    status.start(kind="audio", drive=drive, title="Audio CD", subtitle="Audio CD → FLAC",
                 log_file=log_name, progress_file="")
    log.info("%s: audio CD, ripping to FLAC in %s", drive, musicdir)
    await common.slack(f"Starting audio CD rip on `{drive}`")

    htoa = await rip_pregap(drive, pregap, workdir, logfile, status)
    started = time.time()

    with open(logfile, "ab") as lf:
        proc = await asyncio.create_subprocess_exec(
            "abcde", "-N", "-c", str(conf), "-d", drive,
            stdout=lf, stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL)
        waiter = asyncio.create_task(proc.wait())
        while not waiter.done():
            await asyncio.wait({waiter}, timeout=2)
            fields = await asyncio.to_thread(progress, workdir, tracks)
            if fields:
                status.update(**fields)
        code = waiter.result()

    errors = "".join(Path(p).read_text(errors="replace") for p in glob.glob(str(workdir / "abcde.*" / "errors")))
    result = "complete" if code == 0 and not errors.strip() else "failed"
    if errors.strip():
        with open(logfile, "a") as f:
            f.write(f"\n--- abcde errors ---\n{errors}\n")

    hidden = None
    if result == "complete" and htoa:
        hidden = await save_hidden_track(drive, htoa, musicdir, started, discid, level, workdir, logfile)

    status.finish(result, code)
    album = status.get("title", "Audio CD")
    if result == "complete":
        log.info("%s: audio CD rip finished (%s), ejecting", drive, album)
        extra = " (plus a hidden track before track 1)" if hidden else ""
        await common.slack(f"Audio CD rip finished for *{album}* on `{drive}`{extra}")
        shutil.rmtree(workdir, ignore_errors=True)
        conf.unlink(missing_ok=True)
    else:
        # Leave the work folder for inspection; the next rip clears it.
        log.error("%s: AUDIO CD RIP FAILED (exit code %s), ejecting. See %s", drive, code, logfile)
        await common.slack(f":x: Audio CD rip FAILED for *{album}* on `{drive}` (exit code {code}). "
                           f"Check logs: `{logfile}`")
    await common.eject(drive)
    return result
