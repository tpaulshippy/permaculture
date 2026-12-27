// Permaculture Android host: ANativeActivity glue for the Blood cdylib.
//
// Adapted from the proven bgpu_android spike
// (~/Dev/systole/systole/demos/android-triangle/src/host.c):
// one blocking Blood export (`permaculture_android_run`) on a render
// pthread; lifecycle/window callbacks on the main thread only publish
// atomics; the destroyed window is parked in g_pending_release and only
// released by the render thread after it has torn down its Vulkan
// surface (permaculture_host_release_pending_window).
//
// Additions over the spike:
//   * APK asset extraction: recursively copy APK assets "game/..." into
//     <internalDataDir>/game/... in onCreate, before the render thread
//     starts. Game files are always overwritten; the Blood side keeps
//     its remember/recall saves under <internalDataDir>/saves, which
//     extraction never touches.
//   * Touch input: the main thread drains the AInputQueue in a looper
//     callback and pushes motion events into a 128-slot ring; the
//     render thread (Blood) is the only consumer. Single-consumer
//     contract: Blood reads touch_kind/x/y/scroll of the head slot,
//     then calls touch_pop().
//   * files_dir / log_msg getters for the Blood AndroidHost service.
#include <android/asset_manager.h>
#include <android/input.h>
#include <android/keycodes.h>
#include <android/looper.h>
#include <android/native_activity.h>
#include <android/window.h>
#include <android/log.h>
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define TAG "permaculture_android"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)

// The Blood side (src/lib.blood).
extern int32_t permaculture_android_run(void);
extern int blood_last_trap_code(void);
// Optional runtime-thread registration for cdylib hosts (weak: absent
// symbols simply mean the runtime does not need it on this thread).
extern void blood_thread_enter(void) __attribute__((weak));
extern void blood_thread_leave(void) __attribute__((weak));

static _Atomic uintptr_t g_window;
static _Atomic uintptr_t g_pending_release;
static _Atomic uint32_t g_width;
static _Atomic uint32_t g_height;
static _Atomic uint32_t g_resumed;
static _Atomic uint32_t g_destroyed;
static const char *g_files_dir; // activity->internalDataDir, set in onCreate

static void check_trap(const char *where) {
    int code = blood_last_trap_code();
    if (code != 0) LOGE("%s: blood_last_trap_code=%d", where, code);
}

static void on_start(ANativeActivity *activity) {
    (void)activity;
    atomic_store(&g_resumed, 1);
    LOGI("onStart");
}

static void on_resume(ANativeActivity *activity) {
    (void)activity;
    atomic_store(&g_resumed, 1);
    LOGI("onResume");
}

static void on_pause(ANativeActivity *activity) {
    (void)activity;
    atomic_store(&g_resumed, 0);
    LOGI("onPause");
}

static void on_stop(ANativeActivity *activity) {
    (void)activity;
    atomic_store(&g_resumed, 0);
    LOGI("onStop");
}

static void on_native_window_created(ANativeActivity *activity, ANativeWindow *window) {
    (void)activity;
    if (window == NULL) return;
    ANativeWindow_acquire(window);
    int32_t w = ANativeWindow_getWidth(window);
    int32_t h = ANativeWindow_getHeight(window);
    atomic_store(&g_window, (uintptr_t)window);
    atomic_store(&g_width, w > 0 ? (uint32_t)w : 0);
    atomic_store(&g_height, h > 0 ? (uint32_t)h : 0);
    LOGI("window created %p %dx%d", (void *)window, (int)w, (int)h);
}

static void on_native_window_resized(ANativeActivity *activity, ANativeWindow *window) {
    (void)activity;
    if (window == NULL) return;
    int32_t w = ANativeWindow_getWidth(window);
    int32_t h = ANativeWindow_getHeight(window);
    atomic_store(&g_width, w > 0 ? (uint32_t)w : 0);
    atomic_store(&g_height, h > 0 ? (uint32_t)h : 0);
    LOGI("window resized %p %dx%d", (void *)window, (int)w, (int)h);
}

static void on_native_window_destroyed(ANativeActivity *activity, ANativeWindow *window) {
    (void)activity;
    if (window == NULL) return;
    // Park, don't release: the render thread tears down its surface first,
    // then calls permaculture_host_release_pending_window().
    atomic_store(&g_pending_release, (uintptr_t)window);
    if (atomic_load(&g_window) == (uintptr_t)window) atomic_store(&g_window, 0);
    LOGI("window destroyed %p (release pending surface teardown)", (void *)window);
}

static void on_destroy_activity(ANativeActivity *activity) {
    (void)activity;
    atomic_store(&g_destroyed, 1);
    LOGI("onDestroy");
}

// --- statx shim (link compatibility; same as the bgpu_android spike) ---
// bgpu's System service declares statx for @target(os: "linux"), which
// Blood's Android targets also match, but Blood 0.0.23 links against the
// API 28 sysroot even for --target aarch64-unknown-linux-android30
// (verified: ld.lld still resolves against .../aarch64-linux-android/28/
// libc.so and fails `undefined symbol: statx` without this shim), and
// bionic gained statx only in API 30. bgpu's only caller
// (device_numbers) returns early unless the target OS is Linux, so on
// Android this is never called; implement it faithfully via the syscall
// anyway (struct statx is a fixed 256-byte kernel ABI; bgpu passes
// a [u32; 64] buffer). The vendored fix belongs in bgpu's @target guards.
#ifndef SYS_statx
#define SYS_statx 383 // aarch64 __NR_statx
#endif

__attribute__((visibility("default"))) int statx(int dirfd, const char *path, int flags, unsigned int mask, void *buf_out) {
    unsigned char tmp[256];
    memset(tmp, 0, sizeof(tmp));
    long rc = syscall(SYS_statx, dirfd, path, flags, mask, tmp);
    if (rc == 0 && buf_out != NULL) memcpy(buf_out, tmp, sizeof(tmp));
    return (int)rc;
}

// --- Asset extraction (APK assets/game/... -> internalDataDir/game/...) ---

static int make_parent_dirs(const char *path) {
    // mkdir -p every parent prefix of path (path itself is a file).
    char buf[1024];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(buf)) return -1;
    memcpy(buf, path, len + 1);
    for (size_t i = 1; i < len; i++) {
        if (buf[i] == '/') {
            buf[i] = '\0';
            if (mkdir(buf, 0755) != 0 && errno != EEXIST) return -1;
            buf[i] = '/';
        }
    }
    return 0;
}

static int make_dirs(const char *path) {
    char buf[1024];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(buf)) return -1;
    memcpy(buf, path, len + 1);
    for (size_t i = 1; i <= len; i++) {
        if (buf[i] == '/' || buf[i] == '\0') {
            char saved = buf[i];
            buf[i] = '\0';
            if (buf[0] != '\0' && mkdir(buf, 0755) != 0 && errno != EEXIST) return -1;
            buf[i] = saved;
        }
    }
    return 0;
}

static void copy_one_asset(AAssetManager *mgr, const char *asset_path, const char *dest_base) {
    char dest[1024];
    if (snprintf(dest, sizeof(dest), "%s/%s", dest_base, asset_path) >= (int)sizeof(dest)) {
        LOGE("extract: path too long: %s", asset_path);
        return;
    }
    AAsset *asset = AAssetManager_open(mgr, asset_path, AASSET_MODE_STREAMING);
    if (asset == NULL) {
        LOGE("extract: cannot open asset %s", asset_path);
        return;
    }
    if (make_parent_dirs(dest) != 0) {
        LOGE("extract: cannot make directories for %s", dest);
        AAsset_close(asset);
        return;
    }
    FILE *out = fopen(dest, "wb");
    if (out == NULL) {
        LOGE("extract: cannot open %s for writing", dest);
        AAsset_close(asset);
        return;
    }
    char chunk[8192];
    long long total = 0;
    int n;
    while ((n = AAsset_read(asset, chunk, sizeof(chunk))) > 0) {
        if (fwrite(chunk, 1, (size_t)n, out) != (size_t)n) {
            LOGE("extract: short write to %s", dest);
            break;
        }
        total += n;
    }
    fclose(out);
    AAsset_close(asset);
    LOGI("extracted %s -> %s (%lld bytes)", asset_path, dest, total);
}

static void copy_asset_dir(AAssetManager *mgr, const char *asset_dir, const char *dest_base) {
    AAssetDir *dir = AAssetManager_openDir(mgr, asset_dir);
    if (dir == NULL) {
        LOGE("extract: cannot open asset dir %s", asset_dir);
        return;
    }
    // Collect entry names before opening anything: opening assets while
    // iterating an AAssetDir ends the iteration after the first entry
    // on this stack (observed: "game" listed project.json, then stopped).
    char **names = NULL;
    size_t count = 0;
    size_t cap = 0;
    const char *name;
    while ((name = AAssetDir_getNextFileName(dir)) != NULL) {
        if (count == cap) {
            cap = cap == 0 ? 16 : cap * 2;
            names = realloc(names, cap * sizeof(char *));
        }
        names[count++] = strdup(name);
    }
    LOGI("extract: %zu entries in %s", count, asset_dir);
    AAssetDir_close(dir);
    for (size_t i = 0; i < count; i++) {
        name = names[i];
        char child[1024];
        if (asset_dir[0] == '\0') {
            snprintf(child, sizeof(child), "%s", name);
        } else {
            snprintf(child, sizeof(child), "%s/%s", asset_dir, name);
        }
        // openDir() also succeeds for plain files on this NDK, so probe by
        // opening the asset: a nonzero length means a real file. (A
        // zero-byte file would be misread as a directory; the game ships
        // none. Directories open with length 0 or fail to open.)
        AAsset *probe = AAssetManager_open(mgr, child, AASSET_MODE_BUFFER);
        if (probe != NULL && AAsset_getLength64(probe) > 0) {
            AAsset_close(probe);
            copy_one_asset(mgr, child, dest_base);
            free(names[i]);
            continue;
        }
        if (probe != NULL) AAsset_close(probe);
        AAssetDir *sub = AAssetManager_openDir(mgr, child);
        if (sub != NULL) {
            AAssetDir_close(sub);
            char dest[1024];
            snprintf(dest, sizeof(dest), "%s/%s", dest_base, child);
            if (make_dirs(dest) != 0) LOGE("extract: cannot make dir %s", dest);
            copy_asset_dir(mgr, child, dest_base);
        } else {
            LOGE("extract: cannot open asset %s as file or dir", child);
        }
        free(names[i]);
    }
    free(names);
}

static void extract_game_assets(ANativeActivity *activity) {
    if (activity == NULL || activity->assetManager == NULL || g_files_dir == NULL) {
        LOGE("extract: no asset manager or internal data dir");
        return;
    }
    LOGI("extracting APK assets/game into %s/game", g_files_dir);
    // Generic recursion over "game/" first. Verified on the systole-arm64
    // emulator (API 34): AAssetManager_openDir lists only files directly
    // in a directory -- subdirectory entries are NOT synthesized ("game"
    // lists project.json but not scenes/, and "" lists nothing), although
    // openDir("game/scenes") and opening "game/scenes/main.json" by path
    // both work. So the game's two shipped files are also copied by
    // their known paths; on a stack whose listings include subdirectories
    // the recursion above already copied them and this just overwrites
    // with identical bytes.
    copy_asset_dir(activity->assetManager, "game", g_files_dir);
    copy_one_asset(activity->assetManager, "game/project.json", g_files_dir);
    copy_one_asset(activity->assetManager, "game/scenes/main.json", g_files_dir);
}

// --- Touch ring (main thread produces, Blood render thread consumes) ---

// Kinds: 0=down, 1=move, 2=up/cancel, 3=pinch (scroll = distance delta px,
// x/y = midpoint).
#define TOUCH_RING_SIZE 128
typedef struct {
    uint32_t kind;
    float x;
    float y;
    float scroll;
} TouchEvent;

static TouchEvent g_touch_ring[TOUCH_RING_SIZE];
static _Atomic uint32_t g_touch_head; // consumer (Blood) advances
static _Atomic uint32_t g_touch_tail; // producer (main thread) advances
static float g_last_pinch_dist;       // main thread only

static uint32_t touch_count_locked(void) {
    uint32_t head = atomic_load(&g_touch_head);
    uint32_t tail = atomic_load(&g_touch_tail);
    return (tail + TOUCH_RING_SIZE - head) % TOUCH_RING_SIZE;
}

static void touch_push(uint32_t kind, float x, float y, float scroll) {
    uint32_t tail = atomic_load(&g_touch_tail);
    uint32_t next = (tail + 1) % TOUCH_RING_SIZE;
    if (next == atomic_load(&g_touch_head)) {
        LOGE("touch ring full; dropping kind=%u at %.1f,%.1f", kind, x, y);
        return;
    }
    g_touch_ring[tail].kind = kind;
    g_touch_ring[tail].x = x;
    g_touch_ring[tail].y = y;
    g_touch_ring[tail].scroll = scroll;
    atomic_store(&g_touch_tail, next);
}

static float motion_axis(AInputEvent *event, int axis, size_t pointer) {
    return AMotionEvent_getAxisValue(event, axis, pointer);
}

static void handle_motion_event(AInputEvent *event) {
    int32_t action = AMotionEvent_getAction(event);
    int32_t masked = action & AMOTION_EVENT_ACTION_MASK;
    size_t pointer_count = AMotionEvent_getPointerCount(event);
    if (pointer_count >= 2) {
        float x0 = motion_axis(event, AMOTION_EVENT_AXIS_X, 0);
        float y0 = motion_axis(event, AMOTION_EVENT_AXIS_Y, 0);
        float x1 = motion_axis(event, AMOTION_EVENT_AXIS_X, 1);
        float y1 = motion_axis(event, AMOTION_EVENT_AXIS_Y, 1);
        float dx = x1 - x0;
        float dy = y1 - y0;
        float dist = sqrtf(dx * dx + dy * dy);
        if (masked == AMOTION_EVENT_ACTION_MOVE) {
            float delta = (g_last_pinch_dist > 0.0f) ? (dist - g_last_pinch_dist) : 0.0f;
            if (delta != 0.0f) {
                touch_push(3, (x0 + x1) * 0.5f, (y0 + y1) * 0.5f, delta);
            }
        }
        if (masked == AMOTION_EVENT_ACTION_POINTER_DOWN || masked == AMOTION_EVENT_ACTION_POINTER_UP) {
            // Re-baseline so lifting/adding a finger does not jump.
            g_last_pinch_dist = dist;
        } else if (masked == AMOTION_EVENT_ACTION_MOVE) {
            g_last_pinch_dist = dist;
        }
        return;
    }
    if (pointer_count == 1) {
        g_last_pinch_dist = 0.0f;
        float x = motion_axis(event, AMOTION_EVENT_AXIS_X, 0);
        float y = motion_axis(event, AMOTION_EVENT_AXIS_Y, 0);
        switch (masked) {
            case AMOTION_EVENT_ACTION_DOWN:
                touch_push(0, x, y, 0.0f);
                break;
            case AMOTION_EVENT_ACTION_MOVE:
                touch_push(1, x, y, 0.0f);
                break;
            case AMOTION_EVENT_ACTION_UP:
            case AMOTION_EVENT_ACTION_CANCEL:
                touch_push(2, x, y, 0.0f);
                break;
            default:
                break;
        }
    }
}

static int input_looper_callback(int fd, int events, void *data) {
    (void)fd;
    (void)events;
    AInputQueue *queue = (AInputQueue *)data;
    AInputEvent *event = NULL;
    while (AInputQueue_getEvent(queue, &event) >= 0) {
        int32_t type = AInputEvent_getType(event);
        if (type == AINPUT_EVENT_TYPE_MOTION) {
            handle_motion_event(event);
        } else if (type == AINPUT_EVENT_TYPE_KEY) {
            LOGI("key event action=%d code=%d (ignored v1)", (int)AKeyEvent_getAction(event), (int)AKeyEvent_getKeyCode(event));
        }
        AInputQueue_finishEvent(queue, event, 1);
        event = NULL;
    }
    return 1;
}

static void on_input_queue_created(ANativeActivity *activity, AInputQueue *queue) {
    (void)activity;
    if (queue == NULL) return;
    AInputQueue_attachLooper(queue, ALooper_forThread(), 1, input_looper_callback, queue);
    LOGI("input queue attached");
}

static void on_input_queue_destroyed(ANativeActivity *activity, AInputQueue *queue) {
    (void)activity;
    (void)queue;
    LOGI("input queue destroyed");
}

// --- Blood extern service surface (src/lib.blood: AndroidHost) ---

uint64_t permaculture_host_window(void) { return (uint64_t)atomic_load(&g_window); }

uint32_t permaculture_host_width(void) { return atomic_load(&g_width); }

uint32_t permaculture_host_height(void) { return atomic_load(&g_height); }

uint32_t permaculture_host_resumed(void) { return atomic_load(&g_resumed); }

uint32_t permaculture_host_destroyed(void) { return atomic_load(&g_destroyed); }

uint32_t permaculture_host_sleep_ms(uint32_t ms) {
    usleep((useconds_t)ms * 1000);
    return 0;
}

uint32_t permaculture_host_release_pending_window(void) {
    uintptr_t pending = atomic_exchange(&g_pending_release, 0);
    if (pending != 0) {
        ANativeWindow_release((ANativeWindow *)pending);
        LOGI("released pending window %p", (void *)pending);
        return 1;
    }
    return 0;
}

const char *permaculture_host_files_dir(void) {
    return g_files_dir != NULL ? g_files_dir : "";
}

uint32_t permaculture_host_log_msg(const char *msg) {
    if (msg != NULL) __android_log_print(ANDROID_LOG_INFO, TAG, "%s", msg);
    return 0;
}

uint32_t permaculture_host_touch_count(void) { return touch_count_locked(); }

// Head-slot getters. Single-consumer contract: Blood reads kind/x/y/scroll
// of the head slot and only then calls permaculture_host_touch_pop(), so
// the producer (which never writes at or behind head) cannot race it.
uint32_t permaculture_host_touch_kind(void) {
    if (touch_count_locked() == 0) return 0;
    return g_touch_ring[atomic_load(&g_touch_head)].kind;
}

uint32_t permaculture_host_touch_x_bits(void) {
    if (touch_count_locked() == 0) return 0;
    uint32_t bits = 0;
    float v = g_touch_ring[atomic_load(&g_touch_head)].x;
    memcpy(&bits, &v, sizeof(bits));
    return bits;
}

uint32_t permaculture_host_touch_y_bits(void) {
    if (touch_count_locked() == 0) return 0;
    uint32_t bits = 0;
    float v = g_touch_ring[atomic_load(&g_touch_head)].y;
    memcpy(&bits, &v, sizeof(bits));
    return bits;
}

uint32_t permaculture_host_touch_scroll_bits(void) {
    if (touch_count_locked() == 0) return 0;
    uint32_t bits = 0;
    float v = g_touch_ring[atomic_load(&g_touch_head)].scroll;
    memcpy(&bits, &v, sizeof(bits));
    return bits;
}

uint32_t permaculture_host_touch_pop(void) {
    if (touch_count_locked() == 0) return 0;
    uint32_t head = atomic_load(&g_touch_head);
    atomic_store(&g_touch_head, (head + 1) % TOUCH_RING_SIZE);
    return 1;
}

// --- Render thread ---

static void *run_thread(void *arg) {
    (void)arg;
    LOGI("render thread start");
    if (blood_thread_enter != NULL) blood_thread_enter();
    int32_t rc = permaculture_android_run();
    check_trap("permaculture_android_run");
    if (blood_thread_leave != NULL) blood_thread_leave();
    LOGI("render thread exit rc=%d", (int)rc);
    if (rc < 0) LOGE("permaculture_android_run failed rc=%d", (int)rc);
    return NULL;
}

__attribute__((visibility("default"))) void ANativeActivity_onCreate(ANativeActivity *activity, void *savedState, size_t savedStateSize) {
    (void)savedState;
    (void)savedStateSize;
    LOGI("ANativeActivity_onCreate");

    // A recreated activity in the same process must not inherit the
    // previous instance's terminal flags: the Blood loop polls
    // g_destroyed and would exit rc=0 before the first window arrives.
    atomic_store(&g_destroyed, 0);
    atomic_store(&g_resumed, 0);
    atomic_store(&g_window, 0);
    atomic_store(&g_pending_release, 0);

    g_files_dir = activity != NULL ? activity->internalDataPath : NULL;
    if (g_files_dir != NULL) LOGI("internalDataPath=%s", g_files_dir);

    // Extract the game's project/scene over any previous copy before the
    // Blood loop can read them. saves/ is never touched here.
    extract_game_assets(activity);

    // The looper must exist before onInputQueueCreated attaches to it.
    ALooper_prepare(ALOOPER_PREPARE_ALLOW_NON_CALLBACKS);

    activity->callbacks->onStart = on_start;
    activity->callbacks->onResume = on_resume;
    activity->callbacks->onPause = on_pause;
    activity->callbacks->onStop = on_stop;
    activity->callbacks->onDestroy = on_destroy_activity;
    activity->callbacks->onNativeWindowCreated = on_native_window_created;
    activity->callbacks->onNativeWindowResized = on_native_window_resized;
    activity->callbacks->onNativeWindowDestroyed = on_native_window_destroyed;
    activity->callbacks->onInputQueueCreated = on_input_queue_created;
    activity->callbacks->onInputQueueDestroyed = on_input_queue_destroyed;

    pthread_t thread;
    int err = pthread_create(&thread, NULL, run_thread, NULL);
    if (err != 0) {
        LOGE("pthread_create failed: %d", err);
        atomic_store(&g_destroyed, 1);
        return;
    }
    pthread_detach(thread);
    LOGI("render thread spawned");
}
