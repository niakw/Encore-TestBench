// Linux TestBench witness only: after execve, prevent huge coredumps from
// blocking the original crashing guest in kernel anon_pipe_write.
// No renderer, GPU memory, or guest execution state is modified.
#define _GNU_SOURCE
#include <sys/prctl.h>
#include <unistd.h>

#ifdef ENCORE_SHUTDOWN_DEBUG
#include <errno.h>
#include <limits.h>
#include <stdlib.h>

// Authorize only the trusted TestBench harness (and its debugger child)
// to inspect this owned Linux process. Never enable broad ptrace access,
// elevate privileges or change dumpability in this diagnostic build.
__attribute__((constructor))
static void allow_owned_shutdown_debugger(void) {
    const char *value = getenv("ENCORE_SHUTDOWN_DEBUG_PARENT");
    if (!value) return;
    char *end = NULL;
    errno = 0;
    const long parent = strtol(value, &end, 10);
    if (!errno && end != value && *end == '\0' && parent > 1 && parent <= INT_MAX) {
        (void)prctl(PR_SET_PTRACER, parent, 0L, 0L, 0L);
    }
    unsetenv("ENCORE_SHUTDOWN_DEBUG_PARENT");
}
#else
__attribute__((constructor))
static void disable_guest_core_dump(void) {
    if (prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0 ||
        prctl(PR_GET_DUMPABLE, 0L, 0L, 0L, 0L) != 0)
        _exit(125);
}

#endif
