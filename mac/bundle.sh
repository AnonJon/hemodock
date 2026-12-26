#!/bin/sh
# Builds Hemodock.app and packs it for a release:
#
#   mac/bundle.sh [FOLDER]     # FOLDER is dist unless you say otherwise
#
# leaves Hemodock.app, Hemodock_VERSION_arm64.zip, Hemodock_VERSION_sources.tar and checksums.txt there. The docker tools come from Docker's
# sites, and the engine from ENGINE, which is engine/out unless you say otherwise. With ENGINE=none the app has no engine, and only shows
# another Docker. That one is for tests, and has no licences and no sources with it, so it can't be published.
set -eu

cd "$(dirname "$0")/.."
out=${1:-dist}
app=$out/Hemodock.app
engine=${ENGINE:-engine/out}

[ "$(uname -s) $(uname -m)" = "Darwin arm64" ] || { echo "This needs a Mac with an Apple chip." >&2; exit 1; }
version=$(sed -n 's/^    version: "\([0-9][0-9.]*\)"$/\1/p' app/package.blood)
[ -n "$version" ] || { echo "app/package.blood has no version." >&2; exit 1; }
if [ "$engine" != none ]; then
    [ -f "$engine/version" ] || { echo "There's no engine at $engine. Build it with engine/tools/make.sh." >&2; exit 1; }
    [ "$(cut -d' ' -f1 "$engine/version")" = "$version" ] || { echo "The engine says $(cat "$engine/version"), but app/package.blood says $version." >&2; exit 1; }
fi

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
blood build hemodock.main --release -o "$app/Contents/MacOS/hemodock"
said=$("$app/Contents/MacOS/hemodock" --version 2>&1)
[ "$said" = "hemodock $version" ] || { echo "The app says \"$said\", but app/package.blood says $version." >&2; exit 1; }
cp mac/hemodock.icns "$app/Contents/Resources/"
mac/docker.sh "$app/Contents/Resources/docker"
cp mac/docker/link "$app/Contents/Resources/docker/"
mkdir "$app/Contents/Resources/update"
cp mac/update/update.sh install.sh "$app/Contents/Resources/update/"
if [ "$engine" != none ]; then
    mkdir "$app/Contents/Resources/engine"
    for f in engine kernel start.img system.img version; do cp "$engine/$f" "$app/Contents/Resources/engine/"; done
    # Without this one, macOS doesn't let it run Linux. It keeps its own signature inside the app.
    codesign -d --entitlements - "$app/Contents/Resources/engine/engine" 2>/dev/null | grep -q com.apple.security.virtualization || { echo "The engine isn't signed for running Linux." >&2; exit 1; }
    python3 -I mac/sources.py "$engine" "$out"
    mv "$out/licenses" "$app/Contents/Resources/licenses"
fi
# The oldest macOS that the app was built for.
macos=$(otool -l "$app/Contents/MacOS/hemodock" | awk '$1 == "minos" { print $2; exit }')

cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleIdentifier</key><string>io.github.anonjon.hemodock</string>
	<key>CFBundleName</key><string>Hemodock</string>
	<key>CFBundleExecutable</key><string>hemodock</string>
	<key>CFBundleIconFile</key><string>hemodock</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>CFBundleShortVersionString</key><string>$version</string>
	<key>CFBundleVersion</key><string>$version</string>
	<key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
	<key>LSMinimumSystemVersion</key><string>$macos</string>
	<key>NSHighResolutionCapable</key><true/>
	<key>NSLocalNetworkUsageDescription</key><string>Your containers run in a small Linux inside this Mac, which counts as a device on the local network. With this, their ports at localhost are several times faster. Without it, they work too, except for UDP.</string>
</dict>
</plist>
EOF
plutil -lint -s "$app/Contents/Info.plist"

# Apple chips only run signed programs. "-" signs it without an Apple account.
codesign --force --sign - "$app"
codesign --verify --strict "$app"

zip=Hemodock_${version}_arm64.zip
sources=
rm -f "$out"/Hemodock_*_arm64.zip "$out"/Hemodock_*_sources.tar "$out"/checksums.txt*
if [ "$engine" != none ]; then
    sources=Hemodock_${version}_sources.tar
    mv "$out/sources.tar" "$out/$sources"
fi
ditto -c -k --norsrc --noextattr --keepParent "$app" "$out/$zip"
(cd "$out" && shasum -a 256 "$zip" $sources > checksums.txt)
echo "Packed $out/$zip"
