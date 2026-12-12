"""Data discs (no video or audio structure), handled per the datarip setting:
  iso    disc image with ddrescue or dd (dataripper = auto | ddrescue | dd)
  files  copy the files out (needs the disc mounted, or udisks2, or root)
  eject  just eject
"""

import asyncio
import os
import shutil
import stat
import tempfile
from pathlib import Path

import common
from common import LOGS_DIR, Status, log

SECTOR = 2048


def disc_size(drive):
    """Size of the disc in bytes (0 if unknown)."""
    try:
        fd = os.open(drive, os.O_RDONLY | os.O_NONBLOCK)
        try:
            return os.lseek(fd, 0, os.SEEK_END)
        finally:
            os.close(fd)
    except OSError:
        pass
    try:
        return int(Path(f"/sys/block/{Path(drive).name}/size").read_text()) * 512
    except (OSError, ValueError):
        return 0


def tree_size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def unread_bytes(mapfile):
    """Bytes ddrescue couldn't read, from its mapfile: comments, one status
    line, then "pos size status" blocks where "+" means finished."""
    bad, seen_status = 0, False
    try:
        lines = Path(mapfile).read_text().splitlines()
    except OSError:
        return 0
    for line in lines:
        if line.startswith("#") or not line.strip():
            continue
        if not seen_status:
            seen_status = True
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[2] != "+":
            bad += int(parts[1], 0)
    return bad


def mount_point(drive):
    real = os.path.realpath(drive)
    try:
        for line in Path("/proc/self/mounts").read_text().splitlines():
            src, target = line.split()[:2]
            if os.path.realpath(src) == real:
                return target.replace("\\040", " ")
    except OSError:
        pass
    return None


async def watch_size(status, path, total, task):
    """Update the dashboard from the output's size until task finishes."""
    while not task.done():
        await asyncio.wait({task}, timeout=3)
        done = await asyncio.to_thread(tree_size, path) if os.path.exists(path) else 0
        status.update(overall_pct=round(min(100.0, done / total * 100), 1) if total else None,
                      current_op=f"Copied {common.human(done)}" + (f" of {common.human(total)}" if total else ""))


async def image(drive, ripper, out, retries, status, logfile):
    """(exit code, unread bytes, mapfile or None)."""
    total = await asyncio.to_thread(disc_size, drive)
    if ripper == "ddrescue":
        mapfile = out.with_suffix(".mapfile")
        # one fast pass skipping bad areas, then `retries` passes over what's left
        task = asyncio.create_task(common.run("ddrescue", "-b", str(SECTOR), "-r", str(retries),
                                              drive, str(out), str(mapfile), log_to=logfile))
        await watch_size(status, str(out), total, task)
        code = task.result()
        bad = unread_bytes(mapfile)
        if code == 0 and bad == 0:
            mapfile.unlink(missing_ok=True)
            mapfile = None
        return code, bad, mapfile
    # dd: keep going past unreadable sectors, writing zeros in their place
    with tempfile.NamedTemporaryFile("w+", suffix=".dd") as err:
        task = asyncio.create_task(_dd(drive, out, err.name))
        await watch_size(status, str(out), total, task)
        code = task.result()
        text = Path(err.name).read_text(errors="replace")
    with open(logfile, "a") as f:
        f.write(text)
    bad = text.count("error reading") * SECTOR
    # dd exits non-zero after read errors even with noerror: that's
    # "incomplete", not "failed".
    return (0 if bad else code), bad, None


async def _dd(drive, out, errfile):
    with open(errfile, "wb") as err:
        proc = await asyncio.create_subprocess_exec(
            "dd", f"if={drive}", f"of={out}", f"bs={SECTOR}", "conv=noerror,sync",
            stdout=asyncio.subprocess.DEVNULL, stderr=err, stdin=asyncio.subprocess.DEVNULL)
        return await proc.wait()


async def mount(drive, logfile):
    """(mount point, how we mounted it: None / "udisks" / "mount")."""
    mnt = mount_point(drive)
    if mnt:
        return mnt, None
    if common.have("udisksctl"):
        if await common.run("udisksctl", "mount", "-b", drive, "--no-user-interaction", "-o", "ro",
                            log_to=logfile) == 0:
            mnt = mount_point(drive)
            if mnt:
                return mnt, "udisks"
    if os.geteuid() == 0:
        mnt = tempfile.mkdtemp(prefix="ultimaterip-")
        if await common.run("mount", "-o", "ro", drive, mnt, log_to=logfile) == 0:
            return mnt, "mount"
        os.rmdir(mnt)
    return None, None


async def unmount(drive, mnt, how, logfile):
    if how == "udisks":
        await common.run("udisksctl", "unmount", "-b", drive, "--no-user-interaction", log_to=logfile)
    elif how == "mount":
        if await common.run("umount", mnt, log_to=logfile) == 0:
            os.rmdir(mnt)


def copy_files(src, dest, logfile):
    """Copy everything, carrying on past unreadable files. Returns how many
    files couldn't be read."""
    failed = []
    try:
        shutil.copytree(src, dest, dirs_exist_ok=True, symlinks=True)
    except shutil.Error as e:
        failed = e.args[0]
    # files on optical media are read-only; make the copy manageable
    for root, dirs, files in os.walk(dest):
        for name in dirs + files:
            p = os.path.join(root, name)
            try:
                if not os.path.islink(p):
                    os.chmod(p, os.stat(p).st_mode | stat.S_IWUSR)
            except OSError:
                pass
    if failed:
        with open(logfile, "a") as f:
            for src_path, _, why in failed:
                f.write(f"couldn't copy {src_path}: {why}\n")
    return len(failed)


async def rip(drive):
    mode = common.setting("datarip", "iso")
    ripper = common.setting("dataripper", "auto")
    retries = common.int_setting("ddrescueretries", 3)
    outdir = common.output_dir()
    datadir = common.expand_home(common.setting("datadir")) or os.path.join(outdir, "data")
    media = common.media_name(common.udev_props(drive))
    label = common.safe_name(common.disc_label(drive), "DataDisc")
    stamp = common.now_stamp()
    name = f"{label}_-_{stamp}"
    log_name = f"{stamp}_{label}_data.log"
    logfile = LOGS_DIR / log_name
    status = Status(drive)

    async def fail(why):
        log.error("%s: %s", drive, why)
        await common.slack(f":x: Data {media} in `{drive}` not ripped: {why}")
        if status.path.exists():
            status.update(status="failed", end_time=common.now_iso(), error=why)
        await common.eject(drive)
        return "failed"

    if mode == "eject":
        log.info("%s: data %s (%s), datarip=eject, ejecting", drive, media, label)
        await common.eject(drive)
        return "skipped"
    if mode not in ("iso", "files"):
        return await fail(f"unknown datarip={mode} (use iso, files or eject)")
    if not outdir or not os.path.isdir(outdir):
        return await fail("the output folder doesn't exist")
    try:
        os.makedirs(datadir, exist_ok=True)
    except OSError:
        return await fail(f"can't create {datadir}")

    if mode == "iso":
        if ripper == "auto":
            ripper = "ddrescue" if common.have("ddrescue") else "dd"
        elif ripper == "ddrescue" and not common.have("ddrescue"):
            return await fail("dataripper=ddrescue but ddrescue isn't installed (apt install gddrescue), "
                              "or set dataripper=auto")
        elif ripper not in ("ddrescue", "dd"):
            return await fail(f"unknown dataripper={ripper} (use auto, ddrescue or dd)")
        subtitle = f"Data {media} → ISO ({ripper})"
    else:
        subtitle = f"Data {media} → files"

    status.path.unlink(missing_ok=True)  # may hold a video rip that handed over to us
    status.start(kind="data", drive=drive, title=label, subtitle=subtitle, log_file=log_name,
                 progress_file="", current_op="Starting", overall_pct=0)
    log.info("%s: data %s (%s): %s", drive, media, label, subtitle)
    await common.slack(f"Starting rip of data {media} *{label}* on `{drive}` ({subtitle})")

    mapfile = None
    if mode == "iso":
        out = Path(datadir) / f"{name}.iso"
        code, bad, mapfile = await image(drive, ripper, out, retries, status, logfile)
    else:
        mnt, how = await mount(drive, logfile)
        if not mnt:
            return await fail("couldn't mount the disc to copy files (install udisks2, run as root, "
                              "or set datarip=iso)")
        out = Path(datadir) / name
        out.mkdir(parents=True, exist_ok=True)
        total = await asyncio.to_thread(tree_size, mnt)
        task = asyncio.create_task(asyncio.to_thread(copy_files, mnt, str(out), logfile))
        await watch_size(status, str(out), total, task)
        unreadable = task.result()
        code, bad = 0, (-1 if unreadable else 0)  # -1: unknown amount, some files unreadable
        await unmount(drive, mnt, how, logfile)

    result = "failed" if code != 0 else ("incomplete" if bad != 0 else "complete")
    status.finish(result, code, output=str(out), bad_bytes=bad, current_op=None)

    if result == "complete":
        log.info("%s: data rip finished: %s", drive, out)
        await common.slack(f"Data rip finished for *{label}* on `{drive}`: `{out}`")
    elif result == "incomplete":
        what = (f"{bad // SECTOR} unreadable sectors ({bad // 1024} KB)" if bad > 0
                else "some files couldn't be read")
        if mapfile and mapfile.exists():
            what += f"; re-run ddrescue with `{mapfile}` to retry"
        log.warning("%s: data rip INCOMPLETE (%s): %s. See %s", drive, what, out, logfile)
        await common.slack(f":warning: Data rip INCOMPLETE for *{label}* on `{drive}`: {what}. Output: `{out}`")
    else:
        log.error("%s: DATA RIP FAILED (exit code %s). See %s", drive, code, logfile)
        await common.slack(f":x: Data rip FAILED for *{label}* on `{drive}` (exit code {code}). "
                           f"Check logs: `{logfile}`")
    await common.eject(drive)
    return result
