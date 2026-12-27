#!/usr/bin/env bash
# Builds libpermaculture_ios.a (Blood staticlib, default ios-sim-arm64 =
# arm64-apple-ios17.4-simulator) and links it with src/main.m into
# build/Permaculture.app (with game/{project.json,scenes/main.json} inside
# the bundle, read at launch from <resources>/game by host.m). Run from
# anywhere; paths are relative to this dir.
#
# Why two steps: Blood's staticlib emit refuses libs/frameworks/ld_flags in
# package.blood (frameworks cannot go there), so host.m is the only C source
# Blood compiles; the final clang link below supplies UIKit/Metal/etc.
# GATE G0a = the Blood staticlib build, GATE G0b = the final clang link.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

BLOOD="${BLOOD:-$HOME/.blood/bin/blood}"
export PATH="$(dirname "$BLOOD"):$PATH"
TARGET="${BLOOD_TARGET:-ios-sim-arm64}"

case "$TARGET" in
    *sim*)
        SDK_NAME="iphonesimulator"
        TRIPLE="arm64-apple-ios17.4-simulator"
        ;;
    *)
        SDK_NAME="iphoneos"
        TRIPLE="arm64-apple-ios17.4"
        ;;
esac
SDK="$(xcrun --sdk "$SDK_NAME" --show-sdk-path)"

echo "blood: $($BLOOD --version 2>/dev/null || echo unknown)"
echo "xcode: $(xcodebuild -version 2>/dev/null | awk 'NR==1' || echo unknown)"
echo "TARGET=$TARGET TRIPLE=$TRIPLE"
echo "SDK=$SDK"

mkdir -p build/Permaculture.app/game/scenes

echo "== GATE G0a: blood build (staticlib, $TARGET) =="
"$BLOOD" build permaculture_ios --emit staticlib --target "$TARGET" \
    --emit-header "$SCRIPT_DIR/build/permaculture_ios.h" \
    -o "$SCRIPT_DIR/build/libpermaculture_ios.a"

echo "== staticlib exports =="
# (grep a file, not nm|grep -q: under pipefail an early grep -q exit would
# SIGPIPE nm (exit 141) on this large archive.)
nm -gU build/libpermaculture_ios.a > build/nm.txt
grep -E "permaculture_ios_run|permaculture_host_" build/nm.txt || true
grep -q "T _permaculture_ios_run" build/nm.txt
for sym in permaculture_host_view permaculture_host_width permaculture_host_height \
           permaculture_host_resumed permaculture_host_destroyed permaculture_host_sleep_ms \
           permaculture_host_release_pending_layer permaculture_host_game_dir \
           permaculture_host_saves_dir permaculture_host_log_msg \
           permaculture_host_touch_count permaculture_host_touch_kind \
           permaculture_host_touch_x_bits permaculture_host_touch_y_bits \
           permaculture_host_touch_scroll_bits permaculture_host_touch_pop; do
    grep -q "$sym" build/nm.txt
done
echo "all required symbols present"

echo "== GATE G0b: final clang link ($TRIPLE) =="
# -force_load is required: main.m references AppDelegate only by class-name
# string (UIApplicationMain), so nothing pulls host.o (or Blood's objects)
# out of the archive by symbol. Without it the link silently produces a
# stub binary with no Blood code and no AppDelegate class.
clang -target "$TRIPLE" -isysroot "$SDK" -fobjc-arc -O0 -g \
    src/main.m build/libpermaculture_ios.a -Wl,-force_load,build/libpermaculture_ios.a \
    -framework UIKit -framework Metal -framework QuartzCore -framework Foundation \
    -o build/Permaculture.app/Permaculture

echo "== assemble .app =="
cp Info.plist LaunchScreen.storyboard build/Permaculture.app/
# Ship the compiled launch nib too (raw .storyboard alone is not loadable).
if xcrun ibtool --compile build/Permaculture.app/LaunchScreen.nib LaunchScreen.storyboard 2>/dev/null; then
    echo "compiled LaunchScreen.nib"
else
    echo "warning: ibtool failed; shipping raw LaunchScreen.storyboard only"
fi
cp ../project.json build/Permaculture.app/game/project.json
cp ../scenes/main.json build/Permaculture.app/game/scenes/main.json
printf 'APPL????' > build/Permaculture.app/PkgInfo
codesign -f -s - --timestamp=none build/Permaculture.app || true

echo "== done =="
ls -lh build/libpermaculture_ios.a build/permaculture_ios.h build/Permaculture.app/Permaculture build/Permaculture.app/Info.plist
ls -lhR build/Permaculture.app/game
echo "APP: $(pwd)/build/Permaculture.app"
