// An LD_PRELOAD shim that forces bash 5.2's EXIT-trap race (#1374, #1388), from #1378's review.
//
// Right after bash forks a command, it checks for a terminating signal (execute_disk_command's
// QUIT), before it records the command as a job and waits for it. A signal acted on there runs
// the EXIT trap at once, and the trap's first simple command to complete then waits for the cut
// command and takes its status in place of its own. The window is a few instructions wide.
// Here the parent's side of fork() waits until a signal arrives, or the child has exited (it
// sent none, or sent one already: its kill() returned before its exit), or SLOWFORK_MS
// milliseconds have passed (1000 by default), so that a child which signals its parent and
// exits lands in that window every time. Nothing else changes: the child is left for bash to
// reap (WNOWAIT), and fork()'s result and errno are its own.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

pid_t fork(void) {
  static pid_t (*real_fork)(void) = 0;
  if (!real_fork) real_fork = (pid_t (*)(void))dlsym(RTLD_NEXT, "fork");
  pid_t pid = real_fork();
  if (pid <= 0) return pid;
  int32_t saved = errno;
  char *ms = getenv("SLOWFORK_MS");
  int64_t left = ms ? atoll(ms) : 1000;
  struct timespec tick = {0, 1000000};
  for (; left > 0; left--) {
    siginfo_t info = {0};
    if (waitid(P_PID, (id_t)pid, &info, WEXITED | WNOHANG | WNOWAIT) == 0 && info.si_pid == pid)
      break;  // it exited: any signal it sent is pending here already
    if (nanosleep(&tick, 0) != 0 && errno == EINTR) break;  // a signal arrived: handled
  }
  errno = saved;
  return pid;
}
