#!/usr/bin/env bash
# Builds libpermaculture_android.so (Blood cdylib, Android arm64) and packages
# build/permaculture.apk with assets/game/{project.json,scenes/main.json}
# extracted by host.c at launch. Run from anywhere; paths are relative to
# this dir. Adapted from the bgpu_android spike build.sh.
set -euo pipefail

cd "$(dirname "$0")"

export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
export ANDROID_NDK_HOME="${ANDROID_NDK_HOME:-$HOME/Library/Android/sdk/ndk/28.2.13676358}"
BLOOD="${BLOOD:-$HOME/.blood/bin/blood}"
BUILD_TOOLS="$ANDROID_HOME/build-tools/34.0.0"
PLATFORM_JAR="$ANDROID_HOME/platforms/android-34/android.jar"
LLVM_NM="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/darwin-x86_64/bin/llvm-nm"
if [ ! -x "$LLVM_NM" ]; then LLVM_NM="llvm-nm"; fi
# Pinned by the statx link test (see README): even the android30 target
# links against Blood's API 28 sysroot, so host.c carries the statx shim;
# with it, both android30 and android-arm64 link. Default: android30.
TARGET="${BLOOD_TARGET:-aarch64-unknown-linux-android30}"
GAME_ROOT="$(cd .. && pwd)"

echo "ANDROID_HOME=$ANDROID_HOME"
echo "ANDROID_NDK_HOME=$ANDROID_NDK_HOME"
echo "GAME_ROOT=$GAME_ROOT"
echo "blood: $($BLOOD --version 2>/dev/null || echo unknown)"

mkdir -p build/apk/lib/arm64-v8a build/apk/assets/game/scenes

echo "== blood build (cdylib, $TARGET) =="
"$BLOOD" build permaculture_android --emit cdylib --target "$TARGET" -o build/libpermaculture_android.so

echo "== dynamic exports =="
"$LLVM_NM" -D build/libpermaculture_android.so | grep -E "ANativeActivity_onCreate|permaculture_android_run|permaculture_host_" || true
"$LLVM_NM" -D build/libpermaculture_android.so | grep -q "ANativeActivity_onCreate"
"$LLVM_NM" -D build/libpermaculture_android.so | grep -q "permaculture_android_run"

echo "== stage game assets =="
cp "$GAME_ROOT/project.json" build/apk/assets/game/project.json
cp "$GAME_ROOT/scenes/main.json" build/apk/assets/game/scenes/main.json
ls -lh build/apk/assets/game/project.json build/apk/assets/game/scenes/main.json

echo "== assemble APK =="
cp build/libpermaculture_android.so build/apk/lib/arm64-v8a/libpermaculture_android.so
"$BUILD_TOOLS/aapt2" link -I "$PLATFORM_JAR" --manifest AndroidManifest.xml -A build/apk/assets -o build/unsigned.apk
# Native libs go in uncompressed (zip -0) BEFORE zipalign/sign.
(cd build/apk && zip -0 -r ../unsigned.apk lib/arm64-v8a/libpermaculture_android.so)
"$BUILD_TOOLS/zipalign" -f -p 4 build/unsigned.apk build/aligned.apk

if [ ! -f build/debug.keystore ]; then
    keytool -genkeypair -keystore build/debug.keystore -alias androiddebugkey \
        -keyalg RSA -keysize 2048 -validity 10000 \
        -storepass android -keypass android \
        -dname "CN=Android Debug,O=Android,C=US"
fi

"$BUILD_TOOLS/apksigner" sign \
    --ks build/debug.keystore --ks-key-alias androiddebugkey \
    --ks-pass pass:android --key-pass pass:android \
    --out build/permaculture.apk build/aligned.apk
"$BUILD_TOOLS/apksigner" verify --verbose build/permaculture.apk

echo "== done =="
ls -lh build/libpermaculture_android.so build/permaculture.apk
echo "APK: $(pwd)/build/permaculture.apk"
echo "SO:  $(pwd)/build/libpermaculture_android.so"
