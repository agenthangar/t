#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#include <signal.h>
#include <termios.h>
int main(int argc, char **argv) {
  if (argc == 3 && !strcmp(argv[1], "resume") && !strcmp(argv[2], "--help")) {
    puts("--no-daemon"); return 0;
  }
  if (getenv("T_TEST_IGNORE_HUP")) signal(SIGHUP, SIG_IGN);
  if (getenv("T_TEST_IGNORE_TERM")) signal(SIGTERM, SIG_IGN);
  FILE *f = fopen(getenv("T_TEST_AGENT_LOG"), "a");
  if (!f) return 2;
  char cwd[4096];
  if (!getcwd(cwd, sizeof cwd)) return 2;
  fprintf(f, "%s|%s", argv[0], cwd);
  for (int i = 1; i < argc; i++) fprintf(f, "|%s", argv[i]);
  fputc('\n', f);
  fclose(f);
  const char *sid = argc >= 3 && !strcmp(argv[1], "resume") ? argv[2] :
                    (strstr(argv[0], "codex") ? getenv("T_TEST_FRESH_SID") : NULL);
  if (getenv("T_TEST_FRESH_SID") && argc >= 3 && !strcmp(argv[1], "--session-id"))
    sid = argv[2];
  if (sid && *sid) {
    char registry[4096];
    if (strstr(argv[0], "codex")) {
      char locks[4096], lock[4096];
      snprintf(locks, sizeof locks, "%s/thread-writer-locks", getenv("CODEX_HOME"));
      mkdir(locks, 0700);
      snprintf(lock, sizeof lock, "%s/%s.lock", locks, sid);
      int fd = open(lock, O_CREAT | O_RDWR, 0600);
      if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB)) return 3;
    }
    snprintf(registry, sizeof registry, "%s/claude-sessions", getenv("XDG_CACHE_HOME"));
    mkdir(registry, 0700);
    snprintf(registry, sizeof registry, "%s/claude-sessions/%d",
             getenv("XDG_CACHE_HOME"), getpid());
    if (getenv("T_TEST_REGISTRY_SID")) sid = getenv("T_TEST_REGISTRY_SID");
    f = fopen(registry, "w");
    if (f) { fprintf(f, "%s\t%s\n", sid, cwd); fclose(f); }
  }
  const char *preview = getenv("T_TEST_STATIC_PREVIEW");
  if (preview && *preview) {
    pid_t child = fork();
    if (!child) {
      int null = open("/dev/null", O_RDWR);
      if (null < 0) _exit(7);
      dup2(null, 0); dup2(null, 1); dup2(null, 2); close(null);
      if (chdir(preview)) _exit(4);
      execlp("python3", "python3", "-m", "http.server", "0", "--bind", "localhost", (char *)NULL);
      _exit(5);
    }
    char receipt[4096];
    snprintf(receipt, sizeof receipt, "%s/preview.pid", preview);
    f = fopen(receipt, "w");
    if (f) { fprintf(f, "%d", child); fclose(f); }
    if (getenv("T_TEST_EXTRA_WORK") && !fork()) {
      execlp("sleep", "sleep", "180", (char *)NULL);
      _exit(6);
    }
  }
  const char *seconds = getenv("T_TEST_AGENT_SECONDS");
  const char *screen = getenv("T_TEST_AGENT_SCREEN");
  const char *input = getenv("T_TEST_AGENT_INPUT");
  if (input) {
    struct termios settings;
    if (tcgetattr(0, &settings)) return 7;
    cfmakeraw(&settings);
    if (tcsetattr(0, TCSANOW, &settings)) return 8;
    int fd = open(input, O_CREAT | O_WRONLY | O_APPEND, 0600);
    if (fd < 0) return 9;
    fputs("\033[?2004h", stdout);
    fputs(screen, stdout);
    fflush(stdout);
    alarm(90);
    char buffer[4096];
    ssize_t size;
    while ((size = read(0, buffer, sizeof buffer)) > 0) {
      if (write(fd, buffer, size) != size) return 10;
    }
    return 0;
  }
  if (screen) { fputs(screen, stdout); fflush(stdout); }
  sleep(seconds ? atoi(seconds) : 60);
  return 0;
}
