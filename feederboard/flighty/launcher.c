/* A bundled native parent gives the Python worker a stable responsible app. */
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile sig_atomic_t worker = 0;

static void forward_signal(int signum) {
    if (worker > 0) kill((pid_t)worker, signum);
}

int main(int argc, char **argv) {
    if (argc < 2 || argv[1][0] != '/') {
        fputs("Launch through the Feederboard Flighty login agent.\n", stderr);
        return 64;
    }
    struct sigaction action = {0};
    action.sa_handler = forward_signal;
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
    pid_t child;
    int error = posix_spawn(&child, argv[1], NULL, NULL, argv + 1, environ);
    if (error) {
        fprintf(stderr, "Unable to start Flighty Python worker (OS error %d).\n", error);
        return 70;
    }
    worker = child;
    int status;
    while (waitpid(child, &status, 0) < 0) {
        if (errno != EINTR) return 70;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
