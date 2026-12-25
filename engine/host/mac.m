// The engine's hands: the virtual computer, which only Apple's own language can run, and copying bytes to and from it. It decides nothing.
// `main.blood` does.
#import <CoreServices/CoreServices.h>
#import <Foundation/Foundation.h>
#import <Virtualization/Virtualization.h>
#include "folders.h"
#include <arpa/inet.h>
#include <ctype.h>
#include <dns_sd.h>
#include <errno.h>
#include <fcntl.h>
#include <fts.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

static dispatch_queue_t q; // everything about `vm` happens on it
static VZVirtualMachine *vm;
static atomic_int asked;   // 1: switch off
static atomic_int busy;    // connections that do some work
static _Atomic int64_t last_ms;
static _Atomic uint32_t linux_ip;     // Linux's own address, or 0
static _Atomic int64_t not_before_ms[65536]; // when to try each port there again
static _Atomic int64_t pause_ms[65536];      // and how long it waited for that the last time
static NSMutableSet<NSNumber *> *straight; // the connections to it
static dispatch_queue_t tellers; // everything about `told` happens on it
static int told = -1;            // the connection that tells Linux what changed in the Mac's folders

static int64_t now_ms(void) { return (int64_t)(clock_gettime_nsec_np(CLOCK_MONOTONIC) / 1000000); }
static int32_t say(uint8_t *out, size_t n, NSString *s) { if (n) strlcpy((char *)out, s.UTF8String ?: "?", n); return -1; }
static void on_signal(int s) { asked = 1; }

// --- memory that Linux doesn't need any more ---

// macOS keeps every page that Linux ever touched, also when it's free again, and packs it once the Mac is short of memory. Here Linux hands
// over free pages for a moment, and macOS hears that what's in them doesn't matter: a packed one is gone at once, and one that isn't becomes
// all zeros, which take no room when they're packed. Apple has such a device too, but it only says so in a way that macOS ignores while the
// page belongs to a virtual computer.
static id borrower; // like `vm`, it's only for `q`

API_AVAILABLE(macos(27.0)) @interface Borrower : NSObject <VZCustomVirtioDeviceConfigurationDelegate, VZCustomVirtioDeviceDelegate>
@property VZCustomVirtioDevice *device;
@property BOOL asks; // how much is free
@property uint32_t free_mb;
@property uint32_t borrowed; // pages of 4 KB
// Each has its own, since someone may still wait for an answer when Linux crashes and starts again.
@property dispatch_semaphore_t told;
@end

@implementation Borrower
- (void)customVirtioConfiguration:(VZCustomVirtioDeviceConfiguration *)c didCreateDevice:(VZCustomVirtioDevice *)d { self.device = d; d.delegate = self; }

// `pages` says which ones, by their numbers. macOS has bigger pages than Linux, so only what fills whole ones counts.
- (void)forget:(NSData *)pages {
  NSMutableData *sorted = [pages mutableCopy];
  uint32_t *p = sorted.mutableBytes;
  size_t n = sorted.length / 4;
  uint64_t page = (uint64_t)getpagesize();
  qsort_b(p, n, 4, ^(const void *a, const void *b) { uint32_t x = *(uint32_t *)a, y = *(uint32_t *)b; return (x > y) - (x < y); });
  for (size_t i = 0, k; i < n; i = k) {
    for (k = i + 1; k < n && p[k] == p[k - 1] + 1;) k++;
    uint64_t from = (((uint64_t)p[i] << 12) + page - 1) / page * page, to = ((uint64_t)p[k - 1] + 1 << 12) / page * page;
    if (from < to) madvise([self.device guestMemoryMappingAtPhysicalAddress:from length:to - from].mutableBytes, to - from, MADV_ZERO);
  }
}

- (void)customVirtioDevice:(VZCustomVirtioDevice *)d didReceiveNotificationForQueue:(VZVirtioQueue *)queue {
  enum { TAKE, GIVE, TELL };
  // Linux fills in a new answer each time it gets the old one back. The last one stays where it is, until someone asks again.
  if (queue.queueIndex == TELL && !self.asks) return;
  for (VZVirtioQueueElement *e; (e = queue.nextElement);) {
    NSData *b = [e readBytesWithExactLength:e.readBuffersAvailableByteCount error:nil];
    if (queue.queueIndex == TELL) {
      const struct __attribute__((packed)) { uint16_t what; uint64_t n; } *s = b.bytes;
      for (size_t i = 0; i < b.length / sizeof *s; i++) if (s[i].what == 4) self.free_mb = (uint32_t)(s[i].n >> 20);
      self.asks = NO;
      [queue nextElement]; // Apple only rings again after an empty look
      [e returnToQueue];
      dispatch_semaphore_signal(self.told);
      return;
    }
    // Linux waits with these pages until it gets the list back.
    if (queue.queueIndex == TAKE) { [self forget:b]; self.borrowed += b.length / 4; } else self.borrowed -= b.length / 4;
    [e returnToQueue];
  }
}
@end

// Does `f` with the device, on its own queue, unless there's none.
API_AVAILABLE(macos(27.0)) static void with_borrower(void (^f)(Borrower *)) {
  __block Borrower *b = nil;
  if (q) dispatch_sync(q, ^{ b = vm ? borrower : nil; });
  if (b.device) dispatch_sync(b.device.deviceQueue, ^{ @autoreleasepool { f(b); } });
}

// How many megabytes Linux has free, or 0 when it doesn't say.
uint32_t vm_free(void) {
  if (@available(macOS 27.0, *)) {
    __block Borrower *asked = nil;
    with_borrower(^(Borrower *b) {
      while (!dispatch_semaphore_wait(b.told, DISPATCH_TIME_NOW)) {}
      VZVirtioQueue *queue = [b.device queueAtIndex:2];
      VZVirtioQueueElement *old = queue.nextElement;
      // Without an old answer, a new one is on its way already.
      if (old) [queue nextElement];
      b.asks = YES;
      asked = b;
      [old returnToQueue];
    });
    if (asked && !dispatch_semaphore_wait(asked.told, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC))) return asked.free_mb;
  }
  return 0;
}

// Asks Linux to hand over `mb` megabytes, more or fewer than now.
void vm_borrow(uint32_t mb) {
  if (@available(macOS 27.0, *)) with_borrower(^(Borrower *b) {
    uint32_t all[4] = {mb << 8};
    NSData *d = [NSData dataWithBytes:all length:sizeof all];
    [b.device updateDeviceSpecificConfiguration:[[VZVirtioDeviceSpecificConfiguration alloc] initWithConfigurationData:d] completionHandler:^(NSError *e) {}];
  });
}

uint32_t vm_borrowed(void) {
  __block uint32_t n = 0;
  if (@available(macOS 27.0, *)) with_borrower(^(Borrower *b) { n = b.borrowed >> 8; });
  return n;
}

// About how many of Linux's `mb` megabytes macOS has packed, or put on the Mac's disk. It only looks at a few of them.
uint32_t vm_packed(uint32_t mb) {
  __block uint64_t n = 0;
  uint64_t page = (uint64_t)getpagesize(), all = (uint64_t)mb << 20, step = 1 << 20;
  // Apple's virtual computers have their memory from this address on.
  if (@available(macOS 27.0, *)) with_borrower(^(Borrower *b) {
    char pages[2], *from = [b.device guestMemoryMappingAtPhysicalAddress:0x70000000 length:all].mutableBytes;
    for (uint64_t i = 0; from && i < all; i += step) {
      if (mincore(from + i, 2 * page, pages)) break;
      for (uint64_t k = 0; k < 2; k++) n += (pages[k] & MINCORE_PAGED_OUT) != 0;
    }
  });
  return (uint32_t)(n * step / 2 >> 20);
}

// --- the virtual computer ---

static void listen_to_linux(void);
int32_t vm_is_on(void);
static void tell_one(char what, const char *path);
static int put(int to, const char *b, size_t n);
static bool did_linux(const char *path);

// The way by which Linux gets at the Mac's folders, see `folders.c`. macOS can do this since version 27. Its own doors are slow, so they're only
// for waking each other up: Linux knocks at the first, and waits at the second. All of this happens on `line`, until the end of `stop`.
static dispatch_queue_t line;
API_AVAILABLE(macos(27.0))
@interface Shared : NSObject <VZCustomVirtioDeviceConfigurationDelegate, VZCustomVirtioDeviceDelegate>
@property (strong) VZCustomVirtioDevice *device;
@property (strong) VZGuestMemoryMapping *ram;
@property (copy) NSString *hidden;
@property uint64_t size;
@property struct folders *folders;
@property struct shared *shared;
@property uint32_t noticed;
@end
static void wake_linux(void *x);
@implementation Shared
- (void)customVirtioConfiguration:(VZCustomVirtioDeviceConfiguration *)c didCreateDevice:(VZCustomVirtioDevice *)d { self.device = d; d.delegate = self; }
- (void)customVirtioDevice:(VZCustomVirtioDevice *)d didReceiveNotificationForQueue:(VZVirtioQueue *)queue {
  if (queue.queueIndex) return;
  if (self.folders) {
    folders_knock(self.folders);
    if (self.shared->watched != self.noticed) dispatch_async(tellers, ^{ [self notice]; });
  }
  for (VZVirtioQueueElement *e; (e = [queue nextElement]); [e returnToQueue]) {
    // The first thing that Linux says: where the memory is that both use.
    uint64_t at = 0;
    uint32_t good = 0;
    if ([e readBytesIntoBuffer:&at exactLength:sizeof at error:nil] && !self.folders && [self find:at]) {
      self.shared = (struct shared *)((char *)self.ram.mutableBytes + (at - self.ram.physicalAddress));
      self.folders = folders_start(self.shared, self.ram.mutableBytes, self.ram.physicalAddress, self.size, self.hidden.fileSystemRepresentation, wake_linux, (__bridge void *)self);
    }
    good = self.folders != NULL;
    [e writeBuffer:&good exactLength:sizeof good error:nil];
  }
}
// All of Linux's memory, which has `at` in it. macOS doesn't say where it starts, but whether something is a part of it.
- (BOOL)find:(uint64_t)at {
  uint64_t step = 1 << 20, in = at / step, out = in - MIN(in, self.size / step);
  while (in - out > 1) {
    uint64_t middle = (in + out) / 2;
    if ([self.device guestMemoryMappingAtPhysicalAddress:middle * step length:step]) in = middle; else out = middle;
  }
  self.ram = [self.device guestMemoryMappingAtPhysicalAddress:in * step length:self.size];
  return self.ram && at + sizeof(struct shared) <= in * step + self.size;
}
- (BOOL)knows:(const char *)path orOpen:(BOOL)open { @synchronized(self) { return self.folders && folders_know(self.folders, path, open); } }
// Programs in Linux began to watch something. The caller is on `tellers`.
- (void)notice {
  char path[PATH_MAX];
  for (;;) {
    BOOL found;
    @synchronized(self) {
      struct shared *s = self.shared;
      if (!self.folders || s->watched == self.noticed) return;
      if (s->watched - self.noticed > WATCHES) self.noticed = s->watched - WATCHES;
      found = folders_find(self.folders, s->watch[self.noticed++ % WATCHES], path);
    }
    if (found) notice(path);
  }
}
- (void)stop {
  @synchronized(self) {
    // A thread that's stuck still has Linux's memory in use.
    if (self.folders && !folders_stop(self.folders)) CFBridgingRetain(self.ram);
    self.folders = NULL;
    self.noticed = 0;
  }
  self.ram = nil;
  self.device = nil;
}
- (void)customVirtioDeviceWillStop:(VZCustomVirtioDevice *)d { [self stop]; }
- (void)customVirtioDeviceWillReset:(VZCustomVirtioDevice *)d { [self stop]; self.device = d; }
@end
static API_AVAILABLE(macos(27.0)) Shared *shared;
static void wake_linux(void *x) {
  if (@available(macOS 27, *)) dispatch_async(line, ^{ [[[shared.device queueAtIndex:1] nextElement] returnToQueue]; });
}

// Rosetta for Linux: 0 when this Mac can't have it, 1 when it isn't installed, 2 when it is.
int32_t vm_rosetta(void) { return (int32_t)VZLinuxRosettaDirectoryShare.availability; }

// What programs in Linux save goes to the Mac's drive at once, but the drive may keep it in its own memory for a while, and write it in another
// order. Waiting for the drive every time makes it 17 times slower. So it's told to write everything down every 2 seconds, while there's
// something new, and when Linux is off: a power cut can only touch what came after that.
static NSString *disk_path;
static atomic_int times_started;

static void write_down(struct timespec *last) {
  struct stat s;
  const char *path = disk_path.fileSystemRepresentation;
  if (!path || stat(path, &s) || (s.st_mtimespec.tv_sec == last->tv_sec && s.st_mtimespec.tv_nsec == last->tv_nsec)) return;
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return;
  if (!fcntl(fd, F_FULLFSYNC)) *last = s.st_mtimespec;
  close(fd);
}

static void keep_safe(int mine) {
  struct timespec last = {0};
  for (; vm_is_on() && times_started == mine; sleep(2)) write_down(&last);
}

// `system` is the file with Linux and Docker, which is only read, or empty.
int32_t vm_start(const char *kernel, const char *start, const char *disk, const char *system, const char *log, const char *mac, uint32_t mb, uint8_t *out, size_t n) {
  last_ms = now_ms();
  @autoreleasepool {
    NSError *e = nil;
    VZVirtualMachineConfiguration *c = [VZVirtualMachineConfiguration new];
    VZLinuxBootLoader *boot = [[VZLinuxBootLoader alloc] initWithKernelURL:[NSURL fileURLWithPath:@(kernel)]];
    boot.initialRamdiskURL = [NSURL fileURLWithPath:@(start)];
    // The folder with the disk mustn't be reached through the folders that are shared below. Its name comes last, since it may have spaces.
    char own_folder[PATH_MAX] = "";
    realpath([@(disk) stringByDeletingLastPathComponent].fileSystemRepresentation, own_folder);
    boot.commandLine = [NSString stringWithFormat:@"console=hvc0 quiet panic=-1 init_on_alloc=0 hide=%@", @(own_folder)];
    c.bootLoader = boot;
    c.CPUCount = MIN(NSProcessInfo.processInfo.processorCount, VZVirtualMachineConfiguration.maximumAllowedCPUCount);
    c.memorySize = (uint64_t)mb << 20;
    VZDiskImageStorageDeviceAttachment *a = [[VZDiskImageStorageDeviceAttachment alloc] initWithURL:[NSURL fileURLWithPath:@(disk)] readOnly:NO cachingMode:VZDiskImageCachingModeCached synchronizationMode:VZDiskImageSynchronizationModeFsync error:&e];
    if (!a) return say(out, n, e.localizedDescription);
    c.storageDevices = @[ [[VZVirtioBlockDeviceConfiguration alloc] initWithAttachment:a] ];
    if (*system) {
      VZDiskImageStorageDeviceAttachment *b = [[VZDiskImageStorageDeviceAttachment alloc] initWithURL:[NSURL fileURLWithPath:@(system)] readOnly:YES error:&e];
      if (!b) return say(out, n, e.localizedDescription);
      c.storageDevices = [c.storageDevices arrayByAddingObject:[[VZVirtioBlockDeviceConfiguration alloc] initWithAttachment:b]];
    }
    // Time Machine would copy all of it every hour, and never in a state that works.
    [[NSURL fileURLWithPath:@(disk)] setResourceValue:@YES forKey:NSURLIsExcludedFromBackupKey error:nil];
    VZVirtioNetworkDeviceConfiguration *net = [[VZVirtioNetworkDeviceConfiguration alloc] init];
    net.attachment = [[VZNATNetworkDeviceAttachment alloc] init];
    // Always the same one, so that macOS gives it the same address each time. It only has about 250, for an hour each.
    NSString *own = [NSString stringWithContentsOfFile:@(mac) encoding:NSUTF8StringEncoding error:nil];
    VZMACAddress *m = own ? [[VZMACAddress alloc] initWithString:[own stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet]] : nil;
    if (!m) {
      m = [VZMACAddress randomLocallyAdministeredAddress];
      if (![m.string writeToFile:@(mac) atomically:NO encoding:NSUTF8StringEncoding error:&e]) return say(out, n, e.localizedDescription);
    }
    net.MACAddress = m;
    c.networkDevices = @[ net ];
    // The Mac's folders that containers can use, at the same places inside. Linux can only do there what this user can.
    NSMutableDictionary *dirs = [NSMutableDictionary new];
    for (NSString *at in @[ @"/Users", @"/Volumes", @"/private/tmp", @"/private/var/folders" ])
      dirs[at.lastPathComponent] = [[VZSharedDirectory alloc] initWithURL:[NSURL fileURLWithPath:at] readOnly:NO];
    if (!tellers) tellers = dispatch_queue_create("tellers", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0));
    if (@available(macOS 27, *)) {
      if (!line) line = dispatch_queue_create("folders", dispatch_queue_attr_make_with_qos_class(NULL, QOS_CLASS_USER_INTERACTIVE, 0));
      static dispatch_source_t quick;
      if (!shared) {
        shared = [Shared new]; // it stays, since several threads use it
        quick = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)notice_start(tell_one, did_linux), 0, tellers);
        dispatch_source_set_event_handler(quick, ^{ notice_look(); });
        dispatch_resume(quick);
      }
      shared.hidden = @(own_folder);
      shared.size = c.memorySize;
      VZCustomVirtioDeviceConfiguration *d = [VZCustomVirtioDeviceConfiguration new];
      d.deviceID = 63; // `mac.c` looks for this
      d.PCIClassID = 0xff;
      d.virtioQueueCount = 2;
      d.provider = [[VZCustomVirtioDeviceDelegateProvider alloc] initWithDeviceQueue:line delegate:shared];
      c.customVirtioDevices = @[ d ];
    } else {
      VZVirtioFileSystemDeviceConfiguration *mac = [[VZVirtioFileSystemDeviceConfiguration alloc] initWithTag:@"mac"];
      mac.share = [[VZMultipleDirectoryShare alloc] initWithDirectories:dirs];
      c.directorySharingDevices = @[ mac ];
    }
    c.socketDevices = @[ [[VZVirtioSocketDeviceConfiguration alloc] init] ];
    // Rosetta, which runs programs made for Intel. Only the user can install it.
    if (vm_rosetta() == 2) {
      VZVirtioFileSystemDeviceConfiguration *r = [[VZVirtioFileSystemDeviceConfiguration alloc] initWithTag:@"rosetta"];
      VZLinuxRosettaDirectoryShare *share = [[VZLinuxRosettaDirectoryShare alloc] initWithError:nil];
      // Where programs find the daemon that keeps their translations. It's in /dev, which containers have in memory, so it doesn't get into images.
      if (@available(macOS 14, *)) share.options = [[VZLinuxRosettaUnixSocketCachingOptions alloc] initWithPath:@"/dev/rosetta/sock" error:nil];
      r.share = share;
      if (share) c.directorySharingDevices = [c.directorySharingDevices arrayByAddingObject:r];
    }
    c.entropyDevices = @[ [[VZVirtioEntropyDeviceConfiguration alloc] init] ];
    int fd = open(log, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    VZVirtioConsoleDeviceSerialPortConfiguration *port = [[VZVirtioConsoleDeviceSerialPortConfiguration alloc] init];
    port.attachment = [[VZFileHandleSerialPortAttachment alloc] initWithFileHandleForReading:nil fileHandleForWriting:[[NSFileHandle alloc] initWithFileDescriptor:fd closeOnDealloc:YES]];
    c.serialPorts = @[ port ];
    id forgets = nil;
    if (@available(macOS 27.0, *)) {
      VZCustomVirtioDeviceConfiguration *b = [[VZCustomVirtioDeviceConfiguration alloc] init];
      b.deviceID = 5;
      b.PCIClassID = 0xff;
      b.virtioQueueCount = 3;
      // Linux tells how much is free, and takes everything back by itself before it would end a program for lack of memory.
      b.optionalFeatures.subset0 = 1 << 1 | 1 << 2;
      b.deviceSpecificConfiguration = [[VZVirtioDeviceSpecificConfiguration alloc] initWithConfigurationData:[NSMutableData dataWithLength:16]];
      Borrower *mine = [Borrower new];
      mine.told = dispatch_semaphore_create(0);
      forgets = mine;
      b.provider = [[VZCustomVirtioDeviceDelegateProvider alloc] initWithDeviceQueue:dispatch_queue_create("borrow", DISPATCH_QUEUE_SERIAL) delegate:mine];
      c.customVirtioDevices = [c.customVirtioDevices arrayByAddingObject:b]; // the one for the folders is there already
    }
    if (![c validateWithError:&e]) return say(out, n, [NSString stringWithFormat:@"%@ %@ Is another engine using this disk?", e.localizedDescription, e.localizedFailureReason ?: @""]);

    if (!q) q = dispatch_queue_create("vm", DISPATCH_QUEUE_SERIAL);
    __block NSError *failed = nil;
    dispatch_semaphore_t up = dispatch_semaphore_create(0);
    dispatch_async(q, ^{
      borrower = forgets;
      vm = [[VZVirtualMachine alloc] initWithConfiguration:c queue:q];
      listen_to_linux();
      [vm startWithCompletionHandler:^(NSError *x) { failed = x; dispatch_semaphore_signal(up); }];
    });
    if (dispatch_semaphore_wait(up, dispatch_time(DISPATCH_TIME_NOW, 60 * NSEC_PER_SEC))) return say(out, n, @"starting took too long");
    if (failed) return say(out, n, [NSString stringWithFormat:@"%@ %@", failed.localizedDescription, failed.localizedFailureReason ?: @""]);
    disk_path = @(disk);
    int mine = ++times_started;
    [NSThread detachNewThreadWithBlock:^{ @autoreleasepool { keep_safe(mine); } }];
    return 0;
  }
}

// Whether it runs.
int32_t vm_is_on(void) {
  if (!q) return 0;
  __block int32_t on = 0;
  dispatch_sync(q, ^{ on = vm && vm.state == VZVirtualMachineStateRunning; });
  return on;
}

// Lets go of it, and cuts it off if it still runs. Its memory is the Mac's again then.
void vm_drop(void) {
  if (!q) return;
  linux_ip = 0;
  dispatch_semaphore_t off = dispatch_semaphore_create(0);
  dispatch_async(q, ^{
    if (vm.canStop) [vm stopWithCompletionHandler:^(NSError *x) { dispatch_semaphore_signal(off); }];
    else dispatch_semaphore_signal(off);
  });
  dispatch_semaphore_wait(off, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC));
  dispatch_sync(q, ^{ vm = nil; borrower = nil; });
  if (@available(macOS 27, *)) if (line) dispatch_sync(line, ^{ [shared stop]; });
  write_down(&(struct timespec){0});
  if (tellers) dispatch_async(tellers, ^{
    if (told >= 0) close(told);
    told = -1;
    notice_forget();
  });
  // The other side can't say goodbye any more, so whoever still waits for it is told here.
  @synchronized(NSProcessInfo.processInfo) { for (NSNumber *fd in straight) shutdown(fd.intValue, SHUT_RDWR); }
}

// A connection to one of the doors inside, or -1. Who gets it has to close it. Reading gives up after `patience` seconds, unless that's 0.
static int door(uint32_t port, int patience) {
  if (!q) return -1;
  @autoreleasepool {
    __block int fd = -1;
    __block BOOL late = NO;
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    dispatch_async(q, ^{
      VZVirtioSocketDevice *d = (VZVirtioSocketDevice *)vm.socketDevices.firstObject;
      if (!d || vm.state != VZVirtualMachineStateRunning) { dispatch_semaphore_signal(done); return; }
      [d connectToPort:port completionHandler:^(VZVirtioSocketConnection *c, NSError *e) {
        if (c && !late) fd = fcntl(c.fileDescriptor, F_DUPFD_CLOEXEC, 0);
        dispatch_semaphore_signal(done);
      }];
    });
    if (dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))) {
      dispatch_sync(q, ^{ late = YES; });
    }
    if (fd >= 0) {
      int on = 1;
      struct timeval limit = {.tv_sec = patience};
      setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
      setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
    }
    return fd;
  }
}

// For the engine's own questions. If an answer or its end ever gets lost, it asks again instead of waiting forever.
int32_t vm_door(uint32_t port) { return door(port, 10); }

// --- the Mac's folders ---


static bool did_linux(const char *path) {
  if (@available(macOS 27, *)) return [shared knows:path orOpen:YES];
  return false;
}
// `mac.c` says what the letters mean.
static void add_line(NSMutableData *all, char what, const char *path) {
  if (strchr(path, '\n')) return;
  [all appendBytes:&what length:1];
  [all appendBytes:path length:strlen(path)];
  [all appendBytes:"\n" length:1];
}
static void tell(NSData *all) {
  // Linux may have been switched off and on since the last time.
  for (int tries = 0; all.length && tries < 2; tries++) {
    if (told < 0) told = door(1027, 0);
    if (told >= 0 && !put(told, all.bytes, all.length)) return;
    if (told >= 0) close(told);
    told = -1;
  }
}
static void tell_one(char what, const char *path) {
  @autoreleasepool {
    NSMutableData *all = [NSMutableData new];
    add_line(all, what, path);
    tell(all);
  }
}
static NSArray<NSString *> *watched;  // what macOS tells about
static time_t complete;               // everything that happened before this was told
static time_t mark;                   // and this comes next, as soon as macOS tells of an event that's as new as `mark_id`
static FSEventStreamEventId mark_id;
// macOS forgot what happened in this folder, because it was too much at once. So everything that has changed since then is looked for.
static void look_everywhere(NSString *folder) {
  char *roots[] = {(char *)folder.fileSystemRepresentation, NULL};
  FTS *all = fts_open(roots, FTS_PHYSICAL | FTS_NOCHDIR, NULL);
  if (!all) return;
  @autoreleasepool {
    NSMutableData *lines = [NSMutableData new];
    for (FTSENT *e; (e = fts_read(all));) {
      if (e->fts_info == FTS_DP || !e->fts_statp || e->fts_statp->st_ctimespec.tv_sec < complete) continue;
      // When names in its folder changed, this may be one of them.
      add_line(lines, e->fts_level > 0 && e->fts_parent->fts_statp->st_mtimespec.tv_sec >= complete ? 'n' : 'm', e->fts_path);
      if (e->fts_info == FTS_D) add_line(lines, 's', e->fts_path);
      if (lines.length > 1 << 16) { tell(lines); lines.length = 0; }
    }
    tell(lines);
  }
  fts_close(all);
}
static void changed(ConstFSEventStreamRef s, void *x, size_t n, void *paths, const FSEventStreamEventFlags *f, const FSEventStreamEventId *id) {
  @autoreleasepool {
    NSMutableData *all = [NSMutableData new];
    NSMutableSet<NSString *> *again = [NSMutableSet new];
    for (size_t i = 0; i < n; i++) {
      const char *path = ((char **)paths)[i];
      if (f[i] & kFSEventStreamEventFlagMustScanSubDirs) {
        BOOL inside = NO;
        for (NSString *w in watched) if (!strncmp(path, w.fileSystemRepresentation, strlen(w.fileSystemRepresentation))) inside = YES;
        [again addObjectsFromArray:inside ? @[ @(path) ] : watched];
        continue;
      }
      char what = f[i] & (kFSEventStreamEventFlagItemCreated | kFSEventStreamEventFlagItemRemoved | kFSEventStreamEventFlagItemRenamed) ? 'n'
                : f[i] & kFSEventStreamEventFlagItemModified ? 'm'
                : f[i] & (kFSEventStreamEventFlagItemInodeMetaMod | kFSEventStreamEventFlagItemChangeOwner) ? 'a' : 0;
      if (!what || notice_told(what, path)) continue;
      if (@available(macOS 27, *)) if (f[i] & kFSEventStreamEventFlagOwnEvent && [shared knows:path orOpen:NO]) continue;
      add_line(all, what, path);
    }
    tell(all);
    for (NSString *w in again) look_everywhere(w);
    if (n && id[n - 1] >= mark_id) {
      complete = mark;
      mark = time(NULL) - 1;
      mark_id = FSEventsGetCurrentEventId();
    }
  }
}

// Tells Linux from now on what changes in these files and folders, one in each line of `paths`, and nowhere else.
void mac_watch(const char *paths) {
  static FSEventStreamRef s;
  @autoreleasepool {
    // Nothing may be missed in between.
    FSEventStreamEventId from = s ? FSEventStreamGetLatestEventId(s) : FSEventsGetCurrentEventId();
    BOOL is_first = !s;
    if (s) { FSEventStreamStop(s); FSEventStreamInvalidate(s); FSEventStreamRelease(s); s = NULL; }
    NSMutableArray *real = [NSMutableArray new];
    char at[PATH_MAX];
    for (NSString *p in [@(paths) componentsSeparatedByString:@"\n"]) if (p.length && realpath(p.UTF8String, at)) [real addObject:@(at)];
    if (!real.count) return;
    dispatch_async(tellers, ^{
      watched = real;
      if (is_first) complete = mark = time(NULL) - 1;
    });
    s = FSEventStreamCreate(NULL, changed, NULL, (__bridge CFArrayRef)real, from, 0, kFSEventStreamCreateFlagFileEvents | kFSEventStreamCreateFlagNoDefer | kFSEventStreamCreateFlagMarkSelf);
    if (!s) return;
    FSEventStreamSetDispatchQueue(s, tellers);
    FSEventStreamStart(s);
  }
}

// Tells at which address Linux is, or that nobody knows when `ip` isn't one.
void vm_at(const char *ip) {
  struct in_addr a;
  uint32_t now = inet_pton(AF_INET, ip, &a) == 1 ? a.s_addr : 0;
  // What failed at the old address says nothing about the new one.
  if (now != linux_ip) for (int i = 0; i < 65536; i++) if (pause_ms[i]) not_before_ms[i] = pause_ms[i] = 0;
  linux_ip = now;
}

// A connection straight to `port` at Linux's own address, or -1. It's several times faster than a door, but can be missing: macOS may ask
// the user first. When Linux `asked` for the call, its port is a new one each time, so what's learned counts for all of these, at number 0.
static int go_straight(uint16_t port, BOOL asked) {
  struct sockaddr_in at = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = linux_ip};
  if (asked) port = 0;
  if (!at.sin_addr.s_addr || now_ms() < not_before_ms[port]) return -1;
  int fd = socket(AF_INET, SOCK_STREAM, 0), on = 1, idle = 30, e = 0;
  if (fd < 0) return -1;
  fcntl(fd, F_SETFD, FD_CLOEXEC);
  fcntl(fd, F_SETFL, O_NONBLOCK);
  setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
  setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
  setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof on);
  setsockopt(fd, IPPROTO_TCP, TCP_KEEPALIVE, &idle, sizeof idle);
  if (connect(fd, (struct sockaddr *)&at, sizeof at)) {
    e = errno;
    struct pollfd p = {.fd = fd, .events = POLLOUT};
    socklen_t n = sizeof e;
    if (e == EINPROGRESS && (poll(&p, 1, 300) <= 0 || getsockopt(fd, SOL_SOCKET, SO_ERROR, &e, &n))) e = ETIMEDOUT;
  }
  if (!e) { fcntl(fd, F_SETFL, 0); pause_ms[port] = 0; return fd; }
  close(fd);
  // Nobody has to wait for this again and again. But a busy Mac can be late once, so it takes a few of these to stay away for 10 seconds.
  // It's only about this port: macOS takes a whole second to believe that nobody listens at one, which looks the same as no answer.
  // Nor does it say anything when the Mac has no port of its own left for a call, after thousands of them within seconds.
  if (e != ECONNREFUSED && e != EADDRNOTAVAIL) not_before_ms[port] = now_ms() + (pause_ms[port] = MIN(MAX(2 * pause_ms[port], 250), 10000));
  return -1;
}

// --- copying ---

static int put(int to, const char *b, size_t n) {
  for (size_t i = 0; i < n;) {
    ssize_t w = write(to, b + i, n - i);
    if (w < 0 && errno == EINTR) continue;
    if (w <= 0) return -1;
    i += (size_t)w;
  }
  return 0;
}

// Copies until `from` ends, then tells `to` that nothing more comes. `each` sees every piece before it's passed on. Big pieces, much room on
// the way, and, once it's clear that much is coming, reading and writing at the same time make it four times as fast.
static void pump(int from, int to, BOOL is_to_linux, void (^each)(const char *, size_t)) {
  enum { SIZE = 1 << 20, PIECES = 4, MUCH = 8 * SIZE };
  // To programs on the Mac, twice as much room is a quarter faster. But Linux loses pieces of that, and then all waits for seconds.
  int room = 4 << 20, more = 8000 << 10;
  setsockopt(from, SOL_SOCKET, SO_RCVBUF, &room, sizeof room);
  setsockopt(to, SOL_SOCKET, SO_SNDBUF, is_to_linux ? &room : &more, sizeof room);
  char *b = malloc(PIECES * SIZE);
  ssize_t n = 0;
  __block BOOL lost = NO;
  for (size_t sum = 0; sum < MUCH; sum += (size_t)n) {
    while ((n = read(from, b, SIZE)) < 0 && errno == EINTR) {}
    if (n <= 0) break;
    if (each) each(b, (size_t)n);
    if ((lost = put(to, b, (size_t)n))) break;
  }
  if (n > 0 && !lost) {
    // The other thread writes the pieces in the order in which this one reads them. An empty one is the last.
    ssize_t *sizes = calloc(PIECES, sizeof *sizes);
    dispatch_semaphore_t empty = dispatch_semaphore_create(0), full = dispatch_semaphore_create(0), done = dispatch_semaphore_create(0);
    for (int i = 0; i < PIECES; i++) dispatch_semaphore_signal(empty);
    [NSThread detachNewThreadWithBlock:^{
      for (int i = 0;; i = (i + 1) % PIECES) {
        dispatch_semaphore_wait(full, DISPATCH_TIME_FOREVER);
        if (sizes[i] <= 0) break;
        // When nobody takes it any more, reading ends too.
        if (!lost && put(to, b + i * SIZE, (size_t)sizes[i])) { lost = YES; shutdown(from, SHUT_RD); }
        dispatch_semaphore_signal(empty);
      }
      dispatch_semaphore_signal(done);
    }];
    for (int i = 0; n > 0; i = (i + 1) % PIECES) {
      dispatch_semaphore_wait(empty, DISPATCH_TIME_FOREVER);
      while ((n = read(from, b + i * SIZE, SIZE)) < 0 && errno == EINTR) {}
      if (each && n > 0) each(b + i * SIZE, (size_t)n);
      sizes[i] = n;
      dispatch_semaphore_signal(full);
    }
    dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    free(sizes);
  }
  if (lost) shutdown(from, SHUT_RD); else shutdown(to, SHUT_WR);
  free(b);
}

// Who starts a container may visit its ports as soon as Docker says that it runs, so that answer waits until they're open.
static pthread_mutex_t ports = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ports_news = PTHREAD_COND_INITIALIZER;
static uint64_t starts_seen, starts_done;

static BOOL is_start(const char *b, size_t n) {
  if (n < 5 || memcmp(b, "POST ", 5)) return NO;
  const char *end = memchr(b, '\n', n);
  for (const char *p = b; end && p < end - 9; p++) if (!memcmp(p, "/start", 6) || !memcmp(p, "/restart", 8)) return YES;
  return NO;
}

// Until `*n` is at least `goal`, or `ms` have passed. The caller has the lock.
static void wait_until(uint64_t *n, uint64_t goal, int ms) {
  struct timespec left = {.tv_sec = ms / 1000, .tv_nsec = ms % 1000 * 1000000};
  int64_t end = now_ms() + ms;
  while (*n < goal && !pthread_cond_timedwait_relative_np(&ports_news, &ports, &left)) {
    int64_t more = MAX(end - now_ms(), 0);
    left = (struct timespec){.tv_sec = more / 1000, .tv_nsec = more % 1000 * 1000000};
  }
}

static void wait_for_ports(void) {
  pthread_mutex_lock(&ports);
  uint64_t mine = ++starts_seen;
  pthread_cond_broadcast(&ports_news);
  wait_until(&starts_done, mine, 1000);
  pthread_mutex_unlock(&ports);
}

// How many starts there were, as soon as that's more than `known`, or after 200 ms.
uint64_t mac_starts(uint64_t known) {
  pthread_mutex_lock(&ports);
  wait_until(&starts_seen, known + 1, 200);
  uint64_t n = starts_seen;
  pthread_mutex_unlock(&ports);
  return n;
}

// The ports of the first `n` are open, or can't be.
void mac_started(uint64_t n) {
  pthread_mutex_lock(&ports);
  starts_done = MAX(starts_done, n);
  pthread_cond_broadcast(&ports_news);
  pthread_mutex_unlock(&ports);
}

// The same for what comes in parts: `call.c` says why. Each starts with its size, and the last one has none.
static void pump_parts(int from, int to) {
  uint32_t left = 0;
  char *b = malloc(1 << 18);
  while (recv(from, &left, sizeof left, MSG_WAITALL) == sizeof left && left) {
    for (ssize_t n; left && (n = read(from, b, MIN(left, 1u << 18))) > 0; left -= (uint32_t)n) if (put(to, b, (size_t)n)) { shutdown(from, SHUT_RD); free(b); return; }
    if (left) break;
  }
  shutdown(to, SHUT_WR);
  free(b);
}

// Copies both ways between `client` and Linux until both are done, and closes them. When it leads to Docker, `has_start` says whether
// someone has asked it to start a container before this.
static void carry(int client, int fd, BOOL is_straight, BOOL in_parts, BOOL is_work, BOOL is_docker, BOOL has_start) {
  __block BOOL counts = is_work;
  NSNumber *key = is_straight ? @(fd) : nil;
  if (key) @synchronized(NSProcessInfo.processInfo) {
    if (!straight) straight = [NSMutableSet new];
    [straight addObject:key];
    // It went off in the meantime.
    if (!linux_ip) shutdown(fd, SHUT_RDWR);
  }
  if (fd >= 0) {
    dispatch_semaphore_t back = dispatch_semaphore_create(0);
    atomic_int *starts = calloc(1, sizeof *starts);
    *starts = has_start;
    [NSThread detachNewThreadWithBlock:^{
      if (in_parts) pump_parts(fd, client);
      else pump(fd, client, NO, !is_docker ? nil : ^(const char *b, size_t n) { if (atomic_exchange(starts, 0)) wait_for_ports(); });
      dispatch_semaphore_signal(back);
    }];
    pump(client, fd, YES, ^(const char *b, size_t n) {
      if (!counts) { counts = YES; busy++; }
      if (is_docker && is_start(b, n)) *starts = 1;
    });
    dispatch_semaphore_wait(back, DISPATCH_TIME_FOREVER);
    free(starts);
  }
  if (key) @synchronized(NSProcessInfo.processInfo) { [straight removeObject:key]; }
  if (fd >= 0) close(fd);
  close(client);
  if (counts) { last_ms = now_ms(); busy--; }
}

// Connects `client` to the door `port` inside, after sending `head`, and closes it in the end. When there's a `published` port, it tries to
// go there straight first.
static void join(int client, uint32_t port, const uint8_t *head, size_t n, BOOL is_work, uint16_t published) {
  if (is_work) busy++;
  NSData *first = [NSData dataWithBytes:head length:n];
  struct timeval never = {0};
  setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &never, sizeof never);
  [NSThread detachNewThreadWithBlock:^{
    @autoreleasepool {
      int fd = published ? go_straight(published, NO) : -1;
      BOOL is_straight = fd >= 0;
      if (!is_straight && (fd = door(port, 0)) >= 0 && put(fd, first.bytes, first.length)) { close(fd); fd = -1; }
      BOOL is_docker = port == 2375;
      carry(client, fd, is_straight, NO, is_work, is_docker, is_docker && is_start(first.bytes, first.length));
    }
  }];
}

// --- the way out, for containers that want something on the Mac ---

// A program at `port` on this Mac, whether it listens at 127.0.0.1 or ::1, or -1. Each call takes one of the Mac's own 16,384 ports for half
// a minute. After thousands of them within seconds, this waits until one is free again.
static int local_program(uint16_t port) {
  struct sockaddr_in four = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  struct sockaddr_in6 six = {.sin6_family = AF_INET6, .sin6_port = htons(port), .sin6_addr = in6addr_loopback};
  int64_t until = now_ms() + 8000;
  for (int i = 0; i < 2; i++) {
    int s = socket(i ? AF_INET6 : AF_INET, SOCK_STREAM, 0), on = 1;
    if (s < 0) return -1;
    fcntl(s, F_SETFD, FD_CLOEXEC);
    setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
    if (!(i ? connect(s, (struct sockaddr *)&six, sizeof six) : connect(s, (struct sockaddr *)&four, sizeof four))) return s;
    int e = errno;
    close(s);
    if (e == EADDRNOTAVAIL && now_ms() < until) { usleep(20000); i--; }
  }
  return -1;
}

// Linux says "PORT HERE\n": a container wants PORT on this Mac, and waits for a call at Linux's port HERE. When that doesn't come through, the
// two go on with this connection.
static void call_back(int asker) {
  char line[24] = {0};
  struct timeval limit = {.tv_sec = 5}, never = {0};
  setsockopt(asker, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  for (size_t i = 0; i < sizeof line - 1 && read(asker, line + i, 1) == 1 && line[i] != '\n'; i++);
  unsigned port = 0, here = 0;
  int s = sscanf(line, "%u %u", &port, &here) == 2 && port && port < 65536 && here >= 61000 && here < 65000 ? local_program((uint16_t)port) : -1;
  if (s < 0) { close(asker); return; }
  busy++;
  int fd = go_straight((uint16_t)here, YES);
  put(asker, fd < 0 ? "n" : "y", 1);
  setsockopt(asker, SOL_SOCKET, SO_RCVTIMEO, &never, sizeof never);
  if (fd >= 0) close(asker);
  carry(s, fd < 0 ? asker : fd, fd >= 0, fd < 0, YES, NO, NO);
}

// For a second or two after a start, macOS's own server for names doesn't answer Linux yet. Until it does, the questions come here, and go to
// what every program on the Mac asks, so a VPN and the like count as well. Only simple ones do: all others, and names that are looked for in
// the local network, get no answer and are asked again. So does what isn't found in time, or has too many answers.
struct answer { uint8_t b[512]; size_t n; uint16_t type; BOOL is_done, is_too_long; };

static void found(DNSServiceRef s, DNSServiceFlags flags, uint32_t at, DNSServiceErrorType e, const char *name, uint16_t type, uint16_t class, uint16_t n, const void *data, uint32_t ttl, void *to) {
  struct answer *a = to;
  if (!e && type == a->type && a->n + 12 + n > sizeof a->b) a->is_too_long = YES;
  else if (!e && type == a->type) {
    // The name is the one at 12, where the question has it.
    uint8_t head[12] = {0xc0, 12, type >> 8, (uint8_t)type, 0, 1, (uint8_t)(ttl >> 24), (uint8_t)(ttl >> 16), (uint8_t)(ttl >> 8), (uint8_t)ttl, n >> 8, (uint8_t)n};
    memcpy(a->b + a->n, head, sizeof head);
    memcpy(a->b + a->n + sizeof head, data, n);
    a->n += sizeof head + n;
    a->b[7]++;
  }
  // Another name for it comes first, if it has one, and what that one leads to later.
  if (e || type == a->type) a->is_done = !(flags & kDNSServiceFlagsMoreComing);
}

// Reads the question at `b`, writes its name to `name`, and returns where it ends, or 0 when it isn't for us.
static size_t question(const uint8_t *b, size_t n, char name[256]) {
  if (n < 17 || n > 512 || b[2] & 0xfe || b[4] || b[5] != 1) return 0;
  size_t at = 12, k = 0;
  while (at < n && b[at]) {
    size_t len = b[at++];
    if (len > 63 || at + len >= n || k + len + 2 > 256) return 0;
    for (; len; len--, at++) if (isalnum(b[at]) || b[at] == '-' || b[at] == '_') name[k++] = (char)b[at]; else return 0;
    name[k++] = '.';
  }
  name[k] = 0;
  if (!k || at + 5 > n || b[at + 3] || b[at + 4] != 1) return 0;
  const char *local[] = {"local.", "arpa."};
  for (int i = 0; i < 2; i++) if (k >= strlen(local[i]) && !strcasecmp(name + k - strlen(local[i]), local[i])) return 0;
  return at + 5;
}

static void name_asked(int asker) {
  struct answer a = {0};
  char name[256];
  struct timeval limit = {.tv_sec = 5};
  setsockopt(asker, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  ssize_t n = read(asker, a.b, sizeof a.b);
  DNSServiceRef s = NULL;
  if (n > 0 && (a.n = question(a.b, (size_t)n, name))) {
    a.type = (uint16_t)(a.b[a.n - 4] << 8 | a.b[a.n - 3]);
    // An answer, to a server that may ask others, and nothing after the question yet.
    a.b[2] |= 0x80; a.b[3] = 0x80;
    memset(a.b + 6, 0, 6);
    int64_t until = now_ms() + 5000;
    if (!DNSServiceQueryRecord(&s, kDNSServiceFlagsReturnIntermediates, 0, name, a.type, kDNSServiceClass_IN, found, &a)) {
      struct pollfd p = {.fd = DNSServiceRefSockFD(s), .events = POLLIN};
      while (!a.is_done && now_ms() < until && poll(&p, 1, (int)MAX(until - now_ms(), 0)) > 0 && !DNSServiceProcessResult(s)) {}
      DNSServiceRefDeallocate(s);
    }
    if (a.is_done && !a.is_too_long) put(asker, (char *)a.b, a.n);
  }
  close(asker);
}

@interface Ear : NSObject <VZVirtioSocketListenerDelegate>
@end
@implementation Ear
- (BOOL)listener:(VZVirtioSocketListener *)l shouldAcceptNewConnection:(VZVirtioSocketConnection *)c fromSocketDevice:(VZVirtioSocketDevice *)d {
  int fd = fcntl(c.fileDescriptor, F_DUPFD_CLOEXEC, 0), on = 1;
  if (fd < 0) return NO;
  setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
  BOOL is_name = c.destinationPort == 1028;
  [NSThread detachNewThreadWithBlock:^{ @autoreleasepool { if (is_name) name_asked(fd); else call_back(fd); } }];
  return YES;
}
@end

// Hears Linux from the start. The caller is on the virtual computer's queue.
static void listen_to_linux(void) {
  static Ear *ear;
  if (!ear) ear = [Ear new];
  VZVirtioSocketListener *l = [VZVirtioSocketListener new];
  l.delegate = ear;
  for (uint32_t port = 1027; port <= 1028; port++) [(VZVirtioSocketDevice *)vm.socketDevices.firstObject setSocketListener:l forPort:port];
}

// The same for one who comes in for Docker. It counts as work from the start when `is_work`, and otherwise as soon as `client` sends more.
void vm_join(int32_t client, uint32_t port, const uint8_t *head, size_t n, int32_t is_work) { join(client, port, head, n, is_work != 0, 0); }

int32_t vm_busy(void) { return busy; }
// How long ago the last work ended, in milliseconds.
int64_t vm_quiet_ms(void) { return now_ms() - last_ms; }

// --- the way in, for programs on the Mac ---

// A connection to the engine at `path`, or -1.
int32_t mac_visit(const char *path) {
  struct sockaddr_un at = {.sun_family = AF_UNIX};
  if (strlcpy(at.sun_path, path, sizeof at.sun_path) >= sizeof at.sun_path) return -1;
  int fd = socket(AF_UNIX, SOCK_STREAM, 0), on = 1;
  if (connect(fd, (struct sockaddr *)&at, sizeof at)) { close(fd); return -1; }
  struct timeval limit = {.tv_sec = 10};
  setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
  setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  return fd;
}

// Opens the socket at `path`, only for this user. Returns -1 when it can't.
int32_t mac_listen(const char *path) {
  signal(SIGPIPE, SIG_IGN);
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  last_ms = now_ms();
  struct sockaddr_un at = {.sun_family = AF_UNIX};
  if (strlcpy(at.sun_path, path, sizeof at.sun_path) >= sizeof at.sun_path) return -1;
  int fd = mac_visit(path);
  if (fd >= 0) { close(fd); return -2; } // another engine answers there
  unlink(path);
  fd = socket(AF_UNIX, SOCK_STREAM, 0);
  mode_t was = umask(0177);
  int bad = bind(fd, (struct sockaddr *)&at, sizeof at) || listen(fd, 128);
  umask(was);
  if (bad) { close(fd); return -1; }
  return fd;
}

// The next one who comes in, or -1 after `ms` milliseconds.
int32_t mac_accept(int32_t listener, int32_t ms) {
  struct pollfd p = {.fd = listener, .events = POLLIN};
  if (poll(&p, 1, ms) <= 0) return -1;
  int s = accept(listener, 0, 0);
  if (s < 0) return -1;
  int on = 1;
  struct timeval limit = {.tv_sec = 10};
  setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &on, sizeof on);
  setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
  fcntl(s, F_SETFD, FD_CLOEXEC);
  return s;
}

// Whether someone asked the engine to stop.
int32_t mac_asked(void) { return asked; }
void mac_ask(void) { asked = 1; }

// --- on its own ---

// Starts `program` with these arguments, apart from this one, so that it stays when this one goes. What it says ends up in the file `log`.
// Returns its number, or -1.
int32_t mac_spawn(const char *program, const char *folder, const char *mb, const char *seconds, const char *log) {
  struct stat old;
  if (!stat(log, &old) && old.st_size > 1 << 20) unlink(log);
  posix_spawn_file_actions_t files;
  posix_spawnattr_t how;
  posix_spawn_file_actions_init(&files);
  posix_spawn_file_actions_addopen(&files, 0, "/dev/null", O_RDONLY, 0);
  posix_spawn_file_actions_addopen(&files, 1, log, O_WRONLY | O_CREAT | O_APPEND, 0600);
  posix_spawn_file_actions_adddup2(&files, 1, 2);
  posix_spawnattr_init(&how);
  posix_spawnattr_setflags(&how, POSIX_SPAWN_SETSID | POSIX_SPAWN_CLOEXEC_DEFAULT);
  extern char **environ;
  char *args[] = {(char *)program, "run", (char *)folder, (char *)mb, (char *)seconds, 0};
  pid_t pid;
  int bad = posix_spawn(&pid, program, &files, &how, args, environ);
  posix_spawn_file_actions_destroy(&files);
  posix_spawnattr_destroy(&how);
  return bad ? -1 : pid;
}

// Whether the program that `mac_spawn` started has ended.
int32_t mac_ended(int32_t pid) { return waitpid(pid, 0, WNOHANG) != 0; }

// --- localhost ---

static NSMutableDictionary<NSString *, NSArray<dispatch_source_t> *> *open_ports;

// A socket on `port`, for this Mac only or for everyone, or -1 when another program has exactly the same.
static int bound(int family, int kind, uint16_t port, BOOL everyone) {
  int s = socket(family, kind, 0), on = 1;
  struct sockaddr_in at = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = htonl(everyone ? INADDR_ANY : INADDR_LOOPBACK)};
  struct sockaddr_in6 at6 = {.sin6_family = AF_INET6, .sin6_port = htons(port), .sin6_addr = everyone ? in6addr_any : in6addr_loopback};
  // Without this, a port couldn't be opened again for half a minute.
  setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &on, sizeof on);
  if (family == AF_INET6) setsockopt(s, IPPROTO_IPV6, IPV6_V6ONLY, &on, sizeof on);
  if (!(family == AF_INET ? bind(s, (struct sockaddr *)&at, sizeof at) : bind(s, (struct sockaddr *)&at6, sizeof at6))) return s;
  int e = errno;
  close(s);
  errno = e;
  return -1;
}

// Whether nobody has `port`, found out without bothering them. macOS would let this one take over a port from a program that opened it for
// everyone, so that has to be tried as well.
static BOOL is_free(int family, int kind, uint16_t port) {
  for (int everyone = port < 1024; everyone < 2; everyone++) {
    int s = bound(family, kind, port, everyone);
    if (s < 0) return NO;
    close(s);
  }
  return YES;
}

// Whether `a` is a program on this Mac. Unless a port is for everyone, only those may come in. macOS opens ports below 1024 to the whole
// network or not at all, so it takes a look at each one.
static BOOL is_local(const struct sockaddr_storage *a) {
  if (a->ss_family == AF_INET) return ntohl(((const struct sockaddr_in *)a)->sin_addr.s_addr) >> 24 == 127;
  const struct in6_addr *six = &((const struct sockaddr_in6 *)a)->sin6_addr;
  return IN6_IS_ADDR_LOOPBACK(six);
}

static dispatch_source_t open_one(int family, uint16_t port, BOOL everyone) {
  int s = bound(family, SOCK_STREAM, port, everyone || port < 1024);
  if (s < 0) return nil;
  if (listen(s, 128)) { int e = errno; close(s); errno = e; return nil; }
  fcntl(s, F_SETFD, FD_CLOEXEC);
  fcntl(s, F_SETFL, O_NONBLOCK);
  dispatch_source_t in = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)s, 0, dispatch_get_global_queue(0, 0));
  dispatch_source_set_event_handler(in, ^{
    int c;
    struct sockaddr_storage who;
    socklen_t size = sizeof who;
    while ((c = accept(s, (struct sockaddr *)&who, &size)) >= 0) {
      size = sizeof who;
      if (!everyone && !is_local(&who)) { close(c); continue; }
      int yes = 1;
      fcntl(c, F_SETFL, 0);
      fcntl(c, F_SETFD, FD_CLOEXEC);
      setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof yes);
      setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof yes);
      char line[16];
      int n = snprintf(line, sizeof line, "%d\n", port);
      join(c, 1026, (uint8_t *)line, (size_t)n, YES, port);
    }
  });
  dispatch_source_set_cancel_handler(in, ^{ close(s); });
  dispatch_resume(in);
  return in;
}

// The same for UDP, which has no connections: each one who sends something gets a socket of their own to Linux, until they've been quiet for a
// minute, or until 1,000 others came after them. There's only the straight way, since doors don't take UDP.
static dispatch_source_t open_udp(int family, uint16_t port, BOOL everyone) {
  int s = bound(family, SOCK_DGRAM, port, everyone || port < 1024), room = 1 << 20;
  if (s < 0) return nil;
  fcntl(s, F_SETFD, FD_CLOEXEC);
  fcntl(s, F_SETFL, O_NONBLOCK);
  setsockopt(s, SOL_SOCKET, SO_SNDBUF, &room, sizeof room);
  setsockopt(s, SOL_SOCKET, SO_RCVBUF, &room, sizeof room);
  dispatch_queue_t line = dispatch_queue_create("udp", DISPATCH_QUEUE_SERIAL);
  NSMutableDictionary<NSData *, dispatch_source_t> *ways = [NSMutableDictionary new];
  NSMutableDictionary<NSData *, NSNumber *> *used = [NSMutableDictionary new];
  NSMutableData *space = [NSMutableData dataWithLength:65536];
  void (^forget)(NSData *) = ^(NSData *key) {
    dispatch_source_cancel(ways[key]);
    [ways removeObjectForKey:key];
    [used removeObjectForKey:key];
  };
  dispatch_source_t in = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)s, 0, line);
  dispatch_source_set_event_handler(in, ^{
    struct sockaddr_storage who;
    socklen_t size = sizeof who;
    ssize_t n;
    while ((n = recvfrom(s, space.mutableBytes, space.length, 0, (struct sockaddr *)&who, &size)) >= 0) {
      NSData *key = [NSData dataWithBytes:&who length:size];
      size = sizeof who;
      if (!everyone && !is_local(&who)) continue;
      dispatch_source_t way = ways[key];
      if (!way) {
        struct sockaddr_in at = {.sin_family = AF_INET, .sin_port = htons(port), .sin_addr.s_addr = linux_ip};
        if (ways.count >= 1000) {
          // Many at once, so that this search is rare.
          NSArray *oldest = [used keysSortedByValueUsingSelector:@selector(compare:)];
          for (NSUInteger i = 0; i < 200; i++) forget(oldest[i]);
        }
        int out = at.sin_addr.s_addr ? socket(AF_INET, SOCK_DGRAM, 0) : -1, big = 1 << 20;
        if (out < 0) continue;
        fcntl(out, F_SETFD, FD_CLOEXEC);
        fcntl(out, F_SETFL, O_NONBLOCK);
        setsockopt(out, SOL_SOCKET, SO_SNDBUF, &big, sizeof big);
        setsockopt(out, SOL_SOCKET, SO_RCVBUF, &big, sizeof big);
        if (connect(out, (struct sockaddr *)&at, sizeof at)) { close(out); continue; }
        way = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)out, 0, line);
        dispatch_source_set_event_handler(way, ^{
          ssize_t m;
          while ((m = recv(out, space.mutableBytes, space.length, 0)) >= 0) {
            used[key] = @(now_ms());
            sendto(s, space.bytes, (size_t)m, 0, (const struct sockaddr *)key.bytes, (socklen_t)key.length);
          }
        });
        dispatch_source_set_cancel_handler(way, ^{ close(out); });
        dispatch_resume(way);
        ways[key] = way;
      }
      used[key] = @(now_ms());
      send((int)dispatch_source_get_handle(way), space.bytes, (size_t)n, 0);
    }
  });
  dispatch_source_t broom = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, line);
  dispatch_source_set_timer(broom, dispatch_time(DISPATCH_TIME_NOW, 0), 20 * NSEC_PER_SEC, NSEC_PER_SEC);
  dispatch_source_set_event_handler(broom, ^{
    for (NSData *key in ways.allKeys) if (now_ms() - used[key].longLongValue > 60000) forget(key);
  });
  dispatch_resume(broom);
  dispatch_source_set_cancel_handler(in, ^{
    dispatch_source_cancel(broom);
    for (dispatch_source_t way in ways.allValues) dispatch_source_cancel(way);
    [ways removeAllObjects];
    close(s);
  });
  dispatch_resume(in);
  return in;
}

static NSString *name_of(uint16_t port, int32_t is_udp) { return [NSString stringWithFormat:@"%d/%d", port, is_udp]; }

// Opens `port` at localhost, or for `everyone` on the network, and connects it to the same one inside. Returns 0, or the number of the error,
// such as EADDRINUSE.
int32_t mac_open(uint16_t port, int32_t is_udp, int32_t everyone) {
  int kind = is_udp ? SOCK_DGRAM : SOCK_STREAM;
  if (!is_free(AF_INET, kind, port) || !is_free(AF_INET6, kind, port)) return errno;
  dispatch_source_t four = is_udp ? open_udp(AF_INET, port, everyone) : open_one(AF_INET, port, everyone);
  if (!four) return errno;
  dispatch_source_t six = is_udp ? open_udp(AF_INET6, port, everyone) : open_one(AF_INET6, port, everyone);
  if (!open_ports) open_ports = [NSMutableDictionary new];
  open_ports[name_of(port, is_udp)] = six ? @[ four, six ] : @[ four ];
  return 0;
}

void mac_close(uint16_t port, int32_t is_udp) {
  for (dispatch_source_t s in open_ports[name_of(port, is_udp)]) dispatch_source_cancel(s);
  [open_ports removeObjectForKey:name_of(port, is_udp)];
}
