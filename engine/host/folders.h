// What `mac.m` needs of `folders.c`, and what this program and Linux both see.
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

enum { WATCHES = 32 };

// One page of Linux's memory. `mac.c` in `guest` has the same.
struct shared {
  _Atomic uint32_t bell;      // Linux counts this up after each question
  uint32_t _[31];
  _Atomic uint32_t asleep;    // nobody looks here, so Linux has to knock
  uint32_t __[31];
  _Atomic uint32_t waits[65]; // someone in Linux sleeps until there's an answer in this queue
  uint32_t queues;
  _Atomic uint32_t watched;   // how many files and folders programs in Linux have begun to watch, and the numbers of the last ones
  uint32_t ___;
  _Atomic uint64_t watch[WATCHES];
  struct { uint64_t parts, asked, answered; uint32_t size, _; } queue[65];
};

struct folders;
struct folders *folders_start(struct shared *s, char *ram, uint64_t ram_at, uint64_t ram_size, const char *hidden, void (*wake)(void *), void *with);
void folders_knock(struct folders *f);
bool folders_know(struct folders *f, const char *path, bool may_be_open);
bool folders_find(struct folders *f, uint64_t ino, char *path);
bool folders_stop(struct folders *f);

// And of `notice.c`.
int notice_start(void (*tell)(char what, const char *path), bool (*is_own)(const char *path));
void notice(const char *path);
void notice_look(void);
bool notice_told(char what, const char *path);
void notice_forget(void);
