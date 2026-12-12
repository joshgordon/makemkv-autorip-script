#!/bin/bash
# Build ultimaterip_<version>_all.deb from this checkout.
#
#   packaging/build-deb.sh [VERSION] [OUTDIR]
#
# VERSION defaults to `git describe` (v1.2.0 -> 1.2.0, v1.2.0-3-gabc -> 1.2.0+3.gabc).
# OUTDIR defaults to dist/. Needs only dpkg-deb, gzip and coreutils.
#
# Layout: the code goes to /usr/lib/ultimaterip unchanged. It looks for
# settings.cfg, logs/ and state/ next to themselves, so those are symlinks to
# /etc/ultimaterip/settings.cfg, /var/log/ultimaterip and /var/lib/ultimaterip.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG=ultimaterip
APPDIR=/usr/lib/$PKG

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
	VERSION="$(git -C "$ROOT" describe --tags --match 'v[0-9]*' --dirty 2>/dev/null)" ||
		VERSION="0~git$(date -u +%Y%m%d).$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo local)"
fi
VERSION="${VERSION#v}"
# v1.2.0-rc1 -> 1.2.0~rc1 (sorts before 1.2.0); v1.2.0-3-gabc -> 1.2.0+3.gabc.
# A native Debian version can't contain '-'.
VERSION="$(sed -E 's/-(rc|alpha|beta)/~\1/; s/-/+/; s/-/./g' <<< "$VERSION")"
if ! [[ "$VERSION" =~ ^[0-9][A-Za-z0-9.+~]*$ ]]; then
	echo "invalid package version '$VERSION'" >&2
	exit 1
fi
OUTDIR="${2:-$ROOT/dist}"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
umask 022

# code
install -d "$STAGE$APPDIR"
install -m 0755 "$ROOT/ultimaterip.py" "$STAGE$APPDIR/ultimaterip.py"
install -m 0755 "$ROOT/web_status.py" "$STAGE$APPDIR/web_status.py"
for f in "$ROOT"/*.py; do
	case "$(basename "$f")" in ultimaterip.py|web_status.py) continue ;; esac
	install -m 0644 "$f" "$STAGE$APPDIR/$(basename "$f")"
done
# web UI: served as-is by web_status.py
(cd "$ROOT" && find static -type f -print0) | while IFS= read -r -d '' f; do
	install -D -m 0644 "$ROOT/$f" "$STAGE$APPDIR/$f"
done
ln -s /etc/$PKG/settings.cfg "$STAGE$APPDIR/settings.cfg"
ln -s /var/log/$PKG "$STAGE$APPDIR/logs"
ln -s /var/lib/$PKG "$STAGE$APPDIR/state"   # web UI settings (settings.local.cfg) and other state

install -d "$STAGE/usr/bin"
ln -s ../lib/$PKG/ultimaterip.py "$STAGE/usr/bin/$PKG"

# config (a conffile: local edits survive upgrades)
install -d "$STAGE/etc/$PKG"
{
	echo "# ultimaterip settings. After editing: systemctl restart ultimaterip"
	cat "$ROOT/settings-example.cfg"
} > "$STAGE/etc/$PKG/settings.cfg"
chmod 0644 "$STAGE/etc/$PKG/settings.cfg"

# systemd
install -D -m 0644 "$ROOT/packaging/$PKG.service" "$STAGE/usr/lib/systemd/system/$PKG.service"

# docs
DOC="$STAGE/usr/share/doc/$PKG"
install -D -m 0644 "$ROOT/README.md" "$DOC/README.md"
install -m 0644 "$ROOT/packaging/debian/copyright" "$DOC/copyright"
{
	echo "$PKG ($VERSION) stable; urgency=medium"
	echo
	echo "  * Release $VERSION; see the GitHub releases page for details."
	echo
	echo " -- Josh Gordon <github@joshgordon.net>  $(date -R)"
} | gzip -9n > "$DOC/changelog.gz"
chmod 0644 "$DOC/changelog.gz"

# control
install -d "$STAGE/DEBIAN"
SIZE="$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)"
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" "$ROOT/packaging/debian/control.in" > "$STAGE/DEBIAN/control"
install -m 0644 "$ROOT/packaging/debian/conffiles" "$STAGE/DEBIAN/conffiles"
for f in postinst prerm postrm; do
	install -m 0755 "$ROOT/packaging/debian/$f" "$STAGE/DEBIAN/$f"
done
(cd "$STAGE" && find . -path ./DEBIAN -prune -o -path ./etc -prune -o -type f -printf '%P\0' \
	| sort -z | xargs -0 md5sum) > "$STAGE/DEBIAN/md5sums"

mkdir -p "$OUTDIR"
DEB="$OUTDIR/${PKG}_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$DEB" >/dev/null
echo "$DEB"
