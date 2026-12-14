<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="static/logo.svg">
    <img src="static/logo-light.svg" alt="UltimateRip: disc extraction software" width="360">
  </picture>
</p>

# UltimateRip
*Formerly MakeMKV-AutoRip-Script.*

Automatically rips every disc you put into any of your optical drives: movies and TV shows to MKV with [MakeMKV](https://www.makemkv.com/), audio CDs to tagged FLAC, and data discs to ISO images.
Every drive is watched on its own, so several discs rip at the same time.

When a rip finishes, the disc is ejected, and the next one you insert starts on its own using your settings.

# Installation
**Debian/Ubuntu:** the easiest way is the package; see [Debian package](#debian-package) below.

**From a git checkout:**
1. Install MakeMKV ([Linux installation docs](https://www.makemkv.com/forum/viewtopic.php?t=224)) and run `makemkvcon` once, to check it works.
2. Install the dashboard's Python packages: `apt install python3-fastapi python3-uvicorn python3-itsdangerous udev eject`. Add the packages listed under [Audio CDs](#audio-cds) and [Data discs](#data-discs) for those disc types; the dashboard's settings page also shows what's missing.
3. Copy `settings-example.cfg` to `settings.cfg` and set at least `outputdir` and your [license key](https://www.makemkv.com/forum/viewtopic.php?t=1053). Most of this can also be done later on the settings page.
4. Run `python3 ultimaterip.py`. It starts the dashboard and watches every optical drive, including ones plugged in later.

Happy ripping!

**By hand:**
* `python3 ultimaterip.py rip /dev/sr0` rips the disc in one drive now, exactly as the service would, then exits. A running dashboard shows its progress too.
* `python3 ultimaterip.py detect /dev/sr0` says what kind of disc is in a drive.
* `python3 web_status.py` runs just the dashboard, without watching drives. This is useful on a machine that only shows other hosts in cluster mode.

UltimateRip is written in Python and runs on Linux. The dashboard, login, settings page and cluster mode run anywhere Python does; ripping itself uses Linux tools and the Linux CD-ROM interface.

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

To rip a single audio CD by hand: `python3 ultimaterip.py rip /dev/sr0`.

# Data Discs
CDs, DVDs and Blu-rays without a video or audio structure (software, backups, photo discs, VCDs, which MakeMKV can't rip) are detected and handled according to `datarip`:

* `iso` (default): a disc image in `datadir` (default `<outputdir>/data`), made with the tool picked by `dataripper`:
  * `ddrescue` copies the readable areas first, then retries bad sectors `ddrescueretries` times. If sectors still can't be read, the rip is marked **Incomplete** and the `.mapfile` is kept next to the ISO, so you can re-run `ddrescue -b 2048 -r3 /dev/srX <iso> <mapfile>` later to retry just the missing parts.
  * `dd` reads straight through, writing zeros for unreadable sectors (counted and reported, but not retried).
  * `auto` uses ddrescue when installed, dd otherwise.
* `files`: copies the files out. The disc has to be mountable: an existing mount, `udisksctl` (udisks2), or running as root.
* `eject`: just ejects.

**How discs are classified:** udev reports the media type and audio track count. For non-audio discs, the filesystem is listed without mounting (`isoinfo` for ISO9660, `7z` for the UDF used by Blu-rays) and checked for `VIDEO_TS`, `BDMV` or `HVDVD_TS`. If neither tool is installed, the disc goes to MakeMKV, and if MakeMKV finds no titles it's treated as data. You can run `python3 ultimaterip.py detect /dev/sr0` to see what a disc is detected as.

**Packages:**
```
apt install gddrescue genisoimage p7zip-full   # ddrescue + reliable detection (all optional)
```

# Web Status Dashboard
UltimateRip runs a live status dashboard at `http://<hostname>:<webport>` (default port 8080), configurable via `webport` in `settings.cfg`.

It shows active rips with per-title and overall progress bars, which title number is being saved out of how many total, current operation, elapsed time, and a history of recent completions. Updates are pushed in real time over a WebSocket.

**Required packages:**
```
apt install python3-fastapi uvicorn
```

## Drives
The dashboard shows a tile for every optical drive, whether or not it has a disc: empty, tray open, reading a disc, or ripping (with progress). Each tile has an **Eject** button, which becomes **Close** when the tray is open (slot-loading drives can't close themselves). Only ejecting a drive that's mid-rip asks first.

**Arrange** lets you name each drive ("Top left", "Blu-ray") and put the tiles in the order the drives sit on your shelf; **eject to find it** opens a tray so you can tell which is which. Names are stored against the drive's serial number (or the port it's plugged into, for drives that don't report one), not against `sr0`/`sr1`, so they stay right when the kernel numbers the drives differently after a reboot or replug. They're kept in `state/drives.json` on the host that owns the drives; in a cluster each host's drives are grouped together and arranging them is forwarded to that host, like ejects.

## Settings page
**Settings** (top right of the dashboard) shows three things, then every setting:
- **A setup checklist:** MakeMKV installed, license key set, output folder exists and is writable by the user the rips run as, drives found and accessible, audio tools present. Each problem comes with the command that fixes it. The dashboard shows a banner while anything on it would stop rips from working.
- **What this host can rip:** DVDs and Blu-rays, audio CDs, cover art, data discs and cluster modes, each marked ready or missing, with the `apt install` line for whatever's missing.
- **The drives found,** with their model names.

The settings are grouped by kind of rip. Each one shows whether its value comes from `settings.cfg`, was set on this page, or is the default. Changes are saved to `state/settings.local.cfg` (`/var/lib/ultimaterip/settings.local.cfg` in the package), which overrides `settings.cfg`. **reset** removes an override.

Most settings apply from the next disc. Ones read only at startup (license key, port, node name, cluster) are marked *restart*, and the page tells you when one needs it. The page edits the host you opened it on; in a cluster, open each host's own dashboard.

Settings need a login, because they include the cluster token and Slack webhook. On a host with no password yet, opening Settings asks you to create one first.

Secrets (the MakeMKV license key, Slack webhook URL and cluster token) are write-only on this page: it shows whether each is set, and you can type a new value or **clear** it, but the saved value is never sent to the browser. To see one, read the settings file on the host.

## Login
The dashboard has a single admin password. Until you set one, it works as it always has, with a banner saying anyone who can reach the page can eject drives. Click **Set a password** to create one.

Once a password is set:
- **Ejecting** a drive, arranging drives and changing settings need a login. Sessions last 30 days, and changing the password logs out every other session.
- **Watching** the dashboard stays open to anyone. Set `webpublic=false` to require a login for that too.
- **Guessing:** after 10 wrong passwords from one address, logins from it are refused for 5 minutes.

The password hash and the key that signs login cookies are stored in `state/settings.local.cfg` (`/var/lib/ultimaterip/settings.local.cfg` in the Debian package), which only the service user can read.

**Forgot the password?** Delete the `webpasswordhash=` line from that file, restart the dashboard, and set a new one.

With cluster mode, a dashboard that forwards an eject to another host authenticates with `clustertoken`, so set the same token on every host that has a password.

## HTTPS
Set `tls=on` (on the settings page, or in `settings.cfg`) and restart to serve the dashboard over HTTPS on the same port:
* **Your own certificate:** set `tlscert` and `tlskey` to PEM files the service user can read, for example from an internal CA or Let's Encrypt (DNS challenge).
* **No certificate:** with both empty, a self-signed one is generated once in `state/tls/` (`/var/lib/ultimaterip/tls` in the package). It covers the host name, `<host>.local` and the LAN address. Browsers will warn about it until you trust it. Delete the two files to make a new one, for example after renaming the host.

With HTTPS on, the login cookie is only sent over HTTPS, and the dashboard link in the log and Slack uses `https://`. A broken setup (missing or unreadable files, key not matching the certificate) stops the dashboard with a clear error rather than quietly falling back to HTTP.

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

**Security:** set the same `clustertoken` on every host.
* **`cluster=zmq`:** the token signs every message and **encrypts all cluster traffic**. ZeroMQ's CURVE keys are derived from the token, so there are no key files to copy around, and only hosts with the token can connect. Each host also announces its HTTPS certificate's fingerprint over this channel, so forwarded ejects work with self-signed certificates and are still protected against impersonation. While upgrading hosts one at a time, `clusterencrypt=false` lets old and new versions talk (signed but unencrypted).
* **`cluster=peers`:** the token guards `/ws/node` and `/api/node`. Traffic is only encrypted when the dashboards use HTTPS (`tls=on`): peers then connect with `wss://` and `https://`, and other hosts' certificates are checked against the system's CAs. For self-signed certificates set `clustertlsverify=false`, which keeps traffic encrypted but doesn't protect against impersonation, or use `cluster=zmq`. A peer listed as `https://host:port` or `http://host:port` uses that scheme; a bare `host:port` is assumed to match this host's `tls` setting.

# Debian package
On Debian and Ubuntu you can install UltimateRip from the project's apt repository at [ultimaterip.jmg.dev](https://ultimaterip.jmg.dev), which also has a landing page and a live demo of the dashboard, instead of a git checkout. The package pulls in every dependency except MakeMKV, runs as a systemd service, and updates with `apt upgrade`. It needs `python3-fastapi` 0.92 or newer, which Debian 12, Debian 13 and Ubuntu 24.04 all have; the test suite runs against each of them.

```
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://ultimaterip.jmg.dev/key.asc | sudo tee /etc/apt/keyrings/ultimaterip.asc >/dev/null
echo "deb [signed-by=/etc/apt/keyrings/ultimaterip.asc] https://ultimaterip.jmg.dev ./" \
  | sudo tee /etc/apt/sources.list.d/ultimaterip.list
sudo apt update && sudo apt install ultimaterip
```

Then:
1. Install MakeMKV ([see above](#installation)). `makemkvcon` must be on `PATH`. The package can't depend on it, because it isn't in Debian.
2. Edit `/etc/ultimaterip/settings.cfg`. It's the same file as `settings.cfg`, and your edits survive upgrades.
3. The service runs as the `ultimaterip` system user, which is in the `cdrom` group. Either make `outputdir` writable by it (`sudo chown ultimaterip: /data/ripping`), or run the service as your own user so the rips are owned by you:
   ```
   sudo systemctl edit ultimaterip
   # add:
   [Service]
   User=youruser
   Group=youruser
   ```
4. `sudo systemctl enable --now ultimaterip`, then watch it with `journalctl -fu ultimaterip`.

Where things are: the program in `/usr/lib/ultimaterip`, settings in `/etc/ultimaterip`, rip logs and dashboard status in `/var/log/ultimaterip`, and MakeMKV's own config in `/var/lib/ultimaterip/.MakeMKV`. On a fresh install, the `license` from `settings.cfg` is written there for you.

Upgrades don't restart the service, so a rip in progress isn't interrupted. Run `sudo systemctl restart ultimaterip` when the drives are idle. `apt purge` removes the settings, logs and MakeMKV config, but never your rips.

The package isn't tied to a specific host or user, so it works the same on every ripping station, cluster mode included.

## Publishing releases (maintainers)
Pushing a tag like `v1.2.0` builds `ultimaterip_1.2.0_all.deb`, lints it, and attaches it to a GitHub release. Tags like `v1.3.0-rc1` become pre-releases, versioned `1.3.0~rc1` so they sort before `1.3.0`. The *apt repository* workflow then rebuilds the signed repository from every release's `.deb` and publishes it on GitHub Pages, together with the website (`site/`: a landing page and a demo of the real dashboard on made-up data, built by `packaging/build-site.py`). Changes to `site/` or `static/` on master republish the site too, once the first release exists. Pull requests only build and lint the package.

One-time setup:
1. **Settings → Pages → Source: GitHub Actions**, and **Custom domain: `ultimaterip.jmg.dev`** (tick *Enforce HTTPS* once the certificate is issued). In DNS, add `ultimaterip.jmg.dev CNAME joshgordon.github.io`. Verifying `jmg.dev` under your GitHub account's *Settings → Pages* stops anyone else claiming subdomains of it.
2. Create a signing key and store it as a repository secret. Keep a backup of it somewhere safe: if it's lost, every host has to install a new `key.asc`.
   ```
   export GNUPGHOME=$(mktemp -d)
   gpg --batch --passphrase '' --quick-gen-key "ultimaterip apt repository" ed25519 sign never
   gpg --armor --export-secret-keys | gh secret set APT_SIGNING_KEY
   gpg --armor --export-secret-keys > ultimaterip-apt-signing-key.asc   # the backup
   ```
   If the key has a passphrase, also set `APT_SIGNING_PASSPHRASE`.
3. Tag and push: `git tag v1.0.0 && git push origin v1.0.0`.

To build a package locally: `packaging/build-deb.sh [version]`. The result goes in `dist/`. To preview the website: `packaging/build-site.py /tmp/site https://ultimaterip.jmg.dev ultimaterip_X_all.deb && python3 -m http.server -d /tmp/site`.

# Tests
The test suite runs without any optical drives or MakeMKV: `tests/fakebin` holds small stand-ins for the tools that need hardware (`makemkvcon`, `cdparanoia`, `abcde`, `cd-discid`, `eject`), and disc images play the part of discs. Where the real tools are installed (`flac`, `ddrescue`, `isoinfo`, `7z`, `genisoimage`, `openssl`) they're used; tests that need a missing one are skipped.

```
apt install python3-pytest python3-httpx flac genisoimage p7zip-full gddrescue
python3 -m pytest
```

Tests never touch a real install: settings, state and logs go to a scratch folder (via `ULTIMATERIP_ROOT`). GitHub Actions runs the suite on every pull request with the Python packages from Ubuntu 24.04, Debian 13 and Debian 12.

# Ideas
* Configurable output folder and file names.

## License
MIT. See [LICENSE](LICENSE). The bundled Alpine.js (`static/vendor/`) is also MIT.
