// Linux TestBench witness only: after execve, prevent huge coredumps from
// blocking the original crashing guest in kernel anon_pipe_write.
// No renderer, GPU memory, or guest execution state is modified.
#define _GNU_SOURCE
#include <sys/prctl.h>
#include <unistd.h>

__attribute__((constructor))
static void disable_guest_core_dump(void) {
    if (prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) != 0 ||
        prctl(PR_GET_DUMPABLE, 0L, 0L, 0L, 0L) != 0)
        _exit(125);
}
