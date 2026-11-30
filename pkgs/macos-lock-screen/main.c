#include <dlfcn.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

typedef void (*sac_lock_fn)(void);

int main(void) {
  struct stat st;
  if (stat("/dev/console", &st) != 0) {
    return 1;
  }
  /* Only lock when this user owns the physical console (auto-login at boot). */
  if (st.st_uid != getuid()) {
    return 0;
  }
  sleep(2);
  if (stat("/dev/console", &st) != 0 || st.st_uid != getuid()) {
    return 0;
  }
  void *handle = dlopen(
      "/System/Library/PrivateFrameworks/login.framework/Versions/Current/login",
      RTLD_LAZY);
  if (!handle) {
    fprintf(stderr, "macos-lock-screen: dlopen login.framework failed\n");
    return 1;
  }
  sac_lock_fn lock_fn = (sac_lock_fn)dlsym(handle, "SACLockScreenImmediate");
  if (!lock_fn) {
    fprintf(stderr, "macos-lock-screen: SACLockScreenImmediate symbol not found\n");
    return 1;
  }
  lock_fn();
  return 0;
}
