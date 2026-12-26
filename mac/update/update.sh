#!/bin/sh
# What Hemodock runs to find a newer version and to put it in its own place. It's in the app, next to install.sh, which does the work.
#
#   update.sh look WORK               # says the newest version, and `yes` when this app can replace itself with it
#   update.sh install WORK VERSION    # does it
#   update.sh reopen                  # opens the app again once the program that ran this is gone
#
# The first two go on by themselves, so that closing the window halfway does no harm. In the folder WORK, `said` has what there's to say, and
# `done` appears at the end, with 0 when it went well. WORK goes a minute after that. While it downloads, `total` has the size in bytes.
#
# The tests set HEMODOCK_FROM, where to download from.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
app=${here%/Contents/Resources/update}
releases=${HEMODOCK_FROM:-https://github.com/AnonJon/hemodock/releases}

get() { curl -fsSL --proto "=https${HEMODOCK_FROM:+,http}" --connect-timeout 20 --max-time 40 -I -o /dev/null "$@"; }

# Without a key in install.sh, nothing shows whose the download is. An app that macOS runs from a place that's gone later can't be replaced.
can_replace() {
    grep -q '^key="ssh-ed25519 ' "$here/install.sh" && [ "${app##*/}" = Hemodock.app ] && [ -w "$(dirname "$app")" ] || return 1
    case $app in */AppTranslocation/*) return 1 ;; esac
}

look() {
    # GitHub sends this address on to the newest release, which has its version at the end. Without a release, it doesn't.
    newest=$(get -w '%{url_effective}' "$releases/latest" 2>/dev/null) || { echo "GitHub can't be reached."; return 1; }
    version=${newest##*/v}
    case $version in "" | *[!0-9.]*) echo "There's no release yet."; return 1 ;; esac
    if can_replace; then echo "$version yes"; else echo "$version no"; fi
}

install() {
    can_replace || { echo "This Hemodock can't replace itself."; return 1; }
    get -w '%header{content-length}' "$releases/download/v$version/Hemodock_${version}_arm64.zip" > "$work/total" 2>/dev/null || true
    HEMODOCK_SIGNED=yes HEMODOCK_TO=$(dirname "$app") TMPDIR=$work sh "$here/install.sh" "$version" 2>&1
}

apart() {
    (
        code=0
        "$1" > "$work/said" || code=1
        echo $code > "$work/done.new"
        mv "$work/done.new" "$work/done"
        sleep 60
        rm -rf "$work"
    ) < /dev/null > /dev/null 2>&1 &
}

case ${1:-} in
    look | install)
        work=$2
        version=${3:-}
        case $version in *[!0-9.]*) exit 2 ;; esac
        apart "$1"
        ;;
    reopen)
        window=$PPID
        ( while kill -0 "$window" 2> /dev/null; do sleep 0.1; done; exec /usr/bin/open "$app" ) < /dev/null > /dev/null 2>&1 &
        ;;
    *) echo "Usage: update.sh look WORK | install WORK VERSION | reopen" >&2; exit 2 ;;
esac
