#!/bin/bash
# Turn a directory of .deb files into a signed flat apt repository.
#
#   packaging/make-apt-repo.sh DEBDIR OUTDIR KEYID [PAGES_URL]
#
# KEYID is a secret key already in the gpg keyring. Produces, in OUTDIR:
#   *.deb  Packages  Packages.gz  Release  Release.gpg  InRelease  key.asc
#   plus the website (index.html, demo/, static/): see build-site.py
# Clients use it with:
#   deb [signed-by=/etc/apt/keyrings/ultimaterip.asc] PAGES_URL ./
#
# A flat repository (no dists/ tree) suits a single architecture-independent
# package. Needs apt-ftparchive (apt-utils) and gpg.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

DEBDIR="$1"
OUT="$2"
KEYID="$3"
URL="${4:-https://ultimaterip.jmg.dev}"
URL="${URL%/}"

mkdir -p "$OUT"
shopt -s nullglob
debs=("$DEBDIR"/*.deb)
[ ${#debs[@]} -gt 0 ] || { echo "no .deb files in $DEBDIR" >&2; exit 1; }
cp -f "${debs[@]}" "$OUT/"

cd "$OUT"
apt-ftparchive packages . > Packages
gzip -9nkf Packages
apt-ftparchive \
	-o APT::FTPArchive::Release::Origin=ultimaterip \
	-o APT::FTPArchive::Release::Label=ultimaterip \
	-o APT::FTPArchive::Release::Suite=stable \
	-o APT::FTPArchive::Release::Codename=stable \
	-o APT::FTPArchive::Release::Architectures=all \
	-o APT::FTPArchive::Release::Description="ultimaterip packages" \
	release . > Release

GPG=(gpg --batch --yes --pinentry-mode loopback --local-user "$KEYID")
if [ -n "${GPG_PASSPHRASE:-}" ]; then
	GPG+=(--passphrase "$GPG_PASSPHRASE")
fi
"${GPG[@]}" --clearsign -o InRelease Release
"${GPG[@]}" --armor --detach-sign -o Release.gpg Release
gpg --batch --armor --export "$KEYID" > key.asc

latest="$(printf '%s\n' ultimaterip_*_all.deb | sort -V | tail -1)"
# The landing page and dashboard demo share the site with the repository.
python3 "$HERE/build-site.py" . "$URL" "$latest"
echo "apt repository with ${#debs[@]} package(s) written to $OUT"
