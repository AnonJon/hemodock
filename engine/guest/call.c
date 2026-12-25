// A container wants something on the Mac, at the port in $TCPORIGDSTADDR, and is connected to this program's input. The Mac hears of it, and
// calls back if it can. It's done this way around because calls from the Mac are fast, end properly, and never bother its firewall.
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

// Moves everything from one to the other, then says that nothing more comes. The Mac misses some of these goodbyes when they come through its
// own door, so in `parts` each piece says how long it is first, and the end is a piece of 0 bytes.
static void move(int from, int to, int parts) {
  static struct { uint32_t size; char b[1 << 18]; } p;
  for (ssize_t n = 1; n > 0;) {
    n = read(from, p.b, sizeof p.b);
    if (n < 0) n = 0;
    p.size = (uint32_t)n;
    if (!n && !parts) break;
    const char *at = parts ? (char *)&p : p.b;
    for (ssize_t left = n + (parts ? 4 : 0), w; left; at += w, left -= w)
      if ((w = write(to, at, (size_t)left)) <= 0) { shutdown(from, SHUT_RDWR); shutdown(to, SHUT_RDWR); return; }
  }
  if (!parts) shutdown(to, SHUT_WR);
}

int main(void) {
  signal(SIGPIPE, SIG_IGN);
  const char *wanted = strrchr(getenv("TCPORIGDSTADDR") ?: ":0", ':') + 1;
  // The first free port from here on. Two of these programs never get the same one, since only one of them can listen there.
  int ear, on = 1, free_port = 0;
  struct sockaddr_in at = {.sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  for (int i = 0; i < 4000 && !free_port; i++) {
    int here = 61000 + (getpid() + i) % 4000;
    at.sin_port = htons((uint16_t)here);
    ear = socket(AF_INET, SOCK_STREAM, 0);
    setsockopt(ear, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
    if (!bind(ear, (struct sockaddr *)&at, sizeof at) && !listen(ear, 8)) free_port = here; else close(ear);
  }
  if (!free_port) return 1;

  struct { uint16_t family, none; uint32_t port, who; uint8_t rest[4]; } mac = {AF_VSOCK, 0, 1027, 2, {0}};
  struct timeval limit = {.tv_sec = 10};
  char line[32] = {0};
  int ask = socket(AF_VSOCK, SOCK_STREAM, 0), n = snprintf(line, sizeof line, "%s %d\n", wanted, free_port);
  setsockopt(ask, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  if (connect(ask, (struct sockaddr *)&mac, sizeof mac) || write(ask, line, (size_t)n) != n || read(ask, line, 1) != 1) return 1;

  // It says whether its call came through. If not, this connection has to do, which is slower.
  int called = line[0] == 'y', call = ask;
  if (called) {
    struct pollfd p = {.fd = ear, .events = POLLIN};
    if (poll(&p, 1, 20000) <= 0 || (call = accept(ear, NULL, NULL)) < 0) return 1;
    close(ask);
    setsockopt(call, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
  }
  close(ear);
  limit.tv_sec = 0;
  setsockopt(call, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  setsockopt(0, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
  pid_t other = fork();
  if (other < 0) return 1;
  if (!other) { move(call, 0, 0); _exit(0); }
  move(0, call, !called);
  waitpid(other, NULL, 0);
}
