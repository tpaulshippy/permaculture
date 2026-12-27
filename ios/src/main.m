#import <UIKit/UIKit.h>

// Standard UIApplicationMain entry point. The AppDelegate class itself is
// defined in host.m (compiled into libpermaculture_ios.a by Blood); this file is
// compiled only by the final clang link in build.sh.
int main(int argc, char *argv[]) {
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil, @"AppDelegate");
    }
}
