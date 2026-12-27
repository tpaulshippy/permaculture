# permaculture_android — fused Systole Android build for Permaculture

An APK build of the Permaculture game (`../src/game.blood`, package
`permaculture`) running on the Systole engine from the local fork
(`~/Dev/systole`, branch `android`), proved on the `systole-arm64`
emulator: 3D desert terrain + full HUD render, tap-to-place works, drag
orbits, HUD tool buttons work. Everything lives in this `android/`
folder; the game's own files are untouched (they are *copied*, see
"Workspace setup").

## Design

Adapted from the proven `bgpu_android` spike
(`~/Dev/systole/systole/demos/android-triangle/`):

- **One blocking Blood export** `permaculture_android_run` on a render
  pthread spawned by `ANativeActivity_onCreate` (host.c). The
  `std.rt` Shared-handle bridge is sealed from user code, so there are
  no per-frame exports — the spike's finding, kept. Lifecycle/window
  callbacks on the main thread only publish atomics
  (window/size/resumed/destroyed); the destroyed window is parked and
  released by the render thread only after surface teardown
  (`permaculture_host_release_pending_window`).
- **Loop** (src/lib.blood `run_impl`, adapted spike + CLI viewer +
  host timing): wait for window → build app (Vulkan-only
  `.Android` instance, device with
  `downlevel_defaults().using_resolution(adapter.limits())`, FIFO
  preferred) → `systole_view.Painter.new` → load scene with
  `systole.load<permaculture.Parts>`, set theme/graphite fonts the way
  `serve.blood` Running + `Project.font_info` do (embedded theme fonts
  via `systole_view.theme_font`) → loop { window gone/changed →
  destroy surface, release pending, re-attach (recreate painter if the
  surface format changed); resize → reconfigure; drain touch queue →
  `World.point` in project pixels via `systole_view.fit`; due ticks
  (TICK=1e9/60, MOST_DUE=4, owed accumulator from pkg/cli/host.blood)
  via `systole.advance(world, log, w, h, permaculture.tick)` under
  `Outside.Android`; paused → sleep; scenery rebuilt when
  `world.tick` moved (or `systole.message_picture` on trouble); paint
  block adapted from viewer.blood: wanted pictures/fonts/models/light
  via `systole_view` shot loaders with `assets=[<game>/assets]`,
  Timeout/Occluded → retry, Outdated/suboptimal → reconfigure,
  Lost/Validation → recreate surface. Cleanup closes
  surface→device→adapter→instance; the painter is dropped before
  `destroy_app` closes the device.
- **Outside.Android layer** (in src/lib.blood): read/open read from
  `<files_dir>/game/` (Refusal `no_file` on miss, shape copied from
  tick.blood); save refuses (read-only); remember/recall copy
  pkg/cli/files.blood semantics (name validated `[A-Za-z0-9_-]{1,64}`,
  atomic `.saving`+rename, saves under `<files_dir>/saves`, missing
  recall → `"null"`); reached is a noop; wish logs.
  `permaculture.main` (Stdio) is never called.
- **Input** (host.c): main thread prepares a looper, attaches the
  input queue, drains `AInputEvent`s into a 128-slot ring
  (0=down, 1=move, 2=up/cancel, 3=pinch with scroll = two-finger
  distance delta, x/y = midpoint). The render thread is the sole
  consumer: read head kind/x/y/scroll (f32 bits), then `touch_pop()`.
  Pitch/orbit/pinch semantics are the game's own (tap <6px places,
  drag orbits, wheel-scroll value zooms). HUD buttons duplicate keys
  1–4/N via `input.did`, so touch alone plays the game. Keys are
  logged and ignored in v1.
- **Assets**: onCreate extracts APK `assets/game/...` into
  `<internalDataPath>/game/...` before spawning the render thread
  (always overwriting; `saves/` is never touched). The game files are
  then read/written as ordinary files by `std.sys.Fs`.

## Deviations from the spike/viewer (all verified on the emulator)

1. **Workspace copies.** `blood check` from `android/` cannot use
   `../` or absolute member paths (`member ... is not inside the
   checkout`), symlinked member dirs are rejected (`a package path is
   a real directory inside the checkout`), and symlinked source files
   are rejected (`a load reads only a package's own regular files`).
   So `workspace.blood` members are real directories inside
   `android/`: `gamepkg/` (copy of the game package, toolchain line
   and `.Git` dep source stripped for workspace use) and
   `vendor/systole/{pkg,bgpu}/` (byte copies of the local fork). Both
   are gitignored snapshots — refresh commands below. The repo-root
   game build semantics are unchanged (no workspace.blood at root).
2. **statx shim kept, even for android30.** `--target
   aarch64-unknown-linux-android30` without the shim fails verbatim:
   `ld.lld: error: undefined symbol: statx ... defined in:
   .../aarch64-linux-android/28/libc.so` — Blood still links the API
   28 sysroot. With the spike's syscall shim both `android30` and
   `android-arm64` targets link (exit 0). build.sh defaults to
   `aarch64-unknown-linux-android30` (`BLOOD_TARGET` overrides).
3. **Surface format.** The viewer's sRGB view-format pair
   (`view_formats=[srgb, non-srgb]`) traps `blood_last_trap_code=9`
   inside `surface.configure` on this emulator, and with no
   view_formats the painter's non-sRGB flat view traps in
   `create_view`. Deviation: the surface is configured with the
   format's non-sRGB twin (`rgba8unorm` here) as `config.format` and
   sole view format; painter pipelines then target that format
   directly. Colors are displayed without sRGB conversion (slightly
   darker) — cosmetic only.
4. **Asset listing.** `AAssetManager_openDir("game")` on this stack
   lists only files directly in the directory (`game` →
   `project.json`; `""` → nothing) — subdirectory entries are not
   synthesized, though `openDir("game/scenes")` and opening
   `game/scenes/main.json` by path work. Extraction therefore does
   the generic recursion over `game/` *and* copies the two shipped
   files by their known paths (`game/project.json`,
   `game/scenes/main.json`) — identical bytes overwritten on stacks
   whose listings include subdirectories. A zero-byte asset would be
   misprobed as a directory; the game ships none.
5. **Service wiring.** The export provides the concrete default
   layers the checker requires at the root
   (`std.sys.Clock.Live`, `std.sys.SystemFs`, `std.sys.SystemEnv`,
   `std.tasks.PoolTasks`, `std.mem.Arena`) — providing the abstract
   `std.sys.Fs` etc. is rejected, and `CStr.from_str` needs Arena.
   Package caps are `[.Fs, .Clock, .Env, .Stdio, .Scheduler]`
   (systole_view's ceiling), deps granted per their own manifests.
6. **NDK field name.** The files dir is
   `activity->internalDataPath` (not `internalDataDir`).

## Workspace setup (refresh after editing the game or the fork)

```sh
cd android
rm -rf vendor gamepkg
mkdir -p vendor/systole gamepkg/src
cp -R ~/Dev/systole/systole/pkg  vendor/systole/pkg
cp -R ~/Dev/systole/systole/bgpu vendor/systole/bgpu
cp ../package.blood  gamepkg/package.blood
cp ../src/game.blood gamepkg/src/game.blood
# then edit gamepkg/package.blood: delete the `toolchain:` line and
# strip `source: .Git { ... }, ` from the systole Dep (workspace members
# resolve by name); gamepkg/ is a snapshot, the original is untouched.
```

## Build & run

```sh
cd android
bash build.sh   # -> build/libpermaculture_android.so, build/permaculture.apk

export ANDROID_HOME=~/Library/Android/sdk
$ANDROID_HOME/emulator/emulator -avd systole-arm64 -no-window -no-audio -no-boot-anim -gpu host &
$ANDROID_HOME/platform-tools/adb wait-for-device
$ANDROID_HOME/platform-tools/adb shell getprop sys.boot_completed   # wait for 1
$ANDROID_HOME/platform-tools/adb install -r build/permaculture.apk
$ANDROID_HOME/platform-tools/adb shell am start -n dev.permaculture.app/android.app.NativeActivity
sleep 6
$ANDROID_HOME/platform-tools/adb exec-out screencap -p > build/shot-idle.png
$ANDROID_HOME/platform-tools/adb logcat -d -s permaculture_android:V | tail -30
$ANDROID_HOME/platform-tools/adb emu kill   # if you started the emulator
```

Logcat tag `permaculture_android` shows extraction (file + bytes),
lifecycle/window transitions, startup checkpoints
(`make_app: ...`, `Painter.new returned`, `world loaded`), and the
trap code if the render thread traps (`blood_last_trap_code` checked
right after the export returns).

## Input test (verified coordinates)

Display is 1080×2400, window 1080×2272 at y+128; the 1280×720 project
fits to 1080×608 at window top 832 (`systole_view.fit`).

```sh
ADB=$ANDROID_HOME/platform-tools/adb
$ADB shell input tap 540 1264        # terrain centre -> house placed (9,9), $6000, 0mh
$ADB shell input swipe 700 1264 300 1264 800   # drag -> orbit, no placement
$ADB shell input tap 292 1524        # HUD "[2] Well L1" button -> tool desc changes to well_l1
```

## Return codes (`permaculture_android_run`)

0 clean destroy · -1 GPU init/frame fatal (or attach surface-create) ·
-2 project.json read/parse failure (or no files_dir) · -3 scene
read/load failure · attach codes -2 no config / -3 missing
instance-adapter-device / -4 bad window-size. A trap mid-run returns
0 from the export; C logs `blood_last_trap_code` (9 observed for the
bgpu `stop()` paths above).

## Files

- `package.blood` — `permaculture_android`, entry
  `permaculture_android.lib`, FFI symbols = run export + host
  getters/touch/files/log, C source `src/host.c`, libs android/log/m/dl.
- `workspace.blood` — members `.`, `gamepkg`,
  `vendor/systole/pkg/*`, `vendor/systole/bgpu/*`, toolchain 0.0.23.
- `src/lib.blood` — AndroidHost extern service, Outside.Android
  layer, project subset parse, app/painter creation, tick+paint loop.
- `src/host.c` — ANativeActivity host, asset extraction, touch ring,
  statx shim, trap logging.
- `AndroidManifest.xml` — `dev.permaculture.app`, minSdk 28/target 34,
  NativeActivity, `android.app.lib_name = permaculture_android`.
- `build.sh` — blood cdylib → llvm-nm export check → stage
  `assets/game/{project.json,scenes/main.json}` → aapt2 (with `-A
  assets`) → zip lib uncompressed → zipalign → debug-sign → verify.
- `.gitignore` — `build/`, `vendor/`, `gamepkg/`.
- `vendor/`, `gamepkg/` — gitignored snapshots (see above).
  `build/` — outputs + raw screenshots; tracked captures live in
  `screenshots/` (`idle.png`, `tap-place-house.png`, `drag-orbit.png`).

## Validation (2026-12-26/27, systole-arm64 emulator, -gpu host)

- `blood check` (from android/) exit 0.
- `bash build.sh` exit 0; `llvm-nm -D` shows `ANativeActivity_onCreate`
  + `permaculture_android_run` (host getters are statically linked,
  matching the spike); `apksigner verify` OK (v3).
- Boot/install/start exit 0; idle screenshot: letterboxed desert
  terrain + HUD (title/month/money/water/manhours/Q13 LOCKED/tool
  line), tool buttons `[1] House … [4] Mesquite`, orange Next button.
- Tap (540,1264): house placed at (9,9) — marker on terrain,
  Money $10000→$6000, Manhours 40→0, Q13 "house OK", status line
  "Placed 'house' at (9, 9)." First attempt.
- Swipe drag: camera orbited (terrain rotated/shadow moved), no
  placement. HUD tap (292,1524): tool switched to well_l1.
- Final-run logcat: extraction of both game files, clean startup
  checkpoints, no traps/errors after `world loaded` (earlier failed
  iterations' rc=-2/-3/trap lines remain in the shared log buffer).
- Portrait fill (2026-12-27): the loop now advances/draws at an
  effective project size grown from the surface (fixed width 1280 in
  portrait, fixed height 720 in landscape — `eff_size` in
  src/lib.blood), so the picture covers the whole portrait screen
  instead of letterboxing; the anchored HUD keeps its geometry.
  Verified: portrait idle fills the frame, tap (540,1100) placed
  house at (10, 6) with the usual charges, HUD button tap switched
  tools, rotate to landscape kept state and re-anchored (minor
  side-bar artifact in the transition screenshot). Picking uses the
  engine's new `World.sight_now()` (fork tag v0.2.0-android.1) —
  the game's hardcoded 1280×720 sight missed every tap in portrait.
  Also fixed in passing: a recreated activity in the same process
  inherited `g_destroyed=1` and its render thread exited instantly
  (black window) — atomics now reset in `ANativeActivity_onCreate`,
  and the activity is `singleTask`.

## Known limitations / unverified

- Emulator (host GPU) only — no real-device proof.
- Pinch zoom is implemented (two-finger distance delta → pointer
  scroll) but **not verified**: `adb shell input` cannot synthesize
  two-pointer gestures. Re-baselining on pointer down/up avoids
  jumps; basic by design.
- No keyboard input (keys logged only) — HUD buttons cover tools/Next;
  camera keys (arrows/E/Q) have no touch equivalent beyond drag/pinch.
- Surface recreation after HOME/loss is coded (spike-proven path +
  painter recreation on format change) but only the simple
  create→paint→recreate-on-window-change paths were exercised here;
  rotation was exercised once (no crash, state kept, minor transient
  side bars in the capture).
- Non-sRGB surface format (deviation 3): colors render unconverted.
- `save` Outside op always refuses; remember/recall work against
  `<files_dir>/saves` but the game currently calls neither.
- If the render thread dies fatally, the window is only released at
  process death (same as spike).
