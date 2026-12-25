// The Mac's folders, for Linux. Apple's own way to share folders takes 48 us for each question, because every one has to wake up another
// program, and Linux again for the answer. Here Linux writes its questions into memory that both can see. While there's something to do, a
// thread of this program looks at it all the time, so an answer takes little longer than the Mac's own disk does.
//
// Linux asks in the language of FUSE, which Linux's own "virtiofs" speaks, through rings as in the Virtio standard. `mac.c` makes the device
// for it inside, and `mac.m` lets the two find each other. Nothing here trusts Linux: every number that comes from there is checked, and it can
// only name what it has found by going down from the four folders at the top, one name at a time, never through a link.
#include "folders.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/attr.h>
#include <sys/mount.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/uio.h>
#include <sys/un.h>
#include <sys/vnode.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>

// --- FUSE's messages, as far as they're used here ---

enum { LOOKUP = 1, FORGET, GETATTR, SETATTR, READLINK, SYMLINK, MKNOD = 8, MKDIR, UNLINK, RMDIR, RENAME, LINK, OPEN, READ, WRITE, STATFS, RELEASE,
  FSYNC = 20, SETXATTR, GETXATTR, LISTXATTR, REMOVEXATTR, FLUSH, INIT, OPENDIR, READDIR, RELEASEDIR, FSYNCDIR, CREATE = 35, DESTROY = 38,
  FORGET_MANY = 42, FALLOCATE, READDIRPLUS, RENAME2, LSEEK, COPY = 47 };
struct ask { uint32_t len, what; uint64_t id, node; uint32_t uid, gid, pid; uint16_t more, _; };
struct answer { uint32_t len; int32_t error; uint64_t id; };
struct attr { uint64_t ino, size, blocks, atime, mtime, ctime; uint32_t atimensec, mtimensec, ctimensec, mode, nlink, uid, gid, rdev, blksize, flags; };
struct entry { uint64_t node, generation, name_valid, attr_valid; uint32_t name_nsec, attr_nsec; struct attr attr; };
struct about { uint64_t valid; uint32_t nsec, _; struct attr attr; };
struct opened { uint64_t file; uint32_t flags; int32_t _; };
struct found { uint64_t ino, next; uint32_t length, type; };
struct init { uint32_t major, minor, ahead, flags; uint16_t background, congested; uint32_t max_write, grain; uint16_t max_pages, align; uint32_t more[8]; };
struct set { uint32_t valid, _; uint64_t file, size, owner, atime, mtime, ctime; uint32_t atimensec, mtimensec, ctimensec, mode, __, uid, gid, ___; };
struct io { uint64_t file, at; uint32_t size, flags; uint64_t owner; uint32_t open_flags, _; };

// How long Linux may go on with what it knows without asking again, in seconds. It's told of changes in the folders that containers use much
// sooner, but not in others, and macOS doesn't promise to tell of each one.
// Where a folder is only holds for a moment, which costs next to nothing when many files are used in it: someone may delete
// it, make it again, and start a container with it right after. That one would have the old folder for as long as it runs.
enum { VALID = 1, FOLDER_VALID = 5000000 /* ns */ };
enum { MOST = 1 << 20, PAGES = MOST / 4096 };

// --- what Linux knows ---

// A file or folder on the Mac. It's known by its number and not by its path, so it stays the same one when it's renamed.
struct node {
  struct node *next_by_id, *next_by_ino;
  uint64_t id, ino, known; // how many times Linux has been told of it, and hasn't forgotten it since
  dev_t dev;
  struct file *files;      // where it's open
  uint32_t uses;           // how often something was done in this folder
  struct timespec mine;    // when Linux itself last changed it
  struct timespec changed; // what it was like when Linux began to keep what's in it
  off_t size;
  uint64_t read;           // when Linux last read this folder
  uint64_t parent;         // only on disks where things can't be found by number
  char *name;
};
struct file {
  struct file *next, *next_of_node;
  uint64_t id;
  struct node *node;
  int fd, users;
  bool wrote, closed;
  bool plain; // whether it has no special rights that go when it's written to
  // For folders: what was read last, in macOS's own form, from the `first` thing on. Linux may come back to a part of the last answer.
  pthread_mutex_t lock;
  char *names;
  size_t size, room;
  uint64_t first;
  bool end;
};
struct volume { dev_t dev; bool by_number; };
// A folder that's kept open, because macOS then does things in it faster.
struct handle { uint64_t node, last; int fd, users; };
// Where something is on the Mac: a path from this folder on, or a whole one.
struct spot { int in; const char *path; };

enum { ROOT = 1, BUCKETS = 1 << 16, QUEUES = 65, THREADS = 64, HANDLES = 64 };
static const char *const TOP[] = {"/Users", "/Volumes", "/private/tmp", "/private/var/folders"};

struct ring { // the parts of a Virtio queue, and how far this side has read
  uint32_t size;
  uint64_t parts, asked, answered;
  struct { uint64_t at; uint32_t len; uint16_t flags, next; } *part;
  struct { uint16_t flags; _Atomic uint16_t n; uint16_t ring[]; } *ask;
  struct { uint16_t flags; _Atomic uint16_t n; struct { uint32_t id, len; } ring[]; } *done;
  uint16_t seen;
  os_unfair_lock lock;
};
struct folders {
  struct shared *shared;
  char *ram;
  uint64_t ram_at, ram_size;
  void (*wake)(void *);
  void *wake_with;
  uint32_t n;
  struct ring rings[QUEUES];

  os_unfair_lock lock; // for everything that Linux knows
  struct node *by_id[BUCKETS], *by_ino[BUCKETS];
  struct file *files[BUCKETS];
  uint64_t last_id, times;
  struct handle handles[HANDLES];
  struct volume volumes[32];
  int n_volumes;
  dev_t hidden_dev, main_dev;
  uint64_t hidden_ino;

  // The threads. One at most is the lookout, and the others work or sleep.
  atomic_bool looking, stop;
  atomic_int threads, idle, calls;
  _Atomic uint32_t taken;
  uint32_t turn;
  bool checking;
  pthread_mutex_t gate;
  pthread_cond_t bell, empty;
};

static uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

static struct node *by_id(struct folders *f, uint64_t id) {
  struct node *n = f->by_id[id % BUCKETS];
  while (n && n->id != id) n = n->next_by_id;
  return n;
}
static size_t place(dev_t dev, uint64_t ino) { return (ino ^ (uint64_t)dev * 7919) % BUCKETS; }

// The node for this file, a new one if need be. Linux is told of it once more. The caller has the lock.
static struct node *meet(struct folders *f, dev_t dev, uint64_t ino) {
  struct node **at = &f->by_ino[place(dev, ino)], *n = *at;
  while (n && (n->ino != ino || n->dev != dev)) n = n->next_by_ino;
  if (!n) {
    n = calloc(1, sizeof *n);
    if (!n) return NULL;
    uint64_t id = ++f->last_id;
    *n = (struct node){.id = id, .ino = ino, .dev = dev, .size = -1, .next_by_ino = *at, .next_by_id = f->by_id[id % BUCKETS]};
    *at = f->by_id[n->id % BUCKETS] = n;
  }
  n->known++;
  return n;
}
static void drop(struct folders *f, struct node *n) {
  if (n->known || n->files || n->id == ROOT) return;
  struct node **a = &f->by_id[n->id % BUCKETS], **b = &f->by_ino[place(n->dev, n->ino)];
  while (*a != n) a = &(*a)->next_by_id;
  while (*b != n) b = &(*b)->next_by_ino;
  *a = n->next_by_id;
  *b = n->next_by_ino;
  free(n->name);
  free(n);
}
static void forget(struct folders *f, uint64_t id, uint64_t times) {
  os_unfair_lock_lock(&f->lock);
  struct node *n = id == ROOT ? NULL : by_id(f, id);
  if (n) { n->known -= times < n->known ? times : n->known; drop(f, n); }
  os_unfair_lock_unlock(&f->lock);
}

// Whether things on this disk can be found by their number, which is so for all of Apple's own formats. The caller has the lock.
static bool by_number(struct folders *f, dev_t dev, struct spot at) {
  for (int i = 0; i < f->n_volumes; i++) if (f->volumes[i].dev == dev) return f->volumes[i].by_number;
  struct statfs s;
  // Something in an open folder is on the same disk, or another one is mounted there.
  if (at.in != AT_FDCWD && dev == f->main_dev) return true;
  char path[PATH_MAX];
  if (at.in != AT_FDCWD && (fcntl(at.in, F_GETPATH, path) || strlcat(path, "/", PATH_MAX) >= PATH_MAX || strlcat(path, at.path, PATH_MAX) >= PATH_MAX)) return true;
  if (statfs(at.in == AT_FDCWD ? at.path : path, &s)) return true; // it's gone already
  bool yes = s.f_flags & MNT_DOVOLFS;
  // Such a number can come back for another disk, after enough of them. Then this forgets, and looks again.
  if (f->n_volumes == 32) f->n_volumes = 0;
  f->volumes[f->n_volumes++] = (struct volume){dev, yes};
  return yes;
}

// Writes the path of a node, and of `name` in it if there's one. The caller has the lock. Folders may have been moved into each other since Linux
// saw them, so this doesn't go up forever.
static int path_up(struct folders *f, struct node *n, const char *name, char *out, int depth) {
  if (n->name) {
    struct node *up = by_id(f, n->parent);
    if (!up || depth == PATH_MAX / 2) return ESTALE;
    int e = path_up(f, up, n->name, out, depth + 1);
    if (e) return e;
  } else {
    snprintf(out, PATH_MAX, "/.vol/%d/%llu", n->dev, n->ino);
  }
  if (!name) return 0;
  return strlcat(out, "/", PATH_MAX) >= PATH_MAX || strlcat(out, name, PATH_MAX) >= PATH_MAX ? ENAMETOOLONG : 0;
}
static int path_to(struct folders *f, struct node *n, const char *name, char *out) { return path_up(f, n, name, out, 0); }

// --- one question ---

struct job {
  struct folders *f;
  struct ask ask;
  struct iovec in[PAGES + 16], out[PAGES + 16];
  int n_in, n_out, i_in, i_out;
  size_t left_in, room;
  uint32_t said; // how much of the answer is written
  char text[2 * PATH_MAX + 65536 + 64], names[MOST];
  struct ring *ring;
  uint16_t head;
  struct file *used[2];
  struct handle *held[2];
  int folders[2], n_folders;
};

// Takes the next `n` bytes of the question, or tells that there aren't as many.
static bool take(struct job *j, void *to, size_t n) {
  if (n > j->left_in) return false;
  j->left_in -= n;
  while (n) {
    struct iovec *v = &j->in[j->i_in];
    size_t k = v->iov_len < n ? v->iov_len : n;
    memcpy(to, v->iov_base, k);
    to = (char *)to + k;
    n -= k;
    v->iov_base = (char *)v->iov_base + k;
    if (!(v->iov_len -= k)) j->i_in++;
  }
  return true;
}
static bool give(struct job *j, const void *from, size_t n) {
  if (n > j->room) return false;
  j->room -= n;
  j->said += n;
  while (n) {
    struct iovec *v = &j->out[j->i_out];
    size_t k = v->iov_len < n ? v->iov_len : n;
    memcpy(v->iov_base, from, k);
    from = (const char *)from + k;
    n -= k;
    v->iov_base = (char *)v->iov_base + k;
    if (!(v->iov_len -= k)) j->i_out++;
  }
  return true;
}
// Takes one text, up to its end.
static char *take_text(struct job *j, char *to, size_t most) {
  size_t n = 0;
  for (; n < most && take(j, to + n, 1); n++) if (!to[n]) return to;
  return NULL;
}
// A name of something in a folder, and never a way to somewhere else.
static char *take_name(struct job *j, char *to) {
  char *s = take_text(j, to, PATH_MAX);
  return s && *s && !strchr(s, '/') && strcmp(s, ".") && strcmp(s, "..") ? s : NULL;
}

// Linux has other numbers for most errors.
static int linux_error(int e) {
  static const uint8_t other[] = {[EDEADLK] = 35, [EAGAIN] = 11, [ENOTSUP] = 95, [EOPNOTSUPP] = 95, [ELOOP] = 40, [ENAMETOOLONG] = 36, [ENOTEMPTY] = 39, [EDQUOT] = 122,
    [ESTALE] = 116, [ENOLCK] = 37, [ENOSYS] = 38, [EOVERFLOW] = 75, [EILSEQ] = 84, [ENOATTR] = 61, [ETIMEDOUT] = 110, [ECANCELED] = 125, [EPROTO] = 71, [EADDRINUSE] = 17};
  if (e < (int)sizeof other && other[e]) return other[e];
  return e > 0 && e <= ERANGE && e != EDEADLK ? e : EIO;
}

static struct attr attr_of(struct job *j, const struct stat *s) {
  // Files on different disks may have the same number.
  uint64_t ino = s->st_ino ^ (uint64_t)(uint32_t)(s->st_dev ^ j->f->main_dev) << 40;
  return (struct attr){.ino = ino, .size = (uint64_t)s->st_size, .blocks = (uint64_t)s->st_blocks,
    .atime = (uint64_t)s->st_atimespec.tv_sec, .mtime = (uint64_t)s->st_mtimespec.tv_sec, .ctime = (uint64_t)s->st_ctimespec.tv_sec,
    .atimensec = (uint32_t)s->st_atimespec.tv_nsec, .mtimensec = (uint32_t)s->st_mtimespec.tv_nsec, .ctimensec = (uint32_t)s->st_ctimespec.tv_nsec,
    // Everything belongs to whoever asks. `mac.c` says why.
    .mode = s->st_mode, .nlink = s->st_nlink, .uid = j->ask.uid, .gid = j->ask.gid, .blksize = (uint32_t)s->st_blksize};
}

// The folder `n`, open, or nothing. Only on the disk with the user's own folder, since others couldn't be ejected then. The caller has the lock.
static struct handle *handle(struct job *j, struct node *n) {
  struct folders *f = j->f;
  struct handle *best = &f->handles[0];
  if (n->dev != f->main_dev || n->name || ++n->uses < 3) return NULL;
  for (struct handle *h = f->handles; h < f->handles + HANDLES; h++) {
    if (h->node == n->id) { best = h; goto have; }
    if (!h->users && (best->users || h->last < best->last)) best = h;
  }
  if (best->users) return NULL;
  if (best->node) close(best->fd);
  best->node = 0;
  char path[64];
  snprintf(path, sizeof path, "/.vol/%d/%llu", n->dev, n->ino);
  if ((best->fd = open(path, O_RDONLY | O_DIRECTORY | O_CLOEXEC)) < 0) return NULL;
  best->node = n->id;
have:
  best->last = ++f->times;
  best->users++;
  j->held[j->held[0] != NULL] = best;
  return best;
}

// Where a node is, or `name` in it, or an error. Nobody gets at anything in the hidden folder.
static int where(struct job *j, uint64_t id, const char *name, char *text, struct spot *out) {
  struct folders *f = j->f;
  if (id == ROOT) return EACCES;
  os_unfair_lock_lock(&f->lock);
  struct node *n = by_id(f, id);
  struct handle *h = NULL;
  int e = !n ? ESTALE : n->ino == f->hidden_ino && n->dev == f->hidden_dev ? EACCES : 0;
  bool by_path = n && n->name && name;
  if (!e && name && (h = handle(j, n))) *out = (struct spot){h->fd, name};
  else if (!e) { e = path_to(f, n, by_path ? NULL : name, text); *out = (struct spot){AT_FDCWD, text}; }
  os_unfair_lock_unlock(&f->lock);
  if (e || !by_path) return e;
  // Someone could put a link in the place of a folder on the way.
  int fd = open(text, O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC);
  if (fd < 0) return errno == ENOENT ? ESTALE : errno;
  *out = (struct spot){fd, name};
  j->folders[j->n_folders++] = fd;
  return 0;
}
static int stat_at(struct spot at, struct stat *s) { return fstatat(at.in, at.path, s, AT_SYMLINK_NOFOLLOW_ANY); }
// Whether this is the hidden folder, which can't be renamed or deleted either.
static bool is_hidden(struct job *j, struct spot at) {
  struct stat s;
  return !stat_at(at, &s) && s.st_ino == j->f->hidden_ino && s.st_dev == j->f->hidden_dev;
}

// Linux has just done something with this file.
static void own(struct job *j, const struct stat *s) {
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct node *n = f->by_ino[place(s->st_dev, s->st_ino)];
  while (n && (n->ino != s->st_ino || n->dev != s->st_dev)) n = n->next_by_ino;
  if (n) n->mine = s->st_ctimespec;
  os_unfair_lock_unlock(&f->lock);
}

// Tells Linux of the file `s` with this `name` in the folder `parent`.
static int enter(struct job *j, const struct stat *s, uint64_t parent, const char *name, struct spot at, struct entry *out) {
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct node *n = meet(f, s->st_dev, s->st_ino);
  if (n && parent != ROOT && !by_number(f, s->st_dev, at) && (n->parent != parent || !n->name || strcmp(n->name, name))) {
    free(n->name);
    n->name = strdup(name);
    n->parent = parent;
  }
  bool is_folder = S_ISDIR(s->st_mode);
  if (n) *out = (struct entry){.node = n->id, .name_valid = is_folder ? 0 : VALID, .name_nsec = is_folder ? FOLDER_VALID : 0, .attr_valid = VALID, .attr = attr_of(j, s)};
  os_unfair_lock_unlock(&f->lock);
  return n ? 0 : ENOMEM;
}

static void let_go(struct file *x) {
  close(x->fd);
  pthread_mutex_destroy(&x->lock);
  free(x->names);
  free(x);
}
// An open file, or nothing. It stays until this question is answered, even if Linux closes it in the meantime.
static struct file *file(struct job *j, uint64_t id) {
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct file *x = f->files[id % BUCKETS];
  while (x && x->id != id) x = x->next;
  if (x) { x->users++; j->used[j->used[0] != NULL] = x; }
  os_unfair_lock_unlock(&f->lock);
  return x;
}
static void put_back(struct job *j) {
  for (int i = 0; i < 2; i++) {
    struct file *x = j->used[i];
    if (!x) continue;
    os_unfair_lock_lock(&j->f->lock);
    bool last = !--x->users && x->closed;
    os_unfair_lock_unlock(&j->f->lock);
    if (last) let_go(x);
    j->used[i] = NULL;
  }
  os_unfair_lock_lock(&j->f->lock);
  for (int i = 0; i < 2; i++) if (j->held[i]) { j->held[i]->users--; j->held[i] = NULL; }
  os_unfair_lock_unlock(&j->f->lock);
  while (j->n_folders) close(j->folders[--j->n_folders]);
}
// Remembers an open file. Whether Linux may keep what it has of it: only when it's exactly as it was then.
static int keep(struct job *j, uint64_t id, int fd, const struct stat *s, bool is_new, struct opened *out) {
  struct folders *f = j->f;
  struct file *x = calloc(1, sizeof *x);
  if (!x) { close(fd); return ENOMEM; }
  x->fd = fd;
  x->plain = is_new;
  pthread_mutex_init(&x->lock, NULL);
  os_unfair_lock_lock(&f->lock);
  struct node *n = by_id(f, id);
  if (n) {
    x->id = ++f->last_id;
    x->node = n;
    x->next_of_node = n->files;
    n->files = x;
    x->next = f->files[x->id % BUCKETS];
    f->files[x->id % BUCKETS] = x;
    bool same = n->size == s->st_size && n->changed.tv_sec == s->st_ctimespec.tv_sec && n->changed.tv_nsec == s->st_ctimespec.tv_nsec;
    n->size = s->st_size;
    n->changed = s->st_ctimespec;
    // For a folder that's only its names. When Linux reads them from here again, it hears about the files as well, so that's better unless it has just been.
    if (S_ISDIR(s->st_mode)) {
      uint64_t now = now_ns();
      same = same && now - n->read < VALID * 800000000ull;
      if (!same) n->read = now;
    }
    *out = (struct opened){.file = x->id, .flags = (same ? 2 /* FOPEN_KEEP_CACHE */ : 0) | (S_ISDIR(s->st_mode) ? 8 /* FOPEN_CACHE_DIR */ : 0)};
  }
  os_unfair_lock_unlock(&f->lock);
  if (n) return 0;
  close(fd);
  free(x);
  return ESTALE;
}
static int release(struct job *j, uint64_t id) {
  struct file *w = file(j, id);
  struct stat s;
  if (w && w->wrote && !fstat(w->fd, &s)) own(j, &s);
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct file **at = &f->files[id % BUCKETS], *x;
  while (*at && (*at)->id != id) at = &(*at)->next;
  if ((x = *at)) {
    *at = x->next;
    struct file **of = &x->node->files;
    while (*of != x) of = &(*of)->next_of_node;
    *of = x->next_of_node;
    drop(f, x->node);
    x->closed = true;
  }
  bool last = x && !x->users;
  os_unfair_lock_unlock(&f->lock);
  if (last) let_go(x);
  return x ? 0 : EBADF;
}
// Somewhere it's open for this (or for anything, with -1), for what has no name any more, or -1. Whoever gets it has to close it.
static int still_open(struct job *j, uint64_t id, int how) {
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct node *n = by_id(f, id);
  struct file *x = n ? n->files : NULL;
  for (int is; x && how >= 0 && (is = fcntl(x->fd, F_GETFL) & O_ACCMODE) != how && is != O_RDWR; ) x = x->next_of_node;
  int fd = x ? fcntl(x->fd, F_DUPFD_CLOEXEC, 0) : -1;
  os_unfair_lock_unlock(&f->lock);
  return fd;
}

static int mac_flags(uint32_t l) {
  return (int)(l & 3) | (l & 01000 ? O_TRUNC : 0) | O_NOFOLLOW_ANY | O_NONBLOCK | O_CLOEXEC;
}

static int look(struct job *j, uint64_t id, struct stat *s) {
  char *path = j->text;
  if (id == ROOT) { *s = (struct stat){.st_ino = 1, .st_mode = S_IFDIR | 0755, .st_nlink = 2, .st_blksize = 4096}; return 0; }
  struct folders *f = j->f;
  os_unfair_lock_lock(&f->lock);
  struct node *n = by_id(f, id);
  dev_t dev = n ? n->dev : 0;
  uint64_t ino = n ? n->ino : 0;
  int e = n ? path_to(f, n, NULL, path) : ESTALE;
  os_unfair_lock_unlock(&f->lock);
  if (e) return e;
  if (!stat_at((struct spot){AT_FDCWD, path}, s) && s->st_ino == ino && s->st_dev == dev) return 0;
  int fd = still_open(j, id, -1);
  if (fd < 0) return ESTALE;
  e = fstat(fd, s) ? errno : 0;
  close(fd);
  return e;
}
static int say_about(struct job *j, const struct stat *s) {
  struct about a = {.valid = VALID, .attr = attr_of(j, s)};
  return give(j, &a, sizeof a) ? 0 : EINVAL;
}
static int say_entry(struct job *j, uint64_t parent, const char *name, struct spot at) {
  struct stat s;
  struct entry x;
  if (stat_at(at, &s)) return errno;
  int e = enter(j, &s, parent, name, at, &x);
  return e ? e : give(j, &x, sizeof x) ? 0 : EINVAL;
}

static int lookup(struct job *j) {
  char name[PATH_MAX];
  struct spot at;
  if (!take_name(j, name)) return EINVAL;
  if (j->ask.node == ROOT) {
    for (int i = 0; i < 4; i++) if (!strcmp(name, strrchr(TOP[i], '/') + 1)) return say_entry(j, ROOT, name, (struct spot){AT_FDCWD, TOP[i]});
    return ENOENT;
  }
  int e = where(j, j->ask.node, name, j->text, &at);
  return e ? e : say_entry(j, j->ask.node, name, at);
}

static int set_attributes(struct job *j) {
  enum { MODE = 1, SIZE = 8, ATIME = 16, MTIME = 32, FILE_ = 64, ATIME_NOW = 128, MTIME_NOW = 256 };
  struct set a;
  char *path = j->text;
  struct stat s;
  struct spot at;
  if (!take(j, &a, sizeof a)) return EINVAL;
  int e = where(j, j->ask.node, NULL, path, &at);
  if (e) return e;
  struct file *x = a.valid & FILE_ ? file(j, a.file) : NULL;
  int fd = x ? x->fd : -1;
  // As macOS would have it, but never through a link.
  if (a.valid & SIZE && fd < 0 && (fd = open(path, O_WRONLY | O_NOFOLLOW_ANY | O_NONBLOCK | O_CLOEXEC)) < 0 && errno != ENOENT) return errno;
  // Nothing that a container makes runs on the Mac with other rights than its caller's.
  mode_t mode = a.mode & 01777;
  struct timespec t[2] = {{(time_t)a.atime, a.atimensec}, {(time_t)a.mtime, a.mtimensec}};
  if (a.valid & ATIME_NOW) t[0].tv_nsec = UTIME_NOW;
  if (a.valid & MTIME_NOW) t[1].tv_nsec = UTIME_NOW;
  if (!(a.valid & ATIME)) t[0].tv_nsec = UTIME_OMIT;
  if (!(a.valid & MTIME)) t[1].tv_nsec = UTIME_OMIT;
again:
  if (a.valid & SIZE && (fd < 0 || ftruncate(fd, (off_t)a.size))) e = fd < 0 ? ENOENT : errno;
  if (!e && a.valid & MODE && (fd >= 0 ? fchmod(fd, mode) : fchmodat(AT_FDCWD, path, mode, AT_SYMLINK_NOFOLLOW_ANY))) e = errno;
  if (!e && a.valid & (ATIME | MTIME) && (fd >= 0 ? futimens(fd, t) : utimensat(AT_FDCWD, path, t, AT_SYMLINK_NOFOLLOW_ANY))) e = errno;
  if (e == ENOENT && fd < 0) {
    if ((fd = still_open(j, j->ask.node, a.valid & SIZE ? O_WRONLY : -1)) < 0) return ESTALE;
    e = 0;
    goto again;
  }
  // Whose it is can't be changed, but nobody has to know.
  if (!e) e = fd >= 0 ? (fstat(fd, &s) ? errno : 0) : look(j, j->ask.node, &s);
  if (fd >= 0 && !x) close(fd);
  if (!e) own(j, &s);
  return e ? e : say_about(j, &s);
}

static int make(struct job *j) {
  struct { uint32_t mode, dev, umask, _; } how = {0};
  char name[PATH_MAX], *target = j->text + PATH_MAX;
  struct spot at, from;
  uint32_t what = j->ask.what;
  uint64_t old = 0;
  if (what == LINK && !take(j, &old, 8)) return EINVAL;
  if (what == MKNOD && !take(j, &how, 16)) return EINVAL;
  if (what == MKDIR && !take(j, &how, 8)) return EINVAL;
  if (!take_name(j, name) || (what == SYMLINK && !take_text(j, target, PATH_MAX))) return EINVAL;
  int e = where(j, j->ask.node, name, j->text, &at), bad = 0;
  if (e || (what == LINK && (e = where(j, old, NULL, target, &from)))) return e;
  mode_t mode = how.mode & 01777;
  if (what == LINK) bad = linkat(from.in, from.path, at.in, at.path, 0);
  else if (what == SYMLINK) bad = symlinkat(target, at.in, at.path);
  else if (what == MKDIR) bad = mkdirat(at.in, at.path, mode);
  else if (S_ISFIFO(how.mode)) bad = mkfifoat(at.in, at.path, mode);
  else if (S_ISREG(how.mode)) { int fd = openat(at.in, at.path, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, mode); bad = fd < 0 ? -1 : close(fd); }
  else if (S_ISSOCK(how.mode)) {
    // This needs a whole path, and a short one.
    struct sockaddr_un un = {.sun_family = AF_UNIX};
    os_unfair_lock_lock(&j->f->lock);
    struct node *n = by_id(j->f, j->ask.node);
    // And that would go through links, where files aren't found by number.
    e = !n ? ESTALE : n->name ? EPERM : path_to(j->f, n, name, j->text);
    os_unfair_lock_unlock(&j->f->lock);
    if (e || strlcpy(un.sun_path, j->text, sizeof un.sun_path) >= sizeof un.sun_path) return e ? e : ENAMETOOLONG;
    int s = socket(AF_UNIX, SOCK_STREAM, 0);
    bad = s < 0 ? -1 : bind(s, (struct sockaddr *)&un, sizeof un);
    e = errno;
    if (s >= 0) close(s);
    errno = e;
  } else return EPERM;
  if (bad) return errno;
  struct stat s;
  // What the Mac's own user leaves out by default was wanted here.
  if (what != LINK && what != SYMLINK && !stat_at(at, &s) && (s.st_mode & 07777) != mode) fchmodat(at.in, at.path, mode, AT_SYMLINK_NOFOLLOW);
  e = say_entry(j, j->ask.node, name, at);
  if (!e && !stat_at(at, &s)) own(j, &s);
  return e;
}

static int delete(struct job *j) {
  char name[PATH_MAX];
  struct spot at;
  if (!take_name(j, name)) return EINVAL;
  int e = where(j, j->ask.node, name, j->text, &at);
  if (e) return e;
  if (j->ask.what == RMDIR && is_hidden(j, at)) return EACCES;
  return unlinkat(at.in, at.path, j->ask.what == RMDIR ? AT_REMOVEDIR : 0) ? errno : 0;
}

static int move(struct job *j) {
  struct { uint64_t to; uint32_t flags, _; } how = {0};
  char a[PATH_MAX], b[PATH_MAX];
  struct spot from, to;
  if (!take(j, &how, j->ask.what == RENAME2 ? 16 : 8) || !take_name(j, a) || !take_name(j, b) || how.flags & ~3u || how.flags == 3) return EINVAL;
  int e = where(j, j->ask.node, a, j->text, &from);
  if (e || (e = where(j, how.to, b, j->text + PATH_MAX, &to))) return e;
  if (is_hidden(j, from) || is_hidden(j, to)) return EACCES;
  if (renameatx_np(from.in, from.path, to.in, to.path, how.flags == 1 ? RENAME_EXCL : how.flags ? RENAME_SWAP : 0)) return errno == ENOTSUP ? EINVAL : errno;
  // Where things are found by path, they have to be entered again.
  struct stat s;
  struct entry x;
  if (!stat_at(to, &s) && !enter(j, &s, how.to, b, to, &x)) { own(j, &s); forget(j->f, x.node, 1); }
  if (how.flags == 2 && !stat_at(from, &s) && !enter(j, &s, j->ask.node, a, from, &x)) forget(j->f, x.node, 1);
  return 0;
}

static int open_file(struct job *j) {
  uint32_t how[2];
  struct stat s;
  struct opened o;
  struct spot at;
  if (!take(j, how, 8)) return EINVAL;
  int e = where(j, j->ask.node, NULL, j->text, &at);
  if (e) return e;
  int fd = open(at.path, j->ask.what == OPENDIR ? O_RDONLY | O_DIRECTORY | O_NOFOLLOW_ANY | O_CLOEXEC : mac_flags(how[0]));
  if (fd < 0 && errno == ENOENT) {
    // It has no name any more, but /proc leads to what a program still has open.
    fd = still_open(j, j->ask.node, how[0] & 3);
    if (fd < 0) return ESTALE;
    if (how[0] & 01000) ftruncate(fd, 0);
  }
  if (fd < 0) return errno;
  if (fstat(fd, &s)) { e = errno; close(fd); return e; }
  if ((e = keep(j, j->ask.node, fd, &s, false, &o))) return e;
  return give(j, &o, sizeof o) ? 0 : EINVAL;
}

static int create(struct job *j) {
  struct { uint32_t flags, mode, umask, _; } how;
  char name[PATH_MAX];
  struct stat s;
  struct entry x;
  struct opened o;
  struct spot at;
  if (!take(j, &how, 16) || !take_name(j, name)) return EINVAL;
  int e = where(j, j->ask.node, name, j->text, &at);
  if (e) return e;
  mode_t mode = how.mode & 01777;
  int fd = openat(at.in, at.path, mac_flags(how.flags) | O_CREAT | O_EXCL, mode);
  bool is_new = fd >= 0;
  if (!is_new && errno == EEXIST && !(how.flags & 0200)) fd = openat(at.in, at.path, mac_flags(how.flags));
  if (fd < 0) return errno;
  if (!fstat(fd, &s) && is_new && (s.st_mode & 07777) != mode) { fchmod(fd, mode); fstat(fd, &s); }
  if ((e = enter(j, &s, j->ask.node, name, at, &x))) { close(fd); return e; }
  if (is_new) own(j, &s);
  if ((e = keep(j, x.node, fd, &s, is_new, &o))) { forget(j->f, x.node, 1); return e; }
  return give(j, &x, sizeof x) && give(j, &o, sizeof o) ? 0 : EINVAL;
}

// Straight between the disk and Linux's memory.
static int transfer(struct job *j) {
  struct io a;
  if (!take(j, &a, sizeof a)) return EINVAL;
  struct file *x = file(j, a.file);
  bool in = j->ask.what == WRITE;
  if (!x) return EBADF;
  if (a.size > MOST || a.size > (in ? j->left_in : j->room)) return EINVAL;
  if (in) x->wrote = true;
  if (in && !x->plain) {
    // As Linux does it: whoever changes a program takes its special rights away.
    x->plain = true;
    fremovexattr(x->fd, "security.capability", 0);
  }
  struct iovec *v = in ? &j->in[j->i_in] : &j->out[j->i_out];
  int n = 0;
  for (size_t left = a.size; left; n++) { if (v[n].iov_len > left) v[n].iov_len = left; left -= v[n].iov_len; }
  size_t done = 0;
  while (done < a.size) {
    ssize_t k = in ? pwritev(x->fd, v, n, (off_t)(a.at + done)) : preadv(x->fd, v, n, (off_t)(a.at + done));
    if (k < 0 && errno == EINTR) continue;
    if (k < 0 && !done) return errno;
    if (k <= 0) break;
    done += (size_t)k;
    for (; k; ) {
      size_t m = v->iov_len < (size_t)k ? v->iov_len : (size_t)k;
      v->iov_base = (char *)v->iov_base + m;
      k -= m;
      if (!(v->iov_len -= m)) { v++; n--; }
    }
  }
  if (!in) { j->said += done; return 0; }
  uint32_t wrote[2] = {(uint32_t)done};
  return give(j, wrote, 8) ? 0 : EINVAL;
}

// What macOS tells about each thing in a folder at once, in this order.
struct bulk { uint32_t length; attribute_set_t has; };
#define COMMON (ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_ERROR | ATTR_CMN_NAME | ATTR_CMN_DEVID | ATTR_CMN_OBJTYPE | ATTR_CMN_MODTIME | ATTR_CMN_CHGTIME | ATTR_CMN_ACCTIME | ATTR_CMN_ACCESSMASK | ATTR_CMN_FILEID)

// Reads the next one. Returns whether everything about it is in `s`, and not only its name, number and kind.
static bool read_bulk(const char *at, const char **name, struct stat *s) {
  const struct bulk *b = (const void *)at;
  const char *p = at + 4 + sizeof b->has;
  uint32_t common = b->has.commonattr, kind = VNON;
  *s = (struct stat){0};
#define NEXT(to) (memcpy(&(to), p, sizeof(to)), p += (sizeof(to) + 3) & ~3ul)
  if (common & ATTR_CMN_ERROR) { uint32_t e; NEXT(e); }
  if (common & ATTR_CMN_NAME) { attrreference_t r; const char *here = p; NEXT(r); *name = here + r.attr_dataoffset; }
  if (common & ATTR_CMN_DEVID) NEXT(s->st_dev);
  if (common & ATTR_CMN_OBJTYPE) NEXT(kind);
  if (common & ATTR_CMN_MODTIME) NEXT(s->st_mtimespec);
  if (common & ATTR_CMN_CHGTIME) NEXT(s->st_ctimespec);
  if (common & ATTR_CMN_ACCTIME) NEXT(s->st_atimespec);
  if (common & ATTR_CMN_ACCESSMASK) { uint32_t m; NEXT(m); s->st_mode = (mode_t)m & 07777; }
  if (common & ATTR_CMN_FILEID) NEXT(s->st_ino);
  s->st_mode |= kind == VREG ? S_IFREG : kind == VDIR ? S_IFDIR : kind == VLNK ? S_IFLNK : kind == VFIFO ? S_IFIFO : kind == VSOCK ? S_IFSOCK : 0;
  s->st_blksize = 4096;
  // Only plain files are told of completely. Others are few, and a folder can have another disk on it.
  uint32_t links;
  uint64_t size, on_disk;
  if (kind != VREG || (b->has.fileattr & (ATTR_FILE_LINKCOUNT | ATTR_FILE_ALLOCSIZE | ATTR_FILE_DATALENGTH)) != (ATTR_FILE_LINKCOUNT | ATTR_FILE_ALLOCSIZE | ATTR_FILE_DATALENGTH) || COMMON & ~common & ~(ATTR_CMN_ERROR | ATTR_CMN_RETURNED_ATTRS)) return false;
  NEXT(links);
  NEXT(on_disk);
  NEXT(size);
  s->st_nlink = (nlink_t)links;
  s->st_blocks = (blkcnt_t)(on_disk / 512);
  s->st_size = (off_t)size;
  return true;
}

// Reads some more of a folder.
static int read_on(struct file *x, size_t want) {
  struct attrlist l = {.bitmapcount = ATTR_BIT_MAP_COUNT, .commonattr = COMMON, .fileattr = ATTR_FILE_LINKCOUNT | ATTR_FILE_ALLOCSIZE | ATTR_FILE_DATALENGTH};
  if (want < 4096) want = 4096;
  if (x->room < x->size + want) {
    char *more = realloc(x->names, x->size + want);
    if (!more) return ENOMEM;
    x->names = more;
    x->room = x->size + want;
  }
  int n = getattrlistbulk(x->fd, &l, x->names + x->size, x->room - x->size, 0);
  if (n < 0) return errno;
  x->end = !n;
  while (n--) x->size += *(const uint32_t *)(x->names + x->size);
  return 0;
}

static int read_folder(struct job *j) {
  struct io a;
  if (!take(j, &a, sizeof a)) return EINVAL;
  struct file *x = file(j, a.file);
  if (!x) return EBADF;
  bool plus = j->ask.what == READDIRPLUS;
  if (a.size < j->room) j->room = a.size;
  struct spot dir;
  int e = where(j, j->ask.node, NULL, j->text, &dir);
  if (e) return e;
  uint64_t at = a.at;
  for (; at < 2; at++) {
    struct entry none = {0};
    struct found z = {.ino = 1, .next = at + 1, .length = (uint32_t)at + 1, .type = DT_DIR};
    if (j->room < sizeof none + sizeof z + 8) return 0;
    if (plus) give(j, &none, sizeof none);
    give(j, &z, sizeof z);
    give(j, at ? "..\0\0\0\0\0" : ".\0\0\0\0\0\0", 8);
  }
  pthread_mutex_lock(&x->lock);
  if (at < x->first || x->first < 2) {
    if (lseek(x->fd, 0, SEEK_SET) < 0) e = errno;
    x->size = 0;
    x->first = 2;
    x->end = false;
  }
  // What was read before may have changed since, so only the names of that are used.
  size_t from = 0, fresh = x->size;
  uint64_t next = at;
  bool full = false;
  while (!e && !full) {
    if (from == x->size) {
      if (x->end) break;
      // About as much as fits into the answer.
      if ((e = read_on(x, j->room))) break;
      continue;
    }
    const char *one = x->names + from, *name;
    struct stat s;
    bool whole = read_bulk(one, &name, &s) && from >= fresh;
    size_t length = *(const uint32_t *)one, n = strlen(name), size = ((plus ? sizeof(struct entry) : 0) + sizeof(struct found) + n + 7) & ~7ul;
    if (x->first < at) {
      // Linux has this already, and won't come back to it.
      x->size -= length;
      memmove(x->names, x->names + length, x->size);
      if (fresh) fresh -= length;
      x->first++;
      continue;
    }
    if ((full = size > j->room)) break;
    if (plus) {
      struct entry y = {0};
      if (whole || !stat_at((struct spot){x->fd, name}, &s)) enter(j, &s, j->ask.node, name, (struct spot){x->fd, name}, &y);
      give(j, &y, sizeof y);
    }
    struct found z = {.ino = attr_of(j, &s).ino, .next = ++next, .length = (uint32_t)n, .type = s.st_mode >> 12};
    give(j, &z, sizeof z);
    give(j, name, n);
    give(j, "\0\0\0\0\0\0\0", -n & 7);
    from += length;
  }
  pthread_mutex_unlock(&x->lock);
  return j->said ? 0 : e;
}

// Fills a part of a file with zeros, as far as the file goes.
static int zero(int fd, off_t at, off_t end) {
  static const char zeros[65536];
  struct stat s;
  if (fstat(fd, &s)) return errno;
  if (end > s.st_size) end = s.st_size;
  off_t a = (at + s.st_blksize - 1) / s.st_blksize * s.st_blksize, b = end / s.st_blksize * s.st_blksize;
  if (end == s.st_size && end > a) b = (end + s.st_blksize - 1) / s.st_blksize * s.st_blksize;
  if (b > a && !fcntl(fd, F_PUNCHHOLE, &(fpunchhole_t){.fp_offset = a, .fp_length = b - a})) {
    int e = at < a ? zero(fd, at, a < end ? a : end) : 0;
    return e || b >= end ? e : zero(fd, b, end);
  }
  while (at < end) {
    ssize_t n = pwrite(fd, zeros, (size_t)(end - at < (off_t)sizeof zeros ? end - at : (off_t)sizeof zeros), at);
    if (n < 0) return errno;
    at += n;
  }
  return 0;
}
static int allocate(struct job *j) {
  enum { KEEP = 1, PUNCH = 2, ZERO = 16 };
  struct { uint64_t file; int64_t at, length; uint32_t mode, _; } a;
  struct stat s;
  if (!take(j, &a, sizeof a) || a.at < 0 || a.length <= 0 || a.at > INT64_MAX - a.length) return EINVAL;
  struct file *x = file(j, a.file);
  if (!x) return EBADF;
  if (a.mode & ~(uint32_t)(KEEP | PUNCH | ZERO)) return ENOTSUP;
  off_t end = a.at + a.length;
  int e = a.mode & (PUNCH | ZERO) ? zero(x->fd, a.at, end) : 0;
  if (e || a.mode & PUNCH) return e;
  if (fstat(x->fd, &s)) return errno;
  fstore_t more = {.fst_flags = F_ALLOCATEALL, .fst_posmode = F_PEOFPOSMODE, .fst_length = end - s.st_size};
  if (end > s.st_size && fcntl(x->fd, F_PREALLOCATE, &more) && errno == ENOSPC) return errno;
  return end > s.st_size && !(a.mode & KEEP) && ftruncate(x->fd, end) ? errno : 0;
}

static int copy(struct job *j) {
  struct { uint64_t from, from_at, to_node, to, to_at, length, flags; } a;
  if (!take(j, &a, sizeof a)) return EINVAL;
  struct file *x = file(j, a.from), *y = file(j, a.to);
  if (!x || !y) return EBADF;
  y->wrote = true;
  uint32_t done[2] = {0};
  if (a.length > 1 << 30) a.length = 1 << 30;
  while (done[0] < a.length) {
    size_t want = a.length - done[0] < sizeof j->names ? a.length - done[0] : sizeof j->names;
    ssize_t n = pread(x->fd, j->names, want, (off_t)(a.from_at + done[0])), k = 0;
    if (n > 0) k = pwrite(y->fd, j->names, (size_t)n, (off_t)(a.to_at + done[0]));
    if ((n < 0 || k < 0) && !done[0]) return errno;
    if (n <= 0 || k <= 0) break;
    done[0] += k;
  }
  return give(j, done, 8) ? 0 : EINVAL;
}

// Linux only knows these kinds of names, and programs that copy all of them would fail at others.
static bool is_linux(const char *name) {
  return !strncmp(name, "user.", 5) || !strncmp(name, "trusted.", 8) || !strncmp(name, "security.", 9);
}
static int extra(struct job *j) {
  uint32_t how[2] = {0};
  char name[PATH_MAX] = "", *path = j->text, *value = j->text + PATH_MAX;
  uint32_t what = j->ask.what;
  if ((what != REMOVEXATTR && !take(j, how, 8)) || (what != LISTXATTR && !take_text(j, name, sizeof name))) return EINVAL;
  if (what != LISTXATTR && !is_linux(name)) return ENOTSUP;
  struct spot at;
  int e = where(j, j->ask.node, NULL, path, &at);
  if (e) return e;
  if (how[0] > 65536) return E2BIG;
  if (what == REMOVEXATTR) return removexattr(path, name, XATTR_NOFOLLOW | XATTR_NOFOLLOW_ANY) ? errno : 0;
  if (what == SETXATTR) {
    if (!take(j, value, how[0])) return EINVAL;
    return setxattr(path, name, value, how[0], 0, XATTR_NOFOLLOW | XATTR_NOFOLLOW_ANY | (how[1] & 1 ? XATTR_CREATE : 0) | (how[1] & 2 ? XATTR_REPLACE : 0)) ? errno : 0;
  }
  ssize_t n = what == GETXATTR ? getxattr(path, name, value, 65536, 0, XATTR_NOFOLLOW | XATTR_NOFOLLOW_ANY) : listxattr(path, value, 65536, XATTR_NOFOLLOW | XATTR_NOFOLLOW_ANY);
  if (n < 0) return errno;
  if (what == LISTXATTR) {
    char *to = value;
    for (char *s = value, *end = value + n; s < end; ) { size_t k = strlen(s) + 1; if (is_linux(s)) { memmove(to, s, k); to += k; } s += k; }
    n = to - value;
  }
  if (!how[0]) { uint32_t size[2] = {(uint32_t)n}; return give(j, size, 8) ? 0 : EINVAL; }
  return (uint32_t)n > how[0] || !give(j, value, (size_t)n) ? ERANGE : 0;
}

static int work(struct job *j) {
  char *path = j->text;
  struct stat s;
  struct statfs m;
  struct file *x;
  struct io a = {0};
  uint64_t one[2];
  struct spot at;
  int e;
  switch (j->ask.what) {
    case INIT: {
      uint32_t in[4];
      if (!take(j, in, 16)) return EINVAL;
      // Reads ahead, O_TRUNC comes with the opening, big writes, what's kept is thrown away when a file has changed, folders are told of
      // completely, several at a time in a folder, whoever writes takes special rights away, 1 MB at a time, and links are kept.
      struct init i = {.major = 7, .minor = in[1] < 46 ? in[1] : 46, .ahead = in[2], .flags = in[3] & (1 << 0 | 1 << 3 | 1 << 5 | 1 << 12 | 1 << 13 | 1 << 14 | 1 << 15 | 1 << 18 | 1 << 22 | 1 << 23 | 1 << 28),
        .background = 64, .congested = 48, .max_write = MOST, .grain = 1, .max_pages = PAGES};
      return give(j, &i, sizeof i) ? 0 : EINVAL;
    }
    case LOOKUP: return lookup(j);
    case FORGET: if (take(j, one, 8)) forget(j->f, j->ask.node, one[0]); return 0;
    case FORGET_MANY: {
      uint32_t n[2];
      if (take(j, n, 8)) while (n[0]-- && take(j, one, 16)) forget(j->f, one[0], one[1]);
      return 0;
    }
    case GETATTR:
      if (!take(j, &a, 16)) return EINVAL;
      x = a.file & 1 ? file(j, a.at) : NULL; // here the first half of `file` has the flags
      e = x ? (fstat(x->fd, &s) ? errno : 0) : look(j, j->ask.node, &s);
      return e ? e : say_about(j, &s);
    case SETATTR: return set_attributes(j);
    case READLINK: {
      if ((e = where(j, j->ask.node, NULL, path, &at))) return e;
      ssize_t n = readlink(path, j->names, PATH_MAX);
      return n < 0 ? errno : give(j, j->names, (size_t)n) ? 0 : EINVAL;
    }
    case SYMLINK: case MKNOD: case MKDIR: case LINK: return make(j);
    case UNLINK: case RMDIR: return delete(j);
    case RENAME: case RENAME2: return move(j);
    case OPEN: case OPENDIR: return open_file(j);
    case CREATE: return create(j);
    case READ: case WRITE: return transfer(j);
    case READDIR: case READDIRPLUS: return read_folder(j);
    case RELEASE: case RELEASEDIR: return take(j, one, 8) ? release(j, one[0]) : EINVAL;
    case FSYNC: case FSYNCDIR:
      if (!take(j, one, 8)) return EINVAL;
      return !(x = file(j, one[0])) ? EBADF : fsync(x->fd) ? errno : 0;
    case STATFS: {
      if (j->ask.node != ROOT && (e = where(j, j->ask.node, NULL, path, &at))) return e;
      if (statfs(j->ask.node == ROOT ? TOP[0] : path, &m)) return errno;
      struct { uint64_t blocks, free, available, files, free_files; uint32_t size, name, piece, _[7]; } o = {m.f_blocks, m.f_bfree, m.f_bavail, m.f_files, m.f_ffree, (uint32_t)m.f_iosize, 255, m.f_bsize, {0}};
      return give(j, &o, sizeof o) ? 0 : EINVAL;
    }
    case SETXATTR: case GETXATTR: case LISTXATTR: case REMOVEXATTR: return extra(j);
    case FALLOCATE: return allocate(j);
    case COPY: return copy(j);
    case LSEEK: {
      struct { uint64_t file; int64_t at; uint32_t what, _; } l;
      if (!take(j, &l, sizeof l)) return EINVAL;
      if (!(x = file(j, l.file))) return EBADF;
      if (l.what != 3 && l.what != 4) return EINVAL;
      off_t at = lseek(x->fd, l.at, l.what == 3 ? SEEK_DATA : SEEK_HOLE);
      return at < 0 ? errno : give(j, &at, 8) ? 0 : EINVAL;
    }
    // Everything is written at once, so there's nothing left to do when a file is closed. Linux asks once and never again. It also keeps the
    // locks that programs have on files itself, and for all containers together.
    default: return ENOSYS;
  }
}

// --- between Linux and here ---

// `n` bytes of Linux's memory, or nothing if they aren't all there.
static void *memory(struct folders *f, uint64_t at, uint64_t n) {
  return at < f->ram_at || n > f->ram_size || at - f->ram_at > f->ram_size - n ? NULL : f->ram + (at - f->ram_at);
}

// The next question in this ring. Only the lookout calls this.
static bool next(struct folders *f, struct ring *r, struct job *j) {
  if (r->seen == atomic_load_explicit(&r->ask->n, memory_order_acquire)) return false;
  j->f = f;
  j->ring = r;
  j->head = r->ask->ring[r->seen++ % r->size];
  j->n_in = j->n_out = j->i_in = j->i_out = 0;
  j->left_in = j->room = j->said = 0;
  j->ask = (struct ask){0};
  typeof(r->part) table = r->part;
  uint32_t size = r->size, i = j->head;
  for (uint32_t n = 0; n < 2 * (PAGES + 16) && i < size; n++) {
    typeof(*table) p = table[i];
    atomic_signal_fence(memory_order_seq_cst); // it's read once and not again after the checks, when Linux may have changed it
    void *m = memory(f, p.at, p.len);
    if (!m) break;
    if (p.flags & 4) {
      if (table != r->part) break;
      table = m;
      size = p.len / 16;
      i = 0;
      continue;
    }
    bool out = p.flags & 2;
    int *k = out ? &j->n_out : &j->n_in;
    if (*k == PAGES + 16) break;
    if (p.len) {
      (out ? j->out : j->in)[(*k)++] = (struct iovec){m, p.len};
      *(out ? &j->room : &j->left_in) += p.len;
    }
    if (!(p.flags & 1)) break;
    i = p.next;
  }
  return true;
}

static void answer(struct job *j) {
  struct folders *f = j->f;
  struct ring *r = j->ring;
  uint32_t total = 0;
  if (take(j, &j->ask, sizeof j->ask) && j->room >= sizeof(struct answer)) {
    // Its place is at the start, but it's known last. The first part of the answer is always its own.
    struct answer *a = j->out[0].iov_len >= sizeof *a ? j->out[0].iov_base : NULL;
    if (a) {
      j->room -= sizeof *a;
      j->out[0].iov_base = a + 1;
      if (!(j->out[0].iov_len -= sizeof *a)) j->i_out++;
      int e = work(j);
      total = sizeof *a + (e ? 0 : j->said);
      *a = (struct answer){total, -(e ? linux_error(e) : 0), j->ask.id};
    }
  } else if (j->ask.what == FORGET || j->ask.what == FORGET_MANY) {
    work(j);
  }
  put_back(j);
  os_unfair_lock_lock(&r->lock);
  uint16_t n = atomic_load_explicit(&r->done->n, memory_order_relaxed);
  r->done->ring[n % r->size].id = j->head;
  r->done->ring[n % r->size].len = total;
  atomic_store(&r->done->n, n + 1);
  os_unfair_lock_unlock(&r->lock);
  // Whoever waits for this looks by itself for a while, and sleeps after that.
  uint32_t q = (uint32_t)(r - f->rings);
  if (atomic_load(&f->shared->waits[q]) && atomic_exchange(&f->shared->waits[q], 0)) f->wake(f->wake_with);
}

static bool more(struct folders *f) {
  for (uint32_t q = 0; q < f->n; q++) if (f->rings[q].seen != atomic_load_explicit(&f->rings[q].ask->n, memory_order_acquire)) return true;
  return false;
}

static void *thread(void *);
// Gets one more thread to look, a new one if all have something to do. The caller has the gate.
static void call(struct folders *f) {
  if (f->calls < f->idle) {
    f->calls++;
    pthread_cond_signal(&f->bell);
  } else if (!f->idle && f->threads < THREADS && !f->stop) {
    pthread_t t;
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    pthread_attr_set_qos_class_np(&a, QOS_CLASS_USER_INITIATED, 0);
    f->threads++;
    if (pthread_create(&t, &a, thread, f)) f->threads--;
    pthread_attr_destroy(&a);
  }
}

void folders_knock(struct folders *f) {
  pthread_mutex_lock(&f->gate);
  call(f);
  pthread_mutex_unlock(&f->gate);
}

// How long the lookout goes on when nothing comes, and how often another thread sees whether there still is one, in nanoseconds.
enum { PATIENCE = 500000, CHECK = 1000000 };

// Waits for the next question, or returns false when there was none for a while and Linux has to knock from now on.
static bool look_out(struct folders *f, struct job *j) {
  uint64_t start = now_ns();
  // Those who sleep have to check from time to time now.
  if (atomic_exchange(&f->shared->asleep, 0)) folders_knock(f);
  while (!f->stop) {
    uint32_t bell = atomic_load_explicit(&f->shared->bell, memory_order_acquire);
    // Not always the same one first, so that all get their turn.
    for (uint32_t i = 0; i < f->n; i++) if (next(f, &f->rings[(f->turn + i) % f->n], j)) { f->turn += i + 1; return true; }
    if (now_ns() - start > PATIENCE) {
      // It may have asked something just before.
      atomic_store(&f->shared->asleep, 1);
      if (!more(f)) return false;
      atomic_store(&f->shared->asleep, 0);
      continue;
    }
    for (int i = 0; i < 100 && atomic_load_explicit(&f->shared->bell, memory_order_relaxed) == bell; i++) __builtin_arm_yield();
  }
  return false;
}

// At most one thread is the lookout. It answers what it finds, so nobody has to be woken up for that, and then looks again. If that takes
// longer, or there's more to do, another one takes over.
static void *thread(void *x) {
  struct folders *f = x;
  struct job *j = calloc(1, sizeof *j);
  while (j && !f->stop) {
    if (!atomic_exchange(&f->looking, true)) {
      bool got = look_out(f, j), help = got && more(f);
      f->taken++;
      atomic_store(&f->looking, false);
      if (got) {
        if (help || !f->idle) folders_knock(f);
        answer(j);
        continue;
      }
    }
    pthread_mutex_lock(&f->gate);
    f->idle++;
    while (!f->calls && !f->stop) {
      if (f->checking || f->shared->asleep) { pthread_cond_wait(&f->bell, &f->gate); continue; }
      uint32_t before = f->taken;
      struct timespec t = {.tv_nsec = CHECK};
      f->checking = true;
      pthread_cond_timedwait_relative_np(&f->bell, &f->gate, &t);
      f->checking = false;
      if (!f->looking && f->taken == before) break;
    }
    if (f->calls) f->calls--;
    f->idle--;
    pthread_mutex_unlock(&f->gate);
  }
  free(j);
  pthread_mutex_lock(&f->gate);
  if (!--f->threads) pthread_cond_signal(&f->empty);
  pthread_mutex_unlock(&f->gate);
  return NULL;
}

// Whether Linux did this itself, and so has told everyone already. macOS says that this program did it, but someone else may have changed it
// as well since then. When it's still open there, that isn't known yet, and `or_open` decides.
bool folders_know(struct folders *f, const char *path, bool or_open) {
  struct stat s;
  if (lstat(path, &s)) return false;
  os_unfair_lock_lock(&f->lock);
  struct node *n = f->by_ino[place(s.st_dev, s.st_ino)];
  while (n && (n->ino != s.st_ino || n->dev != s.st_dev)) n = n->next_by_ino;
  bool same = n && n->mine.tv_sec == s.st_ctimespec.tv_sec && n->mine.tv_nsec == s.st_ctimespec.tv_nsec;
  for (struct file *x = n && or_open ? n->files : NULL; x; x = x->next_of_node) same = same || x->wrote;
  os_unfair_lock_unlock(&f->lock);
  return same;
}

// The path of what Linux knows by this number.
bool folders_find(struct folders *f, uint64_t ino, char *path) {
  char by_number[64];
  snprintf(by_number, sizeof by_number, "/.vol/%d/%llu", f->main_dev, ino);
  int fd = open(by_number, O_EVTONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
  if (fd < 0) return false;
  struct stat s;
  bool good = !fstat(fd, &s) && (s.st_ino != f->hidden_ino || s.st_dev != f->hidden_dev) && !fcntl(fd, F_GETPATH, path);
  close(fd);
  os_unfair_lock_lock(&f->lock);
  struct node *n = f->by_ino[place(f->main_dev, ino)];
  while (n && (n->ino != ino || n->dev != f->main_dev)) n = n->next_by_ino;
  os_unfair_lock_unlock(&f->lock);
  return good && n;
}

struct folders *folders_start(struct shared *s, char *ram, uint64_t ram_at, uint64_t ram_size, const char *hidden, void (*wake)(void *), void *with) {
  struct folders *f = calloc(1, sizeof *f);
  struct stat h;
  if (!f) return NULL;
  *f = (struct folders){.shared = s, .ram = ram, .ram_at = ram_at, .ram_size = ram_size, .wake = wake, .wake_with = with, .last_id = ROOT, .n = s->queues,
    .lock = OS_UNFAIR_LOCK_INIT, .gate = PTHREAD_MUTEX_INITIALIZER, .bell = PTHREAD_COND_INITIALIZER, .empty = PTHREAD_COND_INITIALIZER};
  if (lstat(hidden, &h) || !f->n || f->n > QUEUES) { free(f); return NULL; }
  f->hidden_dev = f->main_dev = h.st_dev;
  f->hidden_ino = h.st_ino;
  if (!lstat(TOP[0], &h)) f->main_dev = h.st_dev;
  for (uint32_t q = 0; q < f->n; q++) {
    struct ring *r = &f->rings[q];
    r->size = s->queue[q].size;
    r->lock = OS_UNFAIR_LOCK_INIT;
    r->part = memory(f, s->queue[q].parts, 16ull * r->size);
    r->ask = memory(f, s->queue[q].asked, 4 + 2ull * r->size);
    r->done = memory(f, s->queue[q].answered, 4 + 8ull * r->size);
    if (!r->size || r->size > 32768 || r->size & (r->size - 1) || !r->part || !r->ask || !r->done) { free(f); return NULL; }
  }
  // The Mac needs a few files for each program in Linux that has some open.
  struct rlimit r;
  int most = 0;
  size_t size = sizeof most;
  if (!getrlimit(RLIMIT_NOFILE, &r) && !sysctlbyname("kern.maxfilesperproc", &most, &size, NULL, 0) && r.rlim_cur < (rlim_t)most) {
    r.rlim_cur = r.rlim_max < (rlim_t)most ? r.rlim_max : (rlim_t)most;
    setrlimit(RLIMIT_NOFILE, &r);
  }
  folders_knock(f);
  return f;
}

// Nothing here touches Linux's memory after this, unless it returns false.
bool folders_stop(struct folders *f) {
  pthread_mutex_lock(&f->gate);
  f->stop = true;
  pthread_cond_broadcast(&f->bell);
  // One may still wait for a disk that doesn't answer. Then all of this stays where it is.
  struct timespec t = {.tv_sec = 3};
  while (f->threads && !pthread_cond_timedwait_relative_np(&f->empty, &f->gate, &t));
  bool stuck = f->threads;
  pthread_mutex_unlock(&f->gate);
  if (stuck) return false;
  for (int i = 0; i < HANDLES; i++) if (f->handles[i].node) close(f->handles[i].fd);
  for (int i = 0; i < BUCKETS; i++) {
    for (struct file *x = f->files[i], *y; x; x = y) { y = x->next; let_go(x); }
    for (struct node *n = f->by_id[i], *m; n; n = m) { m = n->next_by_id; free(n->name); free(n); }
  }
  free(f);
  return true;
}
