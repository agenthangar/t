#!/bin/bash
# Run on a disposable macOS runner with Homebrew. Test the pre-publication
# bytes through the original cask by seeding Homebrew's download cache.
set -eu
export HOMEBREW_NO_AUTO_UPDATE=1
candidate=$1
dmg="$candidate/rnnr-$RNNR_VERSION-universal.dmg"
tap=rnnr-test/candidate
cask="$tap/rnnr"
app=/Applications/rnnr.app

test ! -e "$app"
if command -v rn || command -v t; then
    echo "A fresh runner without rn or t is required." >&2
    exit 1
fi
xcrun stapler validate "$dmg"
spctl --assess --type open --context context:primary-signature "$dmg"
hdiutil verify "$dmg"
brew tap-new --no-git "$tap"
tapdir=$(brew --repository "$tap")
mkdir -p "$tapdir/Casks"
cp "$candidate/rnnr.rb" "$tapdir/Casks/rnnr.rb"
cache=$(brew --cache --cask "$cask")
mkdir -p "$(dirname "$cache")"
cp "$dmg" "$cache"
brew install --cask "$cask"
xcrun stapler validate "$app"
spctl --assess --type execute "$app"
test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")" = "$RNNR_VERSION"
python3 apps/rnnr/check_bundle.py "$app"
rn=$(command -v rn)
test "$rn" -ef "$app/Contents/Resources/backend/bin/rn"
brew uninstall --cask "$cask"
test ! -e "$app"
test ! -L "$rn"
brew untap "$tap"
shasum -a 256 "$dmg"
