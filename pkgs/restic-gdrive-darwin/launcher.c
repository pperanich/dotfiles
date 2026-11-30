#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t child_pid = -1;

static void forward_signal(int sig) {
  if (child_pid > 0) {
    kill((pid_t)child_pid, sig);
  }
}

int main(int argc, char **argv) {
  static char target[] = "/etc/restic-gdrive/run";
  char *fallback_argv[] = {target, NULL};
  char **exec_argv = (argc > 0) ? argv : fallback_argv;

  for (int attempt = 0; attempt < 30 && access(target, X_OK) != 0; attempt++) {
    sleep(1);
  }

  sigset_t block_mask, orig_mask;
  sigemptyset(&block_mask);
  sigaddset(&block_mask, SIGTERM);
  sigaddset(&block_mask, SIGINT);
  if (sigprocmask(SIG_BLOCK, &block_mask, &orig_mask) < 0) {
    perror("restic-gdrive-launcher: sigprocmask");
    return 1;
  }

  pid_t pid = fork();
  if (pid < 0) {
    perror("restic-gdrive-launcher: fork");
    return 1;
  }

  if (pid == 0) {
    sigprocmask(SIG_SETMASK, &orig_mask, NULL);
    execv(target, exec_argv);
    perror("restic-gdrive-launcher: execv /etc/restic-gdrive/run");
    _exit(127);
  }

  child_pid = (sig_atomic_t)pid;

  struct sigaction sa;
  sa.sa_handler = forward_signal;
  sigemptyset(&sa.sa_mask);
  sa.sa_flags = 0;
  sigaction(SIGTERM, &sa, NULL);
  sigaction(SIGINT, &sa, NULL);
  sigprocmask(SIG_SETMASK, &orig_mask, NULL);

  int status = 0;
  while (waitpid(pid, &status, 0) < 0) {
    if (errno == EINTR) {
      continue;
    }
    perror("restic-gdrive-launcher: waitpid");
    return 1;
  }

  if (WIFEXITED(status)) {
    return WEXITSTATUS(status);
  }
  if (WIFSIGNALED(status)) {
    return 128 + WTERMSIG(status);
  }
  return 1;
}
