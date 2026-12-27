// Permaculture iOS host: UIKit glue for the Blood staticlib.
//
// Merged from the bgpu_ios triangle spike
// (~/Dev/systole/systole/demos/ios-triangle/src/host.m) and the fused
// permaculture_android host (../android/src/host.c touch ring):
// one blocking Blood export (`permaculture_ios_run`) on a render pthread;
// UIKit lifecycle callbacks on the main thread only publish atomics
// (view/size/resumed/destroyed); the destroyed view is parked in
// g_pending_release and only released by the render thread after it has
// torn down its Metal surface (permaculture_host_release_pending_layer).
//
// Additions over the triangle spike:
//   * game_dir / saves_dir C-string globals: gameDir is
//     <bundle resources>/game (absolute; the Blood side adds NO extra
//     /game segment, unlike Android's files_dir/game join), savesDir is
//     NSDocumentDirectory()/saves (created at launch). No asset
//     extraction is needed on iOS: the game ships as plain files inside
//     the .app bundle (build.sh copies project.json + scenes/main.json
//     into Permaculture.app/game/).
//   * Touch input: PermaView (multipleTouchEnabled) converts UIKit
//     touches to physical pixels and pushes them into a 128-slot ring;
//     the render thread (Blood) is the only consumer.
//   * files/log getters for the Blood IosHost service (log -> NSLog).
//   * NSLog on every touch ("PERMAIOS touch kind=...") and via log_msg.
#import <UIKit/UIKit.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import <dispatch/dispatch.h>
#import <pthread.h>
#import <stdatomic.h>
#import <stdint.h>
#import <stdlib.h>
#import <string.h>
#import <unistd.h>
#import <math.h>

// The Blood side (src/lib.blood).
extern int32_t permaculture_ios_run(void);
extern int blood_last_trap_code(void);
// Optional runtime-thread registration for staticlib hosts (weak: absent
// symbols simply mean the runtime does not need it on this thread).
extern void blood_thread_enter(void) __attribute__((weak));
extern void blood_thread_leave(void) __attribute__((weak));

static _Atomic uintptr_t g_view;
static _Atomic uintptr_t g_pending_release;
static _Atomic uint32_t g_width;
static _Atomic uint32_t g_height;
static _Atomic uint32_t g_resumed;
static _Atomic uint32_t g_destroyed;
static const char *g_game_dir;   // strdup'd in launch, process lifetime
static const char *g_saves_dir;  // strdup'd in launch, process lifetime

static void check_trap(const char *where) {
    int code = blood_last_trap_code();
    if (code != 0) NSLog(@"PERMAIOS %s: blood_last_trap_code=%d", where, code);
}

// --- Touch ring (main thread produces, Blood render thread consumes) ---

// Kinds: 0=down, 1=move, 2=up/cancel, 3=pinch (scroll = distance delta px,
// x/y = midpoint). Ported from android/src/host.c.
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
static NSUInteger g_last_pinch_count; // main thread only

static uint32_t touch_count_locked(void) {
    uint32_t head = atomic_load(&g_touch_head);
    uint32_t tail = atomic_load(&g_touch_tail);
    return (tail + TOUCH_RING_SIZE - head) % TOUCH_RING_SIZE;
}

static void touch_push(uint32_t kind, float x, float y, float scroll) {
    uint32_t tail = atomic_load(&g_touch_tail);
    uint32_t next = (tail + 1) % TOUCH_RING_SIZE;
    if (next == atomic_load(&g_touch_head)) {
        NSLog(@"PERMAIOS touch ring full; dropping kind=%u at %.1f,%.1f", kind, x, y);
        return;
    }
    NSLog(@"PERMAIOS touch kind=%u %.1f,%.1f scroll=%.1f",
          (unsigned)kind, (double)x, (double)y, (double)scroll);
    g_touch_ring[tail].kind = kind;
    g_touch_ring[tail].x = x;
    g_touch_ring[tail].y = y;
    g_touch_ring[tail].scroll = scroll;
    atomic_store(&g_touch_tail, next);
}

static CGFloat display_scale(UIView *view) {
    CGFloat scale = view.traitCollection.displayScale;
    if (scale <= 0) scale = UIScreen.mainScreen.scale;
    if (scale <= 0) scale = 1.0;
    return scale;
}

// Publishes the view's physical pixel size (bounds * scale) and sizes the
// CAMetalLayer to match. Main thread only (called from layoutSubviews and
// from the launch funnel).
static void publish_size(UIView *view) {
    if (view == nil) return;
    CGFloat scale = display_scale(view);
    CALayer *layer = view.layer;
    if ([layer isKindOfClass:[CAMetalLayer class]]) {
        CAMetalLayer *metal = (CAMetalLayer *)layer;
        metal.contentsScale = scale;
        metal.drawableSize = CGSizeMake(view.bounds.size.width * scale,
                                        view.bounds.size.height * scale);
    }
    uint32_t w = (uint32_t)lround(view.bounds.size.width * scale);
    uint32_t h = (uint32_t)lround(view.bounds.size.height * scale);
    atomic_store(&g_width, w);
    atomic_store(&g_height, h);
    NSLog(@"PERMAIOS view size %u x %u (bounds %.1f x %.1f @%.2fx)",
          (unsigned)w, (unsigned)h,
          (double)view.bounds.size.width, (double)view.bounds.size.height,
          (double)scale);
}

// --- UIView whose backing layer is a CAMetalLayer, touch producer ---

@interface PermaView : UIView
@end

@interface PermaView ()
- (void)handleTouches:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event singleKind:(uint32_t)singleKind isMove:(BOOL)isMove;
@end

@implementation PermaView

+ (Class)layerClass {
    return [CAMetalLayer class];
}

- (instancetype)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
        self.multipleTouchEnabled = YES;
    }
    return self;
}

- (void)layoutSubviews {
    [super layoutSubviews];
    publish_size(self);
}

// Converts one touch to physical pixels: locationInView: * displayScale.
- (CGPoint)pxLocation:(UITouch *)touch {
    CGPoint p = [touch locationInView:self];
    CGFloat scale = display_scale(self);
    return CGPointMake(p.x * scale, p.y * scale);
}

- (void)handleTouches:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event singleKind:(uint32_t)singleKind isMove:(BOOL)isMove {
    NSArray<UITouch *> *all = event.allTouches.allObjects;
    if (all.count >= 2) {
        // Pinch: distance between the first two touches (physical px),
        // emitted on move as kind 3 at the midpoint with scroll = delta
        // vs the stored baseline. Re-baseline whenever the count changes
        // (and after every move, like Android) so lifting/adding a
        // finger does not jump.
        CGPoint p0 = [self pxLocation:all[0]];
        CGPoint p1 = [self pxLocation:all[1]];
        float dx = (float)(p1.x - p0.x);
        float dy = (float)(p1.y - p0.y);
        float dist = sqrtf(dx * dx + dy * dy);
        if (isMove) {
            float delta = (g_last_pinch_dist > 0.0f && g_last_pinch_count == all.count)
                              ? (dist - g_last_pinch_dist)
                              : 0.0f;
            if (delta != 0.0f) {
                touch_push(3, (float)((p0.x + p1.x) * 0.5), (float)((p0.y + p1.y) * 0.5), delta);
            }
        }
        g_last_pinch_dist = dist;
        g_last_pinch_count = all.count;
        return;
    }
    // Single touch: down/move/up (cancelled arrives as up, kind 2).
    g_last_pinch_dist = 0.0f;
    g_last_pinch_count = 0;
    UITouch *touch = touches.anyObject ?: all.firstObject;
    if (touch == nil) return;
    CGPoint p = [self pxLocation:touch];
    touch_push(singleKind, (float)p.x, (float)p.y, 0.0f);
}

- (void)touchesBegan:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesBegan:touches withEvent:event];
    [self handleTouches:touches withEvent:event singleKind:0 isMove:NO];
}

- (void)touchesMoved:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesMoved:touches withEvent:event];
    [self handleTouches:touches withEvent:event singleKind:1 isMove:YES];
}

- (void)touchesEnded:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesEnded:touches withEvent:event];
    [self handleTouches:touches withEvent:event singleKind:2 isMove:NO];
}

- (void)touchesCancelled:(NSSet<UITouch *> *)touches withEvent:(UIEvent *)event {
    [super touchesCancelled:touches withEvent:event];
    [self handleTouches:touches withEvent:event singleKind:2 isMove:NO];
}

@end

static void *run_thread(void *arg);

// --- AppDelegate (legacy, no scene manifest) ---

@interface AppDelegate : NSObject <UIApplicationDelegate>
@property (nonatomic, strong) UIWindow *window;
@property (nonatomic, strong) PermaView *permaView;
@end

@implementation AppDelegate

// SDK 27 splits the legacy launch selectors: the no-options form is now
// `void`, and `application:didFinishLaunchingWithOptions:` is the BOOL
// entry UIKit actually drives. Implement both, funnelled into one guarded
// launch so a runtime that calls both cannot spawn two render threads.
- (void)perma_launch {
    static _Atomic uint32_t launched;
    if (atomic_exchange(&launched, 1) != 0) {
        NSLog(@"PERMAIOS duplicate launch callback ignored");
        return;
    }
    NSLog(@"PERMAIOS applicationDidFinishLaunching");

    // Game folder: <bundle resources>/game, shipped inside the .app
    // (no extraction on iOS). Saves: <Documents>/saves, created here.
    NSString *gameDir = [[[NSBundle mainBundle] resourcePath] stringByAppendingPathComponent:@"game"];
    NSArray<NSString *> *docPaths = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES);
    NSString *documents = docPaths.firstObject ?: NSTemporaryDirectory();
    NSString *savesDir = [documents stringByAppendingPathComponent:@"saves"];
    NSError *dirError = nil;
    [[NSFileManager defaultManager] createDirectoryAtPath:savesDir
                              withIntermediateDirectories:YES
                                               attributes:nil
                                                    error:&dirError];
    if (dirError != nil) {
        NSLog(@"PERMAIOS createDirectory saves failed: %@", dirError);
    }
    const char *gameUtf8 = [gameDir UTF8String];
    const char *savesUtf8 = [savesDir UTF8String];
    g_game_dir = strdup(gameUtf8 != NULL ? gameUtf8 : "");
    g_saves_dir = strdup(savesUtf8 != NULL ? savesUtf8 : "");
    NSLog(@"PERMAIOS game_dir=%s saves_dir=%s",
          g_game_dir != NULL ? g_game_dir : "",
          g_saves_dir != NULL ? g_saves_dir : "");

    self.window = [[UIWindow alloc] initWithFrame:UIScreen.mainScreen.bounds];
    PermaView *view = [[PermaView alloc] initWithFrame:self.window.bounds];
    self.permaView = view;
    // iOS 26+ terminates apps whose window has no rootViewController at
    // the end of launch; the PermaView itself is the controller's view.
    UIViewController *rootController = [[UIViewController alloc] init];
    rootController.view = view;
    self.window.rootViewController = rootController;
    [self.window makeKeyAndVisible];

    // Retain into g_view: the Blood loop owns the surface built on this
    // view's layer and is told (via release_pending_layer) when it may go.
    CFRetain((__bridge CFTypeRef)view);
    atomic_store(&g_view, (uintptr_t)(__bridge void *)view);
    publish_size(view);
    atomic_store(&g_resumed, 1);
    NSLog(@"PERMAIOS window/view published %p", (__bridge void *)view);

    // Spawn the detached render thread running the blocking Blood loop.
    pthread_t thread;
    int err = pthread_create(&thread, NULL, run_thread, NULL);
    if (err != 0) {
        NSLog(@"PERMAIOS pthread_create failed: %d", err);
        atomic_store(&g_destroyed, 1);
        return;
    }
    pthread_detach(thread);
    NSLog(@"PERMAIOS render thread spawned");
}

- (void)applicationDidFinishLaunching:(UIApplication *)application {
    (void)application;
    [self perma_launch];
}

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    (void)application;
    (void)launchOptions;
    [self perma_launch];
    return YES;
}

- (void)applicationDidBecomeActive:(UIApplication *)application {
    (void)application;
    atomic_store(&g_resumed, 1);
    NSLog(@"PERMAIOS applicationDidBecomeActive (resumed=1)");
}

- (void)applicationWillEnterForeground:(UIApplication *)application {
    (void)application;
    atomic_store(&g_resumed, 1);
    NSLog(@"PERMAIOS applicationWillEnterForeground (resumed=1)");
}

- (void)applicationWillResignActive:(UIApplication *)application {
    (void)application;
    atomic_store(&g_resumed, 0);
    NSLog(@"PERMAIOS applicationWillResignActive (resumed=0)");
}

- (void)applicationDidEnterBackground:(UIApplication *)application {
    (void)application;
    atomic_store(&g_resumed, 0);
    NSLog(@"PERMAIOS applicationDidEnterBackground (resumed=0)");
}

- (void)applicationWillTerminate:(UIApplication *)application {
    (void)application;
    atomic_store(&g_destroyed, 1);
    atomic_store(&g_resumed, 0);
    // Park the retained view for release by the Blood loop (after its
    // surface teardown); if it already exited, it leaks at process death.
    uintptr_t view = atomic_exchange(&g_view, 0);
    if (view != 0) atomic_store(&g_pending_release, view);
    NSLog(@"PERMAIOS applicationWillTerminate (destroyed=1, release pending=%p)", (void *)view);
}

@end

// --- Blood extern service surface (src/lib.blood: IosHost) ---

uint64_t permaculture_host_view(void) { return (uint64_t)atomic_load(&g_view); }

uint32_t permaculture_host_width(void) { return atomic_load(&g_width); }

uint32_t permaculture_host_height(void) { return atomic_load(&g_height); }

uint32_t permaculture_host_resumed(void) { return atomic_load(&g_resumed); }

uint32_t permaculture_host_destroyed(void) { return atomic_load(&g_destroyed); }

uint32_t permaculture_host_sleep_ms(uint32_t ms) {
    usleep((useconds_t)ms * 1000);
    return 0;
}

uint32_t permaculture_host_release_pending_layer(void) {
    uintptr_t pending = atomic_exchange(&g_pending_release, 0);
    if (pending != 0) {
        void *ptr = (void *)pending;
        // CFRelease on the main queue: the view (and its layer) belong to
        // the main thread, and the Blood loop runs on the render thread.
        dispatch_async(dispatch_get_main_queue(), ^{
            CFRelease((CFTypeRef)ptr);
            NSLog(@"PERMAIOS released pending layer/view %p", ptr);
        });
        return 1;
    }
    return 0;
}

const char *permaculture_host_game_dir(void) {
    return g_game_dir != NULL ? g_game_dir : "";
}

const char *permaculture_host_saves_dir(void) {
    return g_saves_dir != NULL ? g_saves_dir : "";
}

uint32_t permaculture_host_log_msg(const char *msg) {
    if (msg != NULL) NSLog(@"PERMAIOS %s", msg);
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
    @autoreleasepool {
        NSLog(@"PERMAIOS render thread start");
        if (blood_thread_enter != NULL) blood_thread_enter();
        int32_t rc = permaculture_ios_run();
        check_trap("permaculture_ios_run");
        if (blood_thread_leave != NULL) blood_thread_leave();
        NSLog(@"PERMAIOS render thread exit rc=%d", (int)rc);
        if (rc < 0) NSLog(@"PERMAIOS permaculture_ios_run failed rc=%d", (int)rc);
    }
    return NULL;
}
