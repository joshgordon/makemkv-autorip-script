"""DVDs and Blu-rays with MakeMKV."""

import csv
import os
import re
import statistics
from pathlib import Path

import common
from common import LOGS_DIR, Status, log

# Copy-protected discs can carry hundreds of decoy titles. Spotting them:
DECOY_MIN_TITLES = 15      # more titles than this on the disc...
DECOY_MIN_LENGTH = 3600    # ...at least this many feature-length ones (seconds)...
DECOY_MIN_CLUSTER = 10
DECOY_MAX_CV = 0.1         # ...all within ~10% of each other's length


def makemkv_conf_path():
    return Path(common.user_home()) / ".MakeMKV" / "settings.conf"


def sync_license():
    """Put the license key from our settings into MakeMKV's own config."""
    key = common.setting("license")
    if not key:
        return
    conf = makemkv_conf_path()
    line = f'app_Key = "{key}"'
    try:
        lines = conf.read_text().splitlines()
    except FileNotFoundError:
        lines = []
    except OSError as e:
        log.warning("can't read %s: %s", conf, e)
        return
    new = [line if re.match(r"\s*app_Key\s*=", old) else old for old in lines]
    if line not in new:
        new.append(line)
    if new != lines:
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text("\n".join(new) + "\n")
        log.info("MakeMKV license key updated in %s", conf)


def _robot_fields(line):
    """'DRV:0,2,999,1,"BD-RE","LABEL","/dev/sr0"' -> ['0','2',...]"""
    return next(csv.reader([line.split(":", 1)[1]]))


async def makemkv_drive(drive):
    """(MakeMKV's index for this device, disc name MakeMKV reports) or (None, "")."""
    _, out = await common.output("makemkvcon", "--robot", "--noscan", "--cache=1", "info", "disc:9999",
                                 timeout=120)
    target = os.path.realpath(drive)
    for line in out.splitlines():
        if not line.startswith("DRV:"):
            continue
        try:
            f = _robot_fields(line)
        except (StopIteration, csv.Error):
            continue
        if len(f) >= 7 and f[6] and os.path.realpath(f[6]) == target:
            return int(f[0]), f[5]
    return None, ""


def looks_like_decoys(info):
    """True if MakeMKV's title list is a cluster of near-identical feature-length
    titles (copy-protection decoys): rip a decrypted backup instead."""
    lengths = []
    for m in re.finditer(r'^TINFO:\d+,9,\d+,"(\d+):(\d+):(\d+)"', info, re.M):
        h, mi, s = map(int, m.groups())
        if h * 3600 + mi * 60 + s > 0:
            lengths.append(h * 3600 + mi * 60 + s)
    # Only feature-length titles: extras and TV episodes (which top out
    # around 45-50 minutes) would otherwise hide the cluster.
    long_ones = [n for n in lengths if n >= DECOY_MIN_LENGTH]
    if len(long_ones) < DECOY_MIN_CLUSTER:
        return False
    mean = statistics.mean(long_ones)
    return statistics.stdev(long_ones) / mean < DECOY_MAX_CV


def title_count(info):
    counts = re.findall(r"^TCOUNT:(\d+)", info, re.M)
    return int(counts[-1]) if counts else None


def makemkv_args():
    args = []
    cache = common.setting("cache")
    if re.fullmatch(r"\d+", cache) and int(cache) > 0:
        args.append(f"--cache={cache}")
    if common.flag("debug", False):
        args.append("--debug")
    minlength = common.setting("minlength")
    args.append(f"--minlength={minlength}" if re.fullmatch(r"\d+", minlength) else "--minlength=0")
    return args


async def rip(drive, disc_type, rip_data):
    """Returns "complete", "failed", or whatever rip_data returns when the disc
    turns out to hold no video."""
    outdir = common.output_dir()
    if not outdir or not os.path.isdir(outdir):
        log.error("%s: the output folder %r doesn't exist", drive, outdir)
        await common.slack(f":x: Disc in `{drive}` not ripped: the output folder `{outdir}` doesn't exist")
        await common.eject(drive)
        return "failed"

    index, makemkv_name = await makemkv_drive(drive)
    if index is None:
        log.error("%s: MakeMKV doesn't list this drive (is makemkvcon installed and licensed?)", drive)
        await common.slack(f":x: Disc in `{drive}` not ripped: MakeMKV can't see the drive")
        await common.eject(drive)
        return "failed"

    label = common.safe_name(common.disc_label(drive) or makemkv_name, "Disc")
    stamp = common.now_stamp()
    dest = Path(outdir) / f"{label}_-_{stamp}"
    log_name = f"{stamp}_{label}.log"
    progress_name = f"{stamp}_{label}_progress.log"
    status = Status(drive)
    status.start(kind="video", drive=drive, title=label, log_file=log_name, progress_file=progress_name)
    log.info("%s: started ripping %s", drive, label)

    log.info("%s: scanning the disc's titles", drive)
    _, info = await common.output("makemkvcon", "--robot", "--minlength=0", "info", f"disc:{index}")
    count = title_count(info)
    if disc_type == "unknown" and count == 0:
        log.info("%s: MakeMKV found no video titles, treating it as a data disc", drive)
        return await rip_data(drive)

    await common.slack(f"Starting rip of *{label}* on `{drive}`")
    backup = bool(count and count > DECOY_MIN_TITLES and looks_like_decoys(info))
    if backup:
        log.info("%s: %s near-identical titles (copy-protection decoys); ripping a decrypted backup instead",
                 drive, count)

    common_args = [f"--messages={LOGS_DIR / log_name}", f"--progress={LOGS_DIR / progress_name}",
                   "--noscan", "--robot", *makemkv_args()]
    if backup:
        # backup creates the destination folder itself
        cmd = ["makemkvcon", "backup", "--decrypt", *common_args, f"disc:{index}", str(dest)]
    else:
        dest.mkdir(parents=True, exist_ok=True)
        cmd = ["makemkvcon", "mkv", *common_args, f"disc:{index}", "all", str(dest)]
    code = await common.run(*cmd)

    # makemkvcon exits 1 when some titles were skipped, which still counts.
    result = "complete" if code <= 1 else "failed"
    status.finish(result, code, output=str(dest))
    log_path = LOGS_DIR / log_name
    if result == "complete":
        log.info("%s: ripping finished (exit code %s), ejecting", drive, code)
        await common.slack(f"Ripping finished for *{label}* on `{drive}` (exit code {code})")
    else:
        log.error("%s: RIPPING FAILED (exit code %s), ejecting. See %s", drive, code, log_path)
        await common.slack(f":x: Ripping FAILED for *{label}* on `{drive}` (exit code {code}). "
                           f"Check logs: `{log_path}`")
        try:
            tail = "".join(log_path.read_text(errors="replace").splitlines(keepends=True)[-50:])
            await common.slack(f"```{tail}```")
        except OSError:
            pass
    await common.eject(drive)
    return result
