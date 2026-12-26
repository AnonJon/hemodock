#!/bin/sh
# Publishes a version of Hemodock from this Mac. GitHub's machines can't, because they can't build the engine.
#
#   mac/release.sh key         # once: makes the key that releases are signed with, and puts its public half in install.sh
#   mac/release.sh draft       # builds, tests and signs the version in app/package.blood, and leaves it on GitHub as a draft
#   mac/release.sh publish     # makes that draft the newest version, for everyone
#
# For a new version, first change it in docker/package.blood, app/package.blood and app/main.blood, build the engine with
# engine/tools/make.sh VERSION, and commit and push that.
#
# The key stays on this Mac, in ~/.config/hemodock/release-key, or where HEMODOCK_KEY says. Whoever has it can sign updates that every Hemodock
# trusts, and without it nobody can. So keep a copy somewhere safe, and never in Git.
set -eu

cd "$(dirname "$0")/.."
key=${HEMODOCK_KEY:-$HOME/.config/hemodock/release-key}
repo=AnonJon/hemodock
version=$(sed -n 's/^    version: "\([0-9][0-9.]*\)"$/\1/p' app/package.blood)
tag=v$version
die() { echo "$1" >&2; exit 1; }
public() { sed -n 's/^key="\(.*\)"$/\1/p' install.sh; }

# Everything has to be on GitHub already, because the release is made from what's there.
ready() {
    [ -n "$(public)" ] || die "There's no key yet. Make one with: mac/release.sh key"
    [ "$(cut -d' ' -f1,2 "$key.pub")" = "$(public)" ] || die "install.sh has another key than $key.pub."
    [ -z "$(git status --porcelain)" ] || die "There are changes that aren't committed."
    here=$(git rev-parse HEAD)
    [ "$(gh api "repos/$repo/commits/main" --jq .sha)" = "$here" ] || die "GitHub's main isn't what's here. Push first."
}

case ${1:-} in
    key)
        [ ! -e "$key" ] || die "There's a key at $key already."
        [ -z "$(public)" ] || die "install.sh has a key already. With another one, no Hemodock out there could update itself any more."
        mkdir -p "$(dirname "$key")"
        chmod 700 "$(dirname "$key")"
        # It asks for a password, which protects the key if someone gets hold of the file.
        ssh-keygen -t ed25519 -C "Hemodock releases" -f "$key"
        sed -i '' "s|^key=\"\"\$|key=\"$(cut -d' ' -f1,2 "$key.pub")\"|" install.sh
        [ "$(public)" = "$(cut -d' ' -f1,2 "$key.pub")" ] || die "The key didn't get into install.sh."
        echo "The key is at $key. Keep a copy somewhere safe, and commit install.sh."
        ;;
    draft)
        ready
        [ -z "$(gh api "repos/$repo/releases" --jq ".[] | select(.tag_name == \"$tag\") | .tag_name")" ] || die "$tag is on GitHub already."
        blood test --release
        mac/bundle.sh dist
        python3 mac/install_test.py dist
        python3 mac/engine_test.py dist
        ssh-keygen -Y sign -f "$key" -n hemodock-release dist/checksums.txt
        gh release create "$tag" "dist/Hemodock_${version}_arm64.zip" "dist/Hemodock_${version}_sources.tar" dist/checksums.txt dist/checksums.txt.sig \
            --repo "$repo" --target "$here" --draft --title "Hemodock $version" --generate-notes
        echo "Only you can see it so far. Look at it, and then: mac/release.sh publish"
        ;;
    publish)
        ready
        gh release edit "$tag" --repo "$repo" --draft=false --latest
        ;;
    *) die "Usage: mac/release.sh key | draft | publish" ;;
esac
