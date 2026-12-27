#!/bin/sh
# Install for the current user, or remove again with: ./install.sh --uninstall
set -eu
cd "$(dirname "$0")"
id=io.github.bogumidu.MCLauncherLinux
prefix="${PREFIX:-$HOME/.local}"
app="$prefix/lib/mclauncher-linux"
icons="$prefix/share/icons/hicolor/scalable/apps"
desktop="$prefix/share/applications/$id.desktop"

rm -rf "$app"
rm -f "$prefix/bin/mclauncher-linux" "$desktop" "$icons/$id.svg"
if [ "${1:-}" = --uninstall ]; then
    echo "Removed. Imported versions are still in ~/.local/share/mclauncher-linux"
    exit 0
fi

mkdir -p "$app/mclauncher" "$prefix/bin" "$(dirname "$desktop")" "$icons"
cp mclauncher/*.py "$app/mclauncher/"
cp -r data mclauncher-linux LICENSE "$app/"
ln -s "$app/mclauncher-linux" "$prefix/bin/mclauncher-linux"
cp "data/icons/hicolor/scalable/apps/$id.svg" "$icons/"
sed "s|@EXEC@|$app/mclauncher-linux|" "data/$id.desktop.in" > "$desktop"
echo "Installed. Start MCLauncher Linux from the app menu, or run mclauncher-linux"
