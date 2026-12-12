#!/usr/bin/python3
"""UltimateRip: rips every disc put into any optical drive.

  ultimaterip                 run the service: dashboard + watch every drive
  ultimaterip rip /dev/sr0    rip the disc in one drive now, then exit
  ultimaterip detect /dev/sr0 say what kind of disc is in a drive
"""

import argparse
import asyncio
import logging
import socket
import sys


def setup_logging():
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(name)s: %(message)s", stream=sys.stdout)


def serve():
    import common
    import drives
    import rip
    import rip_video
    import web_status
    from common import log

    rip_video.sync_license()
    scheme = "https" if web_status.TLS else "http"
    url = f"{scheme}://{socket.gethostname()}:{web_status.read_webport()}"

    async def startup(found):
        names = " ".join(f"`{d}`" for d in found) or "none yet"
        await common.slack(f"UltimateRip started on `{socket.gethostname()}`. Monitoring drives: {names} "
                           f"Dashboard: {url}")
        if common.flag("autoeject", True):
            # open every tray to show we're up and ready for discs
            await asyncio.gather(*(manager.drives.eject(d) for d in found))

    manager = drives.DriveManager(rip.rip_disc)
    web_status.background.append(lambda: manager.run(startup))
    log.info("status dashboard: %s", url)
    web_status.serve()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ultimaterip", description="Rip every disc put into any optical drive.")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("rip", help="rip the disc in one drive now, then exit")
    p.add_argument("drive")
    p = sub.add_parser("detect", help="say what kind of disc is in a drive")
    p.add_argument("drive")
    args = parser.parse_args(argv)
    setup_logging()

    if args.command is None:
        serve()
        return 0
    if args.command == "detect":
        import detect
        print(asyncio.run(detect.detect(args.drive)))
        return 0
    if args.command == "rip":
        import drives
        import rip
        state = drives.backend().status(args.drive)
        if state != drives.DISC_OK:
            print(f"[ERROR] {args.drive}: no disc ready ({state})", file=sys.stderr)
            return 1
        result = asyncio.run(rip.rip_disc(args.drive))
        return 0 if result in ("complete", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
