#!/bin/sh
# Installs Hemodock, or updates it:
#
#   curl -fsSL https://raw.githubusercontent.com/AnonJon/hemodock/main/install.sh | sh
#
# It downloads the app from GitHub, checks that it arrived whole, and puts it in Applications. It never asks for your
# password. To get a certain version, end the line with: | sh -s -- 0.1.0
#
# The tests set HEMODOCK_FROM, where to download from, and HEMODOCK_TO, the folder to install in. When Hemodock updates itself, it sets
# HEMODOCK_TO too, and HEMODOCK_SIGNED, so that nothing is installed without the signature.
set -eu

# The public half of the key that releases are signed with. `mac/release.sh key` puts it here.
key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKWcewAgmQFwpM7NuDKJtgCqM6qqA8sTltcxnZ5zRafY"

say() { printf '%s\n' "$1"; }
die() { printf '%s\n' "$1" >&2; exit 1; }

# Only HTTPS, also when GitHub sends it on. The tests use plain HTTP on this Mac.
get() { curl -fsSL --proto "=https${HEMODOCK_FROM:+,http}" --connect-timeout 20 "$@"; }

fetch() { get --retry 2 -o "$2" "$1" || die "Couldn't download $1"; }

# The bundle identifier of the app at $1, or nothing.
name_of() { plutil -extract CFBundleIdentifier raw -o - "$1/Contents/Info.plist" 2>/dev/null || true; }

# The number before the first dot.
major() { printf '%s' "${1%%.*}"; }

# Runs at the end, however it ends. The old app comes back if the new one didn't make it.
clean_up() {
    if [ -n "$old" ] && [ -e "$old" ]; then
        if [ -e "$to/Hemodock.app" ]; then rm -rf "$old"; else mv "$old" "$to/Hemodock.app"; fi
    fi
    rm -rf "$tmp" ${new:+"$new"}
}

# Everything is in here, so that half a script does nothing.
main() {
    id=io.github.anonjon.hemodock
    home=https://github.com/AnonJon/hemodock/releases

    [ "$(uname -s)" = Darwin ] || die "Hemodock only runs on a Mac."
    # `uname -m` can say x86_64 on an Apple chip too, in a terminal that runs under Rosetta.
    [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = 1 ] || die "Hemodock needs a Mac with an Apple chip (M1 or newer)."

    version=${1:-}
    version=${version#v}
    if [ -z "$version" ]; then
        # GitHub sends this address on to the newest release, which has its version at the end.
        newest=$(get -I -o /dev/null -w '%{url_effective}' "${HEMODOCK_FROM:-$home}/latest") || die "Couldn't find the newest version of Hemodock."
        version=${newest##*/v}
    fi
    case $version in
        "" | *[!0-9.]*) die "\"$version\" isn't a version. It should look like 0.1.0." ;;
    esac

    tmp=$(mktemp -d "${TMPDIR:-/tmp}/hemodock.XXXXXX")
    to=
    new=
    old=
    trap clean_up EXIT
    trap 'exit 1' INT TERM HUP

    say "Downloading Hemodock $version..."
    zip=Hemodock_${version}_arm64.zip
    fetch "${HEMODOCK_FROM:-$home}/download/v$version/checksums.txt" "$tmp/checksums.txt"
    # The signature covers the checksums, which have the version in the name of the file. So it can't be passed off as another one.
    if [ -n "$key" ]; then
        fetch "${HEMODOCK_FROM:-$home}/download/v$version/checksums.txt.sig" "$tmp/checksums.txt.sig"
        echo "hemodock $key" > "$tmp/signers"
        ssh-keygen -Y verify -f "$tmp/signers" -I hemodock -n hemodock-release -s "$tmp/checksums.txt.sig" < "$tmp/checksums.txt" > /dev/null 2>&1 ||
            die "The download isn't signed by Hemodock, so nothing was installed."
    elif [ -n "${HEMODOCK_SIGNED:-}" ]; then
        die "This Hemodock can't check whose the download is, so nothing was installed."
    fi
    fetch "${HEMODOCK_FROM:-$home}/download/v$version/$zip" "$tmp/$zip"
    want=$(awk -v name="$zip" '$2 == name { print $1 }' "$tmp/checksums.txt")
    got=$(shasum -a 256 "$tmp/$zip" | awk '{ print $1 }')
    [ "$want" = "$got" ] || die "The download is damaged, so nothing was installed. Try again."

    mkdir "$tmp/app"
    ditto -x -k "$tmp/$zip" "$tmp/app"
    app=$tmp/app/Hemodock.app
    [ "$(name_of "$app")" = "$id" ] && codesign --verify --strict "$app" 2>/dev/null || die "The download isn't Hemodock, so nothing was installed."
    needs=$(plutil -extract LSMinimumSystemVersion raw -o - "$app/Contents/Info.plist")
    [ "$(major "$(sw_vers -productVersion)")" -ge "$(major "$needs")" ] || die "Hemodock $version needs macOS $needs or newer."

    if [ -n "${HEMODOCK_TO:-}" ]; then
        to=$HEMODOCK_TO
    elif [ -w /Applications ]; then
        to=/Applications
    else
        to=$HOME/Applications
    fi
    mkdir -p "$to"
    if [ -e "$to/Hemodock.app" ] && [ "$(name_of "$to/Hemodock.app")" != "$id" ]; then
        die "$to/Hemodock.app is another program, so nothing was installed."
    fi

    # The old one stays until the new one is whole and next to it.
    new=$to/.Hemodock.new.$$
    ditto "$app" "$new"
    was_there=no
    if [ -e "$to/Hemodock.app" ]; then
        was_there=yes
        old=$to/.Hemodock.old.$$
        mv "$to/Hemodock.app" "$old"
    fi
    mv "$new" "$to/Hemodock.app"

    say "Installed $to/Hemodock.app"
    if [ $was_there = yes ]; then
        say "If Hemodock is open, quit it and open it again."
    else
        say "Open it from Applications, or with: open \"$to/Hemodock.app\""
        say "To remove it, stop its engine in its window, quit it, and run: rm -r \"$to/Hemodock.app\""
        say "What containers, images and volumes hold is in ~/Library/Application Support/Hemodock, and stays until you delete that."
    fi
}

main "$@"
