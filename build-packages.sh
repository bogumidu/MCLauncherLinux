#!/bin/sh
# Build dist/mclauncher-linux_VERSION_all.deb and dist/mclauncher-linux-VERSION.tar.gz
# Usage: ./build-packages.sh [VERSION]    (default: the one in mclauncher/__init__.py)
# Needs dpkg-deb (package dpkg) and GNU tar. The release workflow passes the tag.
set -eu
umask 022
cd "$(dirname "$0")"
id=io.github.bogumidu.MCLauncherLinux
name=mclauncher-linux
version=${1:-$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' mclauncher/__init__.py)}
number='(0|[1-9][0-9]*)'
if ! printf '%s\n' "$version" | grep -Eqx \
    "$number\.$number\.$number(-[0-9A-Za-z-]+(\.[0-9A-Za-z-]+)*)?"; then
    echo "Not a version like 1.2.3 or 1.2.3-rc.1: $version" >&2
    exit 1
fi
# Debian sorts 1.2.3~rc.1 before 1.2.3, but 1.2.3-rc.1 after it.
deb_version=$(printf '%s' "$version" | sed 's/-/~/')

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p dist

# --- .tar.gz: named files only, so notes and keys never end up in it
src="$work/$name-$version"
mkdir -p "$src/mclauncher" "$src/tests"
cp mclauncher/*.py "$src/mclauncher/"
sed -i "s/^VERSION = .*/VERSION = \"$version\"/" "$src/mclauncher/__init__.py"
cp tests/*.py "$src/tests/"
cp -r data README.md LICENSE mclauncher-linux install.sh build-packages.sh "$src/"
tar -C "$work" --owner=0 --group=0 --numeric-owner --sort=name \
    -czf "dist/$name-$version.tar.gz" "$name-$version"

# --- .deb
root="$work/deb"
app="$root/usr/lib/$name"
doc="$root/usr/share/doc/$name"
icons="$root/usr/share/icons/hicolor/scalable/apps"
mkdir -p "$root/DEBIAN" "$app/mclauncher" "$root/usr/bin" "$doc" "$icons" \
    "$root/usr/share/applications"
cp "$src"/mclauncher/*.py "$app/mclauncher/"
cp mclauncher-linux "$app/"
ln -s "../lib/$name/mclauncher-linux" "$root/usr/bin/mclauncher-linux"
cp "data/icons/hicolor/scalable/apps/$id.svg" "$icons/"
sed 's|"@EXEC@"|mclauncher-linux|' "data/$id.desktop.in" \
    > "$root/usr/share/applications/$id.desktop"
cp README.md "$doc/"
cat > "$doc/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: MCLauncher Linux
Source: https://github.com/bogumidu/MCLauncherLinux

Files: *
Copyright: 2026 MCLauncher Linux contributors
License: GPL-3
 On Debian systems the full text of the GNU General Public License version 3
 is in /usr/share/common-licenses/GPL-3.
EOF
find "$root" -type d -exec chmod 755 {} +
find "$root" -type f -exec chmod 644 {} +
chmod 755 "$app/mclauncher-linux"
cat > "$root/DEBIAN/control" <<EOF
Package: $name
Version: $deb_version
Architecture: all
Maintainer: bogumidu <bogumidu@users.noreply.github.com>
Section: games
Priority: optional
Installed-Size: $(du -sk "$root/usr" | cut -f1)
Depends: python3 (>= 3.9), python3-gi, python3-cryptography, gir1.2-gtk-4.0 (>= 4.10), gir1.2-adw-1 (>= 1.5)
Suggests: bedrock-on-linux
Homepage: https://github.com/bogumidu/MCLauncherLinux
Description: switch between Minecraft Bedrock versions on Linux
 Download, import, launch and remove several versions of Minecraft Bedrock
 (the Windows edition) side by side.
 .
 The game runs through BedrockOnLinux, which has to be installed separately:
 https://github.com/Wyze3306/BedrockOnLinux
EOF
dpkg-deb --root-owner-group --build "$root" "dist/${name}_${version}_all.deb" \
    >/dev/null

ls -lh dist
