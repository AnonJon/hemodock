// Hears of changes in a few files at once. FSEvents tells of everything in a folder, but 12 ms late. For what programs in Linux watch, there's
// another way, which takes less than one but needs each file open: kqueue. It only makes things faster. FSEvents still has the last word, and
// says nothing when it's what Linux has heard already. All of this happens on one queue of `mac.m`.
#include "folders.h"
#include <dirent.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { MOST_IN_FOLDER = 1000, MOST = 4000, QUIET = 20000000 /* ns */, RECENT = 1024 };

struct seen { char *name; uint64_t ino, told; int fd; };
// Something that a program in Linux watches: a folder, or a file, which then has nothing in it.
struct watch { struct watch *next; char *path; int fd; uint64_t ino, told; struct seen *in; size_t n; bool is_folder; };
static struct watch *all;
static int count, events = -1;
static void (*tell)(char, const char *);
static bool (*is_own)(const char *);
// What was told lately, and what it was like then. Nothing at all when it was gone.
static struct { uint64_t path, at; struct timespec changed; char what; } recent[RECENT];

static uint64_t now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static uint64_t hash(const char *s) { uint64_t h = 14695981039346656037ull; while (*s) h = (h ^ (uint8_t)*s++) * 1099511628211ull; return h; }
static bool same(struct timespec a, struct timespec b) { return a.tv_sec == b.tv_sec && a.tv_nsec == b.tv_nsec; }

static int open_one(const char *path, struct watch *w) {
  if (count >= MOST) return -1;
  int fd = open(path, O_EVTONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
  if (fd < 0) return -1;
  struct kevent e;
  EV_SET(&e, fd, EVFILT_VNODE, EV_ADD | EV_CLEAR, NOTE_WRITE | NOTE_EXTEND | NOTE_ATTRIB | NOTE_DELETE | NOTE_RENAME, 0, w);
  kevent(events, &e, 1, NULL, 0, NULL);
  count++;
  return fd;
}
static void close_one(int fd) { if (fd >= 0) { close(fd); count--; } }

// Something that goes on changing is left to FSEvents, and so is what Linux does itself.
static void say(char what, const char *path, uint64_t *told) {
  uint64_t t = now();
  if (t - *told < QUIET || is_own(path)) return;
  *told = t;
  struct stat s;
  if (lstat(path, &s)) s = (struct stat){0};
  // When a file gets shorter, macOS only says that something about it has changed.
  if (what == 'a' && same(s.st_mtimespec, s.st_ctimespec)) what = 'm';
  uint64_t h = hash(path);
  // This is from before Linux hears of it, so that whatever comes later is told again.
  recent[h % RECENT] = (typeof(recent[0])){h, t, s.st_ctimespec, what};
  tell(what, path);
}
// Whether Linux has heard of this already, just as it is now.
bool notice_told(char what, const char *path) {
  uint64_t h = hash(path);
  typeof(recent[0]) r = recent[h % RECENT];
  if (r.path != h || now() - r.at > 5000000000ull || (r.what != what && what != 'a')) return false;
  struct stat s;
  if (lstat(path, &s)) s = (struct stat){0};
  return same(s.st_ctimespec, r.changed);
}

static int by_name(const void *a, const void *b) { return strcmp(((const struct seen *)a)->name, ((const struct seen *)b)->name); }
// Compares what's in a folder with what was there before.
static void compare(struct watch *w, bool quiet) {
  DIR *d = opendir(w->path);
  if (!d) return;
  struct seen *in = calloc(MOST_IN_FOLDER, sizeof *in);
  size_t n = 0;
  for (struct dirent *e; in && (e = readdir(d));) {
    if (!strcmp(e->d_name, ".") || !strcmp(e->d_name, "..")) continue;
    if (n == MOST_IN_FOLDER) { while (n) free(in[--n].name); break; }
    // Only what's in plain files changes without a word from the folder.
    in[n++] = (struct seen){.name = strdup(e->d_name), .ino = e->d_ino, .fd = e->d_type == DT_REG ? -2 : -1};
  }
  closedir(d);
  qsort(in, n, sizeof *in, by_name);
  char path[PATH_MAX];
  for (size_t i = 0, k = 0; i < n || k < w->n;) {
    int c = i == n ? 1 : k == w->n ? -1 : strcmp(in[i].name, w->in[k].name);
    struct seen *new = c <= 0 ? &in[i++] : NULL, *old = c >= 0 ? &w->in[k++] : NULL;
    if (strlcpy(path, w->path, PATH_MAX) + 1 >= PATH_MAX || strlcat(path, "/", PATH_MAX) >= PATH_MAX || strlcat(path, (new ? new : old)->name, PATH_MAX) >= PATH_MAX) continue;
    bool is_same = new && old && new->ino == old->ino;
    if (new && old) new->told = old->told;
    if (is_same) new->fd = old->fd;
    else if (old) close_one(old->fd);
    if (new && new->fd == -2) new->fd = open_one(path, w);
    uint64_t never = 0;
    if (!is_same && !quiet && n) say('n', path, new ? &new->told : &never);
  }
  for (size_t k = 0; k < w->n; k++) free(w->in[k].name);
  free(w->in);
  w->in = in;
  w->n = n;
}

static void drop(struct watch *w) {
  struct watch **at = &all;
  while (*at != w) at = &(*at)->next;
  *at = w->next;
  for (size_t k = 0; k < w->n; k++) { close_one(w->in[k].fd); free(w->in[k].name); }
  free(w->in);
  close_one(w->fd);
  free(w->path);
  free(w);
}

// A program in Linux watches this from now on.
void notice(const char *path) {
  struct stat s;
  if (events < 0 || lstat(path, &s) || !(S_ISDIR(s.st_mode) || S_ISREG(s.st_mode))) return;
  for (struct watch *w = all; w; w = w->next) if (w->ino == s.st_ino && !strcmp(w->path, path)) return;
  struct watch *w = calloc(1, sizeof *w);
  if (!w) return;
  *w = (struct watch){.next = all, .path = strdup(path), .ino = s.st_ino, .is_folder = S_ISDIR(s.st_mode)};
  if ((w->fd = open_one(path, w)) < 0) { free(w->path); free(w); return; }
  all = w;
  if (w->is_folder) compare(w, true);
}

// Something has happened.
void notice_look(void) {
  struct kevent e[32];
  struct timespec none = {0};
  for (int n; (n = kevent(events, NULL, 0, e, 32, &none)) > 0;) {
    for (int i = 0; i < n; i++) {
      struct watch *w = all;
      while (w && w != e[i].udata) w = w->next;
      if (!w) continue; // it went just before
      int fd = (int)e[i].ident;
      char kind = e[i].fflags & (NOTE_WRITE | NOTE_EXTEND) ? 'm' : 'a';
      if (fd != w->fd) {
        for (size_t k = 0; k < w->n; k++) {
          struct seen *x = &w->in[k];
          char path[PATH_MAX];
          // When its name changes, the folder says so.
          if (x->fd == fd && !(e[i].fflags & (NOTE_DELETE | NOTE_RENAME)) && snprintf(path, PATH_MAX, "%s/%s", w->path, x->name) < PATH_MAX) say(kind, path, &x->told);
        }
      } else if (e[i].fflags & (NOTE_DELETE | NOTE_RENAME)) {
        say('n', w->path, &w->told);
        drop(w);
        break; // the others may have been about it as well, and FSEvents knows them
      } else if (w->is_folder && e[i].fflags & NOTE_WRITE) compare(w, false);
      else if (!w->is_folder) say(kind, w->path, &w->told);
    }
  }
}

// Starts to listen, and returns what becomes readable when something has happened.
int notice_start(void (*t)(char, const char *), bool (*o)(const char *)) {
  tell = t;
  is_own = o;
  return events = kqueue();
}
// Linux is off.
void notice_forget(void) { while (all) drop(all); }
