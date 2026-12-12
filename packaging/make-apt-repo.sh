#!/bin/bash
# Turn a directory of .deb files into a signed flat apt repository.
#
#   packaging/make-apt-repo.sh DEBDIR OUTDIR KEYID [PAGES_URL]
#
# KEYID is a secret key already in the gpg keyring. Produces, in OUTDIR:
#   *.deb  Packages  Packages.gz  Release  Release.gpg  InRelease  key.asc  index.html
# Clients use it with:
#   deb [signed-by=/etc/apt/keyrings/ultimaterip.asc] PAGES_URL ./
#
# A flat repository (no dists/ tree) suits a single architecture-independent
# package. Needs apt-ftparchive (apt-utils) and gpg.
set -euo pipefail

DEBDIR="$1"
OUT="$2"
KEYID="$3"
URL="${4:-https://REPLACE-ME.github.io/ultimaterip}"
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
cat > index.html <<EOF
<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>ultimaterip apt repository</title>
<style>body{font-family:system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.5}pre{background:#f4f4f4;padding:1rem;overflow-x:auto}</style>
</head><body>
<h1>ultimaterip apt repository</h1>
<p>Packages for <a href="https://github.com/joshgordon/ultimaterip">ultimaterip</a>. Latest: <a href="$latest">$latest</a></p>
<pre>sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL $URL/key.asc | sudo tee /etc/apt/keyrings/ultimaterip.asc &gt;/dev/null
echo "deb [signed-by=/etc/apt/keyrings/ultimaterip.asc] $URL ./" \\
  | sudo tee /etc/apt/sources.list.d/ultimaterip.list
sudo apt update &amp;&amp; sudo apt install ultimaterip</pre>
<p>MakeMKV itself is not included; install it separately.</p>
</body></html>
EOF
echo "apt repository with ${#debs[@]} package(s) written to $OUT"
