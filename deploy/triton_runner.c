/* triton_runner — TCC-scoped launcher for the Triton daily launchd job.
 *
 * Why this exists: macOS TCC blocks bash-under-launchd from reading anything
 * under ~/Desktop, and granting Full Disk Access to /bin/bash would extend it
 * to every shell script on the machine. Copying /bin/bash to a private path
 * doesn't work either — launch constraints (macOS 14+) SIGKILL Apple platform
 * binaries run from non-system locations. So FDA is granted to this tiny
 * ad-hoc-signed binary instead. It spawns the real /bin/bash as a child;
 * children inherit TCC attribution from this responsible process, so only
 * scripts launched through this runner get the access.
 *
 * Build:  cc -O2 -o ~/Library/TritonOps/triton-runner deploy/triton_runner.c
 * Usage:  triton-runner <script> [args...]
 * NOTE: recompiling changes the cdhash — re-grant Full Disk Access after.
 */
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

int main(int argc, char *argv[]) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <script> [args...]\n", argv[0]);
        return 64;
    }
    char **child_argv = calloc((size_t)argc + 1, sizeof(char *));
    if (!child_argv) return 71;
    child_argv[0] = "/bin/bash";
    for (int i = 1; i < argc; i++) child_argv[i] = argv[i];
    child_argv[argc] = NULL;

    pid_t pid;
    int rc = posix_spawn(&pid, "/bin/bash", NULL, NULL, child_argv, environ);
    if (rc != 0) {
        fprintf(stderr, "posix_spawn /bin/bash: %s\n", strerror(rc));
        return 71;
    }
    int status = 0;
    if (waitpid(pid, &status, 0) < 0) return 71;
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 70;
}
