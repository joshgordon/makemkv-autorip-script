# MakeMKV-AutoRip-Script
A bash script for automatically ripping movies and TV shows using [MakeMKV](https://www.makemkv.com/).
It has been written with the focus on parallelization, so that you can rip from multiple drives at once.

Disks will automatically be ejected once they're finished and newly inserted disks will automatically be ripped with the predefined, global parameters in the settings.cfg file.

# Disclaimer
This script has only been tested on Ubuntu 20.04.01. Whilst it might work with other systems, I can't guarantee for it.

# Installation:
Install MakeMKV: [Linux Installation Docs](https://www.makemkv.com/forum/viewtopic.php?t=224)

The packages mentioned in their docs don't seem to be totally up to date, I recommend this bundle:
`apt-get install build-essential pkg-config libc6-dev libssl-dev libexpat1-dev libavcodec-dev libgl1-mesa-dev qtbase5-dev zlib1g-dev nasm libfdk-aac-dev sed wget curl tar setcd`

This set features the libavcodec, so keep you'd be best of installing MakeMKV with support for it (see "OPTIONAL: Building with latest libavcodec" and "with libfdk-aac support" in their [docs](https://www.makemkv.com/forum/viewtopic.php?t=224)).

It also includes some **necessary packages** for this script to run: `sed grep setcd`.
Make sure these are present on your system before running the script.

Start MakeMKVCon at least once before using this script: `/usr/bin/makemkvcon`.
This will make sure the necessary config files are being created properly and that the installation has succeeded.

Download the scripts and setting file to a directory of your choice and make the scripts executable.
Don't forget to adjust the settings.cfg file to your liking, especially the [license key](https://www.makemkv.com/forum/viewtopic.php?t=1053).
Then, just run the wrapper and you're good to go: `bash wrapper.sh`

Happy ripping!

# Audio CDs
Audio CDs are detected automatically and ripped to FLAC with [abcde](https://abcde.einval.com/) instead of MakeMKV.
Metadata (artist, album, track names, year, genre) is looked up on MusicBrainz, falling back to gnudb (CDDB). If `glyrc` is installed, cover art is downloaded and embedded too.

Files land in `musicdir` (default `<outputdir>/music`) as `Artist/Album/01 - Track.flac`, with compilations under `Various Artists/`.
Discs with no metadata match go to `Unknown Artist/Unknown Album <date>/`, so they don't overwrite each other.
Some CDs hide a track in the pregap before track 1 ("hidden track one audio"), which you can only reach by rewinding from the start of track 1. abcde doesn't rip it, so when track 1 starts more than a second into the disc, the pregap is ripped separately. If it isn't silent, it's saved as `00 - Hidden Track.flac` with the album's tags and cover art, and added to the playlist. Set `htoa=false` to skip this. Some drives can't read the pregap; they just log a warning.

Audio CDs are detected from udev's disc info (falling back to `cdparanoia -Q`), so detection works even before the audio tools are installed. Enhanced CDs (audio + data) are treated as audio CDs; DVDs, Blu-rays and data CDs still go to MakeMKV.

**Required packages:**
```
apt install abcde cdparanoia flac cd-discid wget libmusicbrainz-discid-perl libwebservice-musicbrainz-perl
apt install glyrc imagemagick   # optional, for cover art
```

Set `audiorip=false` in `settings.cfg` to turn this off (audio CDs are then just ejected). If abcde or another required tool is missing, the disc is ejected with an error naming what to install.

To rip a single audio CD by hand: `bash audiorip.sh /dev/sr0`.

# Data Discs
CDs, DVDs and Blu-rays without a video or audio structure (software, backups, photo discs, VCDs, which MakeMKV can't rip) are detected and handled according to `datarip`:

* `iso` (default): a disc image in `datadir` (default `<outputdir>/data`), made with the tool picked by `dataripper`:
  * `ddrescue` copies the readable areas first, then retries bad sectors `ddrescueretries` times. If sectors still can't be read, the rip is marked **Incomplete** and the `.mapfile` is kept next to the ISO, so you can re-run `ddrescue -b 2048 -r3 /dev/srX <iso> <mapfile>` later to retry just the missing parts.
  * `dd` reads straight through, writing zeros for unreadable sectors (counted and reported, but not retried).
  * `auto` uses ddrescue when installed, dd otherwise.
* `files`: copies the files out. The disc has to be mountable: an existing mount, `udisksctl` (udisks2), or running as root.
* `eject`: just ejects.

**How discs are classified:** udev reports the media type and audio track count. For non-audio discs, the filesystem is listed without mounting (`isoinfo` for ISO9660, `7z` for the UDF used by Blu-rays) and checked for `VIDEO_TS`, `BDMV` or `HVDVD_TS`. If neither tool is installed, the disc goes to MakeMKV, and if MakeMKV finds no titles it's treated as data. You can run `bash detect_disc.sh /dev/sr0` to see what a disc is detected as.

**Packages:**
```
apt install gddrescue genisoimage p7zip-full   # ddrescue + reliable detection (all optional)
```

# Web Status Dashboard
The wrapper starts a live status dashboard at `http://<hostname>:<webport>` (default port 8080), configurable via `webport` in `settings.cfg`.

It shows active rips with per-title and overall progress bars, which title number is being saved out of how many total, current operation, elapsed time, and a history of recent completions. Updates are pushed in real time over a WebSocket.

**Required packages:**
```
apt install python3-fastapi uvicorn
```

## Multiple ripping stations (cluster mode)
If you have more than one ripping machine, their dashboards can be combined so any of them shows every drive on every host. This is off by default (`cluster=off`): a single machine works exactly as before and doesn't need any extra packages.

Each host keeps ripping into its own `logs/` and runs its own dashboard. In cluster mode the dashboards also share their status. Each card and history row shows which host it came from, there's one disk bar per output volume (hosts writing to the same NAS share one bar), and **Eject** is forwarded to the host that owns the drive. A host that stops reporting shows as offline, with its rips greyed out, and is forgotten after 5 minutes.

Give every host a unique `nodename` (the default is its hostname), then pick a mode:

**`cluster=peers`: a fixed list of dashboards, over WebSockets.** List the other dashboards in `clusterpeers`, e.g. `clusterpeers=ripper2:8080, ripper3:8080`. This dashboard connects to each one's `/ws/node` WebSocket and merges what they send. Peers only send their own rips, so you can:
* list every host on every host, so every dashboard shows everything, or
* list them on one machine only. That machine can even have no drives: run `python3 web_status.py` there on its own.

The hosts you list don't need cluster mode themselves (`cluster=off` is fine), but they do need the same `clustertoken` if one is set.
No extra packages are needed beyond what uvicorn already uses for WebSockets (`python3-websockets`). Without it, peers are polled over HTTP instead.

**`cluster=zmq`: automatic discovery over ZeroMQ.** Turn it on for every host and they find each other: each host broadcasts a small UDP beacon on the LAN (`clusterbeaconport`, default 5670), publishes its status on a ZeroMQ PUB socket (`clusterport`, default 5556), and subscribes to every host it hears from. Each status message also lists the hosts the sender can see, so a host that's only seeded with one other host (`clusterpeers=ripper1`) finds the rest from there. That covers routed networks and VLANs where broadcast doesn't reach. Use `clustername` to keep two clusters on one LAN apart.
Required: `apt install python3-zmq`. Open TCP `clusterport` and UDP `clusterbeaconport` between hosts.

**Security:** the dashboard has no login in either mode, the same as before. Anyone who can reach port 8080 can see the status and eject drives. Setting the same `clustertoken` on every host signs ZeroMQ messages (unsigned or wrongly signed ones are ignored) and makes `/ws/node` and `/api/node` refuse requests without the token. Keep the dashboard on a trusted network.

# Note
If you just want to rip a single disc with your predefined settings, you can call the autorip.sh-script directly, by passing the drive's location as an argument: `bash autorip.sh /dev/sr0`.
This will rip the disc the same way as with the wrapper, but just once, without all the sweet automation.

# Roadmap
* Automated install
* Custom naming schemes
* Check for dependencies
