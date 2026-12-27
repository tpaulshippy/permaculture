# permaculture_ios — fused Systole iOS build for Permaculture

An iOS Simulator build of the Permaculture game (`../src/game.blood`,
package `permaculture`) running on the Systole engine from the local
fork (`~/Dev/systole`, HEAD `b30562d` + `c7b97e0` — the bgpu Metal iOS
patches from the android branch plus the `ios-triangle` spike). It is
the iOS counterpart of `../android/` (fused Android build, proved on
emulator) fused with the `bgpu_ios` triangle spike
(`~/Dev/systole/systole/demos/ios-triangle/`). Everything lives in this
`ios/` folder; the game's own files are untouched (they are *copied*,
see "Workspace setup").

**Status: G0 (build/link) PASS, G1 (run+screenshot) PASS** — booted in
the iPhone 16 Pro Max simulator (iOS 26.5): idle screenshot shows the
full letterboxed terrain + HUD (`screenshots/idle.png`), identical to
the Android emulator build. Touch is unverified on iOS (`simctl`
cannot inject taps; the host logs touches from manual Simulator-window
clicks). Two iOS-26.5/simulator findings from the spike apply here:
the window needs a `rootViewController`, and bgpu `configure`'s
background-thread layer setters raise a caught UIKit exception per
launch (host pre-sets the same properties; see Validation).

## Design

Adapted from `permaculture_android` (`../android/`, single blocking
`@export` + C host publishing atomics + touch ring + viewer paint loop
+ tick accumulator) fused with the `bgpu_ios` triangle spike (Metal/
UiKit instance, `BGPUView` ObjC host, Blood staticlib + final clang
link):

- **One blocking Blood export** `permaculture_ios_run` on a render
  pthread spawned by the legacy `AppDelegate` (host.m). The `std.rt`
  Shared-handle bridge is sealed from user code, so there are no
  per-frame exports — the spikes' finding, kept. UIKit lifecycle
  callbacks on the main thread only publish atomics
  (view/size/resumed/destroyed); the destroyed view is parked and
  released by the render thread only after surface teardown
  (`permaculture_host_release_pending_layer`, which `CFRelease`s the
  view via `dispatch_async` to the main queue). `blood_thread_enter`/
  `blood_thread_leave` are weak (absent symbols are fine), the render
  thread runs inside `@autoreleasepool`, and `blood_last_trap_code()`
  is checked and logged right after the export returns.
- **Loop** (src/lib.blood `run_impl`, verbatim from `permaculture_android`
  apart from the host substitutions below): parse `game/project.json`
  → wait for view → build app (Metal-only `.UiKit` instance, see
  below; device with `downlevel_defaults().using_resolution(adapter.limits())`,
  FIFO preferred) → `systole_view.Painter.new` → load scene with
  `systole.load<permaculture.Parts>`, set theme/graphite fonts the way
  `serve.blood` Running + `Project.font_info` do (embedded theme fonts
  via `systole_view.theme_font`) → loop { view gone/changed → destroy
  surface, release pending layer, re-attach (recreate painter if the
  surface format changed); resize → reconfigure; drain touch queue →
  `World.point` in project pixels via `systole_view.fit`; due ticks
  (TICK=1e9/60, MOST_DUE=4, owed accumulator from pkg/cli/host.blood)
  via `systole.advance(world, log, w, h, permaculture.tick)` under
  `Outside.Ios`; paused → sleep; scenery rebuilt when `world.tick`
  moved (or `systole.message_picture` on trouble); paint block adapted
  from viewer.blood: wanted pictures/fonts/models/light via
  `systole_view` shot loaders with `assets=[<game>/assets]`,
  Timeout/Occluded → retry, Outdated/suboptimal → reconfigure,
  Lost/Validation → recreate surface. Cleanup closes
  surface→device→adapter→instance; the painter is dropped before
  `destroy_app` closes the device.
- **Metal instance setup** (copied from the triangle spike's
  src/lib.blood, field paths verified in the vendored bgpu-types):
  `InstanceDescriptor { backends: .METAL, display: .Some(.UiKit),
  backend_options: bgpu_types.BackendOptions { metal:
  bgpu_types.MetalBackendOptions { msl_version: .Some(.Version3_1) } } }`
  and `WindowHandle { display: .Some(.UiKit), window: .UiKit { ui_view: view } }`.
  `PermaView`'s `+layerClass` returns `CAMetalLayer`, so bgpu's Metal
  `layer_on_view` finds a `CAMetalLayer` root layer on the view
  instead of creating its own sublayer; `layoutSubviews` publishes
  physical pixels (`bounds * displayScale`) and sizes
  `layer.contentsScale`/`layer.drawableSize` to match.
- **Outside.Ios layer** (in src/lib.blood, `Outside.Android` semantics
  with iOS paths): read/open read from `<bundle resources>/game/`
  (Refusal `no_file` on miss, shape copied from tick.blood) — the host
  publishes the absolute `game_dir` as a C-string global and the Blood
  side adds **no** extra `/game` segment (unlike Android's
  `files_dir/game` join); save refuses (read-only); remember/recall
  copy pkg/cli/files.blood semantics (name validated
  `[A-Za-z0-9_-]{1,64}`, atomic `.saving`+rename, saves under the
  host's `saves_dir` = `<Documents>/saves`, missing recall → `"null"`);
  reached is a noop; wish logs. `permaculture.main` (Stdio) is never
  called.
- **Input** (host.m, ported from android/src/host.c's ring): `PermaView`
  has `multipleTouchEnabled = YES`; `touchesBegan/Moved/Ended/Cancelled`
  convert `[touch locationInView:self] * displayScale` to physical
  pixels. Single touch pushes ring kind 0=down / 1=move / 2=up (cancelled
  = up). With ≥2 touches in `event.allTouches` it computes the distance
  between the first two touches and, on move, pushes kind 3 (pinch) at
  the midpoint with `scroll` = distance delta vs the stored baseline
  (re-baselined whenever the touch count changes and after every move,
  mirroring Android's pointer-down/up re-baselining). The ring is
  128 slots: head = consumer index (Blood render thread advances via
  `touch_pop()` after reading kind/x/y/scroll f32 bits), tail = producer
  (main thread); overflow drops + logs. Every pushed touch is logged:
  `PERMAIOS touch kind=%u %.1f,%.1f scroll=%.1f`. Pitch/orbit/pinch
  semantics are the game's own (tap <6px places, drag orbits,
  wheel-scroll value zooms). HUD buttons duplicate keys 1–4/N via
  `input.did`, so touch alone can play it. No keys in v1.
- **Assets**: no extraction on iOS (unlike Android's APK asset copy).
  build.sh copies `../project.json` and `../scenes/main.json` into
  `Permaculture.app/game/` inside the bundle; host.m computes
  `gameDir = [[NSBundle mainBundle] resourcePath]/game` at launch and
  creates `<Documents>/saves` (`createDirectoryAtPath` with
  intermediates) before spawning the render thread. Game files are
  then read as ordinary files by `std.sys.Fs`.
- **Launch** (SDK 27, copied from the triangle spike): the legacy
  `applicationDidFinishLaunching:` is `void` there and the BOOL entry
  is `application:didFinishLaunchingWithOptions:` — host.m implements
  both, funnelled into one atomically-guarded `perma_launch` so a
  runtime that calls both cannot spawn two render threads. Lifecycle:
  `DidBecomeActive`/`WillEnterForeground` → resumed=1;
  `WillResignActive`/`DidEnterBackground` → resumed=0;
  `WillTerminate` → destroyed=1, resumed=0 + park view as pending
  release.

## Deviations

1. **Workspace copies.** Same as `permaculture_android`: `blood check`
   from `ios/` cannot use `../` or absolute member paths, symlinked
   member dirs/files are rejected, so `workspace.blood` members are
   real directories inside `ios/`: `gamepkg/` (copy of the game
   package, toolchain line and `.Git` dep source stripped) and
   `vendor/systole/{pkg,bgpu}/` (byte copies of the local fork, HEAD
   `b30562d`+`c7b97e0`). Both are gitignored snapshots — refresh
   commands below. No statx shim is needed on iOS (that was an
   Android/bionic link quirk).
2. **Single blocking export.** As in both spikes: `std.rt.shared_mutex_*`
   is unbound in user code, so a `Shared<Mutex<Option<App>>>` cannot
   become a C-held handle. One `permaculture_ios_run` blocks on the
   render thread; the `App` lives in a Blood local across the loop.
3. **Staticlib / frameworks split.** Blood 0.0.23's `staticlib` emit
   refuses libs/frameworks/ld_flags in `package.blood`, so
   `Link { c_sources: ["src/host.m"], c_flags: ["-fobjc-arc"], libs: [] }`
   there and **all frameworks go on the final clang link** in build.sh
   (UIKit/Metal/QuartzCore/Foundation). `src/main.m` (`UIApplicationMain`)
   is compiled only by that final link, not by Blood. And the final
   link needs `-Wl,-force_load,build/libpermaculture_ios.a`:
   `main.m` names `AppDelegate` only as a string, so a plain archive
   link silently drops all Blood/host objects (33K stub binary — the
   triangle spike's finding).
4. **Surface format (non-sRGB).** Carried over from Android (verified
   there): the viewer's sRGB view-format pair traps `surface.configure`
   on the systole-arm64 emulator, and the painter's flat (non-sRGB)
   view traps `create_view` without it, so the surface is configured
   with the format's non-sRGB twin as `config.format` and sole view
   format (`config.format.remove_srgb_suffix()` in both `make_app` and
   `attach_surface`). Colors display without sRGB conversion —
   cosmetic only. **Not yet verified on iOS/Metal** (G1 blocked).
5. **Service wiring.** The export provides the concrete default layers
   the checker requires at the root (`std.sys.Clock.Live`,
   `std.sys.SystemFs`, `std.sys.SystemEnv`, `std.tasks.PoolTasks`,
   `std.mem.Arena`) — same set as Android. Package caps are
   `[.Fs, .Clock, .Env, .Stdio, .Scheduler]` (systole_view's ceiling),
   deps granted per their own manifests — cloned from
   `permaculture_android`'s package.blood with
   `permaculture_host_files_dir` split into `game_dir`/`saves_dir` and
   `release_pending_window` → `release_pending_layer`.

## Workspace setup (refresh after editing the game or the fork)

```sh
cd ios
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
cd ios
bash build.sh   # G0a staticlib + G0b final link -> build/Permaculture.app

# simulator (pick an iOS >= 17.4 device; UDID below is the iPhone 16
# Pro Max used by the triangle spike):
UDID=0255F807-08F3-4D48-AA2D-4CD2A4A93CD0
xcrun simctl boot $UDID || true
xcrun simctl bootstatus $UDID -b
xcrun simctl install $UDID build/Permaculture.app
xcrun simctl launch $UDID dev.permaculture.app
sleep 6
xcrun simctl io $UDID screenshot build/shot-idle.png
xcrun simctl spawn $UDID log show --last 2m --predicate 'process == "Permaculture"'
xcrun simctl shutdown $UDID
```

Expected picture (when G1 can run): letterboxed 1280×720 terrain+HUD
fit into the portrait iPhone screen, with `PERMAIOS …` NSLog lines
(game_dir/saves_dir, view size, render thread start, `make_app`
checkpoints, `world loaded`, no trap). `BLOOD_TARGET=ios-sim-arm64`
is the default; any non-sim target (e.g. `ios-arm64`) maps to the
`iphoneos` SDK + `arm64-apple-ios17.4` triple in build.sh — but
device signing/provisioning is not set up (see Limitations).

## Return codes (`permaculture_ios_run`)

0 clean destroy · -1 GPU init/frame fatal (or attach surface-create) ·
-2 project.json read/parse failure (or no game_dir) · -3 scene
read/load failure · attach codes -2 no config / -3 missing
instance-adapter-device / -4 bad view-size. A trap mid-run returns
0 from the export; C logs `blood_last_trap_code` (checked in the
render thread right after the export returns).

## Files

- `package.blood` — `permaculture_ios`, entry `permaculture_ios.lib`,
  FFI symbols = run export + host view/size/resumed/destroyed/sleep/
  release_pending_layer/game_dir/saves_dir/log + touch ring, C source
  `src/host.m` (`-fobjc-arc`), no libs (frameworks on the final link).
- `workspace.blood` — members `.`, `gamepkg`,
  `vendor/systole/pkg/*`, `vendor/systole/bgpu/*`, toolchain 0.0.23.
- `src/lib.blood` — IosHost extern service, Outside.Ios layer,
  project subset parse, Metal app/painter creation, tick+paint loop
  (Android loop verbatim apart from host/Metal substitutions).
- `src/host.m` — `PermaView` (`CAMetalLayer` backing, multi-touch) +
  touch ring, legacy AppDelegate (dual launch selectors, guarded),
  game/saves dir globals, `permaculture_host_*` getters, render
  pthread, trap logging.
- `src/main.m` — standard `UIApplicationMain` (final link only).
- `Info.plist` — `dev.permaculture.app`, executable `Permaculture`,
  `MinimumOSVersion 17.4`, no scene manifest (legacy AppDelegate owns
  window creation, as in the triangle spike).
- `LaunchScreen.storyboard` — triangle spike's minimal empty launch
  scene (build.sh also compiles it to `LaunchScreen.nib`).
- `build.sh` — blood staticlib → `nm -gU` symbol asserts (temp file,
  not a pipe) → final clang link with `-Wl,-force_load` → assemble
  `build/Permaculture.app` (`game/project.json`,
  `game/scenes/main.json`, PkgInfo, ibtool nib, ad-hoc codesign
  best-effort).
- `.gitignore` — `build/`, `vendor/`, `gamepkg/`.
- `vendor/`, `gamepkg/` — gitignored snapshots (see above).

## Validation (2026-12-27, Blood 0.0.23, Xcode 27.3 / SDK 27.3)

- `blood check` (from ios/): **exit 0** (`ok: check`).
- **G0 (build/link): PASS** — `bash build.sh` exit 0, twice (second
  run = clean log capture; first run's only failure was the harness's
  `tee` opening `build/build.log` before build.sh created `build/`).
  G0a staticlib: `nm -gU` shows `T _permaculture_ios_run` and all 16
  `T _permaculture_host_*` getters (view/width/height/resumed/
  destroyed/sleep_ms/release_pending_layer/game_dir/saves_dir/log_msg/
  touch_count/touch_kind/touch_x_bits/touch_y_bits/touch_scroll_bits/
  touch_pop). G0b final clang link exit 0; binary is 13M with
  `_permaculture_ios_run`/`_permaculture_host_view` present (not a
  stub — `-force_load` working). One benign warning verbatim:
  `warning[dbg_in_release]: 'dbg' is stripped in release builds (called from permaculture.Part_for_Parts); pass '--dev' or use 'blood run' to print`.
- **G1 (run+screenshot): PASS** (2026-12-27, after unblocking simctl —
  root cause was Xcode 27.3 first-launch never run; every `simctl`
  call blocks in `xcodebuild -runFirstLaunch`. Fixed with
  `sudo xcodebuild -runFirstLaunch` + iOS 27.3 runtime download).
  Booted iPhone 16 Pro Max (iOS 26.5), installed, launched: idle
  screenshot shows letterboxed terrain + full HUD, Month 1 (Jan),
  $10000 / 6000 gal / 40 mh, Q13 LOCKED (`screenshots/idle.png`).
  Two findings carried over from the spike: the window needs a
  `rootViewController` on iOS 26.5+ (host.m installs one), and bgpu
  `configure`'s background-thread layer setters raise a caught
  `_raiseExceptionForBackgroundThreadLayerPropertyModification`
  (Blood's ObjC bridge logs it; rendering continues because the host
  pre-sets the same layer properties on the main thread — proper fix
  is compare-before-set in bgpu `configure`, tracked as known issue).
  Original blocked runbook:
  ```sh
  xcrun simctl list runtimes        # should answer (wait out any
                                    # in-progress runtime download first)
  cd ios
  UDID=0255F807-08F3-4D48-AA2D-4CD2A4A93CD0
  xcrun simctl boot $UDID || true
  xcrun simctl bootstatus $UDID -b
  xcrun simctl install $UDID build/Permaculture.app
  xcrun simctl launch $UDID dev.permaculture.app
  sleep 6
  xcrun simctl io $UDID screenshot build/shot-idle.png
  xcrun simctl spawn $UDID log show --last 2m --predicate 'process == "Permaculture"' | grep -E "PERMAIOS|world loaded|trap"
  xcrun simctl shutdown $UDID
  ```
- **Touch: unverified.** `simctl` cannot inject taps; host-side touch
  logging (`PERMAIOS touch kind=…`) only fires when the Simulator
  window is clicked manually. No touch (single or pinch) proof exists
  for this iOS build yet — the ring/semantics are a direct port of the
  emulator-verified Android host.
- **Portrait fill (2026-12-27):** same `eff_size` dynamic project
  size as android/ (fixed width 1280 in portrait, height 720 in
  landscape; picking via the fork's new `World.sight_now()`).
  Rebuilt + relaunched in the simulator: idle portrait fills the
  screen with HUD anchored as usual (`screenshots/portrait.png`).

## Known limitations / unverified

- **Simulator (arm64) only** — the default and only verified-linked
  target is `ios-sim-arm64`. A real-device (`iphoneos`) build is
  wired in build.sh's target case but has no signing/provisioning
  setup; that belongs to a later Xcode project / xcodegen step (the
  triangle spike likewise stops at the simulator, noting a device
  build is a separate step). Ad-hoc `codesign … || true` here is
  simulator-grade only.
- First-frame rendering verified (G1 screenshot above). Still
  unverified on iOS: trap-freedom over a long session (the caught
  layer-property exception above), HOME/background surface-recreate
  in the fused game, rotation resize, and real-device drivers.
- **Touch + pinch unverified** on iOS (see Validation). Pinch
  re-baselining mirrors Android, where pinch itself was also
  untestable via `adb shell input`.
- No keyboard input (touch only) — HUD buttons cover tools/Next;
  camera keys (arrows/E/Q) have no touch equivalent beyond drag/pinch.
- Surface recreation after background/foreground is coded (spike-
  proven path + painter recreation on format change) but untested;
  the view is never destroyed while the app lives, so usually only a
  resize/reconfigure is needed.
- Non-sRGB surface format (deviation 4): colors render unconverted.
- `save` Outside op always refuses; remember/recall work against
  `<Documents>/saves` but the game currently calls neither.
- If the render thread dies fatally, the view is only released at
  process death (same as both spikes).
