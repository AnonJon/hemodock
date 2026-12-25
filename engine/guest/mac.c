// What Linux can't know by itself about the Mac's folders. Built for exactly the kernel that it runs in, by `setup.sh`.
//
// 1. When something changes on the Mac, nobody here is told. The Mac says it to /dev/mac, a line for each file, and whoever watches that
//    file or its folder hears of it as if it had happened here. A line is a letter and a path: `n` when a name came or went, `m` when what's
//    in the file changed, and `a` when only something about it did. `s` is about a folder in which names may be gone, and `h` hides one,
//    see below.
// 2. The Mac says that every file belongs to whoever asks. Linux remembers that for a second, and tells it to everyone else too, so that
//    a database can't use the folder that root just made for it. Here everyone counts as the owner, which is what the Mac would
//    say. The Mac itself still decides what this user can do there.
// 3. Many programs save a file by putting a new one in its place. Linux goes on looking for the old one for up to a second, and says that
//    there's no such file. Here it's told that what it knew is out of date, and then it looks again by itself.
// 4. Since macOS 27, a faster way to the Mac than Apple's own, see further down.
#include <linux/cred.h>
#include <linux/dcache.h>
#include <linux/delay.h>
#include <linux/fcntl.h>
#include <linux/fsnotify.h>
#include <linux/fuse.h>
#include <linux/kprobes.h>
#include <linux/miscdevice.h>
#include <linux/module.h>
#include <linux/namei.h>
#include <linux/uaccess.h>
#include <linux/virtio.h>
#include <linux/virtio_config.h>
#include <linux/virtio_fs.h>
#include <linux/virtio_ids.h>
#include <linux/virtio_ring.h>

// The engine's own folder on the Mac, with this Linux's whole disk in it. Nobody here may open it, not even root. It's known by what it is and
// not by its name, because on the Mac a name can be written in several ways, and folders above it can be renamed.
static struct inode *hidden;

// See the end for these.
struct shared { // as in `folders.h` on the Mac
	u32 bell, _[31];
	u32 asleep, __[31];
	u32 waits[65];
	u32 queues;
	u32 watched, ___;
	u64 watch[32];
	struct { u64 parts, asked, answered; u32 size, _; } queue[65];
};
enum { ROOM = 1024, WAKERS = 16, PATIENCE = 500000 /* ns */, BIG = 64 /* pieces */ };

static struct shared *shared;
static struct virtqueue *knocks, *wakes, *rings[65];
static struct virtio_device *made;

static bool is_mac(struct super_block *sb) { return !strcmp(sb->s_type->name, "virtiofs"); }

static void tell(char what, char *at);
// Something may be gone from the folder `at`, and the Mac doesn't know what. So all that Linux knows in there is looked at.
static void tell_gone(char *at) {
	struct path dir;
	struct dentry *d, **all;
	char *path;
	size_t n = 0, i = 0;

	if (kern_path(at, LOOKUP_DIRECTORY, &dir)) return;
	path = kmalloc(PATH_MAX, GFP_KERNEL);
	if (!path || !is_mac(dir.dentry->d_sb)) goto out;
	spin_lock(&dir.dentry->d_lock);
	hlist_for_each_entry(d, &dir.dentry->d_children, d_sib) n++;
	spin_unlock(&dir.dentry->d_lock);
	all = kvmalloc_array(n + 1, sizeof *all, GFP_KERNEL);
	if (!all) goto out;
	spin_lock(&dir.dentry->d_lock);
	hlist_for_each_entry(d, &dir.dentry->d_children, d_sib) if (i < n && d_is_positive(d)) all[i++] = dget(d);
	spin_unlock(&dir.dentry->d_lock);
	while (i) {
		d = all[--i];
		if (!d_unhashed(d) && !d->d_op->d_revalidate(d_inode(dir.dentry), &d->d_name, d, LOOKUP_REVAL) && snprintf(path, PATH_MAX, "%s/%pd", at, d) < PATH_MAX) tell('n', path);
		dput(d);
	}
	kvfree(all);
out:
	kfree(path);
	path_put(&dir);
}

static void tell(char what, char *at) {
	char *slash = strrchr(at, '/');
	struct path dir, own;
	struct inode *d, *was = NULL, *is = NULL;
	struct dentry *known, *now = NULL;
	struct qstr name;

	if (!slash || slash == at || !slash[1]) return;
	// Only said once, by `engine.sh` and before Docker starts.
	if (what == 'h') {
		if (hidden || kern_path(at, LOOKUP_DIRECTORY, &own)) return;
		if (is_mac(own.dentry->d_sb)) hidden = igrab(d_inode(own.dentry));
		path_put(&own);
		return;
	}
	if (what == 's') { tell_gone(at); return; }
	*slash = 0;
	if (kern_path(at, LOOKUP_DIRECTORY, &dir)) return;
	*slash = '/';
	d = d_inode(dir.dentry);
	name = (struct qstr)QSTR_INIT(slash + 1, strlen(slash + 1));
	if (!is_mac(dir.dentry->d_sb)) goto out;
	// What Linux knew about it until now.
	known = try_lookup_noperm(&name, dir.dentry);
	if (IS_ERR(known)) known = NULL;
	if (known && d_is_positive(known)) was = igrab(d_inode(known));
	// Linux doesn't know it and nobody watches, which is so for almost everything.
	if (!was && !READ_ONCE(d->i_fsnotify_mask)) goto out;
	// Asks the Mac anew, so that everyone finds the new size and time from now on, and not what Linux remembers.
	if (known && !known->d_op->d_revalidate(d, &name, known, LOOKUP_REVAL)) d_invalidate(known);
	now = lookup_noperm_unlocked(&name, dir.dentry);
	if (IS_ERR(now)) { now = NULL; goto out; }
	is = d_inode(now);
	// Linux may have forgotten a name that's gone now, or seen a new one already. Hearing of it once too often does no harm, but missing it would.
	if (what == 'n' || (was && was != is)) {
		u32 dir_too = (is ? S_ISDIR(is->i_mode) : was && S_ISDIR(was->i_mode)) ? FS_ISDIR : 0;

		if (was && was != is) fsnotify_inode(was, FS_DELETE_SELF);
		if (is) fsnotify_name(FS_CREATE | dir_too, is, FSNOTIFY_EVENT_INODE, d, &name, 0);
		else fsnotify_name(FS_DELETE | dir_too, was, was ? FSNOTIFY_EVENT_INODE : FSNOTIFY_EVENT_NONE, d, &name, 0);
	}
	if (is && what == 'a') {
		fsnotify_dentry(now, FS_ATTRIB);
	} else if (is && S_ISREG(is->i_mode)) {
		fsnotify_dentry(now, FS_MODIFY);
		fsnotify_dentry(now, FS_CLOSE_WRITE);
	}
out:
	dput(now);
	dput(known);
	iput(was);
	path_put(&dir);
}

static ssize_t told(struct file *f, const char __user *from, size_t n, loff_t *pos) {
	char *line;

	// Some programs send the end of a line by itself.
	if (n < 3) return n;
	if (n > PATH_MAX) return -EINVAL;
	line = memdup_user_nul(from, n);
	if (IS_ERR(line)) return PTR_ERR(line);
	if (line[n - 1] == '\n') line[n - 1] = 0;
	tell(line[0], line + 1);
	kfree(line);
	return n;
}

static const struct file_operations ops = {.owner = THIS_MODULE, .write = told};
static struct miscdevice door = {.minor = MISC_DYNAMIC_MINOR, .name = "mac", .fops = &ops, .mode = 0200};

static void own(struct inode *i) {
	if (!uid_eq(i->i_uid, current_fsuid())) i->i_uid = current_fsuid();
	if (!gid_eq(i->i_gid, current_fsgid())) i->i_gid = current_fsgid();
}
// fuse_getattr(idmap, path, stat, request_mask, flags)
static int who_asks(struct kretprobe_instance *k, struct pt_regs *r) {
	struct inode *i = d_inode(((const struct path *)r->regs[1])->dentry);

	if (!is_mac(i->i_sb)) return 1;
	if (!uid_eq(i->i_uid, current_fsuid())) r->regs[4] |= AT_STATX_FORCE_SYNC;
	return 0;
}
// fuse_setattr(idmap, dentry, what)
static int who_changes(struct kretprobe_instance *k, struct pt_regs *r) {
	struct inode *i = d_inode((struct dentry *)r->regs[1]);

	if (!is_mac(i->i_sb)) return 1;
	own(i);
	return 0;
}
// fuse_permission(idmap, inode, what). Says no to what's hidden, and yes to what the owner may do. Otherwise Linux finds out by itself.
static int who_may(struct kprobe *p, struct pt_regs *r) {
	struct inode *i = (struct inode *)r->regs[1];

	if (!is_mac(i->i_sb)) return 0;
	if (i == hidden) {
		r->regs[0] = -EACCES;
	} else if ((int)r->regs[2] & ~(i->i_mode >> 6) & (MAY_READ | MAY_WRITE | MAY_EXEC)) {
		own(i);
		return 0;
	} else {
		// The owner may do this, and here that's everyone. Whose it is doesn't matter then, so two users at once can't get in each other's way.
		r->regs[0] = 0;
	}
	r->pc = r->regs[30];
	return 1;
}
// fuse_open(inode, file)
static int who_opens(struct kretprobe_instance *k, struct pt_regs *r) { return !is_mac(((struct inode *)r->regs[0])->i_sb); }

static int look_again(struct kretprobe_instance *k, struct pt_regs *r) {
	if ((int)r->regs[0] == -ENOENT) r->regs[0] = -ESTALE;
	return 0;
}
// How many can be at it at the same time. If there are more, they get what Linux would have said without this.
static struct kretprobe asks = {.kp.symbol_name = "fuse_getattr", .entry_handler = who_asks, .handler = look_again, .maxactive = 512};
static struct kretprobe changes = {.kp.symbol_name = "fuse_setattr", .entry_handler = who_changes, .handler = look_again, .maxactive = 512};
static struct kretprobe opens = {.kp.symbol_name = "fuse_open", .entry_handler = who_opens, .handler = look_again, .maxactive = 512};
static struct kprobe may = {.symbol_name = "fuse_permission", .pre_handler = who_may};
// cap_inode_need_killpriv(dentry). Whoever writes to a program takes its special rights away. `folders.c` does that, so there's no need to ask first.
static int who_writes(struct kprobe *p, struct pt_regs *r) {
	if (!made || !is_mac(((struct dentry *)r->regs[0])->d_sb)) return 0;
	r->regs[0] = 0;
	r->pc = r->regs[30];
	return 1;
}
// fsnotify_add_mark_locked(mark, what, kind of what, flags). A program begins to watch something, and the Mac should be quick to tell of it.
static int who_watches(struct kprobe *p, struct pt_regs *r) {
	struct inode *i = (struct inode *)r->regs[1];
	u32 n;

	if (!made || r->regs[2] != FSNOTIFY_OBJ_TYPE_INODE || !is_mac(i->i_sb)) return 0;
	n = atomic_inc_return((atomic_t *)&shared->watched);
	WRITE_ONCE(shared->watch[(n - 1) % ARRAY_SIZE(shared->watch)], i->i_ino);
	smp_mb();
	virtqueue_notify(knocks);
	return 0;
}
static struct kprobe watches = {.symbol_name = "fsnotify_add_mark_locked", .pre_handler = who_watches};
static struct kprobe writes = {.symbol_name = "cap_inode_need_killpriv", .pre_handler = who_writes};
static struct kretprobe *all[] = {&asks, &changes, &opens};

// --- the fast way to the Mac ---
//
// Linux's own "virtiofs" talks to a device through rings in memory. Here is such a device, which only exists in Linux: another thread on the Mac
// reads the same rings, see `folders.c` there. Whoever asks for something waits for the answer without going to sleep, because that takes a few
// microseconds and waking up takes a hundred. A real device, `real`, is there for the rest: to find each other, and to wake whoever does sleep.

static struct vring_avail *asked[65];
static struct vring_used *answered[65];
static int n_rings;
static u8 made_status;
static __le32 *waker; // the rest of that page: `real` puts something in here to wake Linux
static DEFINE_SPINLOCK(wakes_lock);

static u16 count_of(__virtio16 *n) { return le16_to_cpu((__force __le16)smp_load_acquire(n)); }

// From now on the Mac wakes this Linux up when there's an answer in the queue. There may have been one just before.
static void sleep_at(int q) {
	if (count_of(&asked[q]->idx) != count_of(&answered[q]->idx)) {
		WRITE_ONCE(shared->waits[q], 1);
		smp_mb();
	}
	vring_interrupt(0, rings[q]);
}
// Whether Linux reads ahead, and nobody waits yet. The question may have been answered and thrown away just now, so nothing here is certain.
static bool no_hurry(int q, u16 mine) {
	struct vring_desc *d = phys_to_virt(shared->queue[q].parts), p;
	struct fuse_in_header h;

	d += le16_to_cpu((__force __le16)READ_ONCE(asked[q]->ring[(u16)(mine - 1) % ROOM])) % ROOM;
	if (copy_from_kernel_nofault(&p, d, sizeof p) || !(p.flags & cpu_to_le16(VRING_DESC_F_INDIRECT)) || le32_to_cpu(p.len) < BIG * sizeof p) return false;
	if (copy_from_kernel_nofault(&p, phys_to_virt(le64_to_cpu(p.addr)), sizeof p)) return false;
	return !copy_from_kernel_nofault(&h, phys_to_virt(le64_to_cpu(p.addr)), sizeof h) && h.opcode == FUSE_READ;
}
// Someone has put a question into the queue, and is about to wait for the answer.
static bool ask_mac(struct virtqueue *vq) {
	int q = vq->index;
	u16 mine = count_of(&asked[q]->idx), seen = count_of(&answered[q]->idx), now;
	u64 end = 0;
	int i = 0;

	atomic_inc((atomic_t *)&shared->bell);
	smp_mb();
	if (READ_ONCE(shared->asleep)) virtqueue_notify(knocks);
	vring_interrupt(0, vq);
	if (no_hurry(q, mine)) {
		sleep_at(q);
		return true;
	}
	for (;;) {
		now = count_of(&answered[q]->idx);
		if (now != seen) vring_interrupt(0, vq);
		seen = now;
		if ((s16)(now - mine) >= 0) return true;
		if (!(++i & 63)) {
			if (!end) end = ktime_get_ns() + PATIENCE;
			else if (ktime_get_ns() > end) break;
			// Others have something to do as well.
			if (need_resched()) break;
		}
		cpu_relax();
	}
	sleep_at(q);
	return true;
}
static void woken(struct virtqueue *vq) {
	struct scatterlist s;
	unsigned long flags;
	unsigned int n;
	void *b;
	int q;

	spin_lock_irqsave(&wakes_lock, flags);
	while ((b = virtqueue_get_buf(vq, &n))) {
		sg_init_one(&s, b, sizeof *waker);
		virtqueue_add_inbuf(vq, &s, 1, b, GFP_ATOMIC);
	}
	virtqueue_kick(vq);
	spin_unlock_irqrestore(&wakes_lock, flags);
	for (q = 0; q < READ_ONCE(n_rings); q++) sleep_at(q);
}

static void made_del_vqs(struct virtio_device *d) {
	struct virtqueue *vq, *next;

	WRITE_ONCE(n_rings, 0);
	list_for_each_entry_safe(vq, next, &d->vqs, list) vring_del_virtqueue(vq);
}
static int made_find_vqs(struct virtio_device *d, unsigned int n, struct virtqueue *vqs[], struct virtqueue_info info[], struct irq_affinity *_) {
	u64 *say;
	struct scatterlist to, from, *both[] = {&to, &from};
	unsigned long end = jiffies + 10 * HZ;
	unsigned int q, size;
	int e = -EIO;

	if (n > ARRAY_SIZE(rings)) return -EINVAL;
	// The Mac only gets to know the rings once.
	if (shared->queues) return -EBUSY;
	for (q = 0; q < n; q++) {
		vqs[q] = rings[q] = vring_create_virtqueue(q, ROOM, SMP_CACHE_BYTES, d, true, false, info[q].ctx, ask_mac, info[q].callback, info[q].name);
		if (!vqs[q]) { made_del_vqs(d); return -ENOMEM; }
		asked[q] = phys_to_virt(virtqueue_get_avail_addr(vqs[q]));
		answered[q] = phys_to_virt(virtqueue_get_used_addr(vqs[q]));
		shared->queue[q].parts = virtqueue_get_desc_addr(vqs[q]);
		shared->queue[q].asked = virtqueue_get_avail_addr(vqs[q]);
		shared->queue[q].answered = virtqueue_get_used_addr(vqs[q]);
		shared->queue[q].size = virtqueue_get_vring_size(vqs[q]);
	}
	shared->queues = n;
	say = kzalloc(sizeof *say, GFP_KERNEL);
	if (!say) { made_del_vqs(d); return -ENOMEM; }
	*say = virt_to_phys(shared);
	sg_init_one(&to, say, sizeof *say);
	sg_init_one(&from, waker, sizeof *waker);
	if (!virtqueue_add_sgs(knocks, both, 1, 1, say, GFP_KERNEL)) {
		virtqueue_kick(knocks);
		while (!virtqueue_get_buf(knocks, &size) && time_before(jiffies, end)) usleep_range(20, 50);
		if (*waker == cpu_to_le32(1)) e = 0;
	}
	kfree(say);
	if (e) made_del_vqs(d);
	else WRITE_ONCE(n_rings, n);
	return e;
}
static void made_get(struct virtio_device *d, unsigned int at, void *to, unsigned int n) {
	struct virtio_fs_config c = {.tag = "mac", .num_request_queues = cpu_to_le32(min(num_online_cpus(), 64u))};

	if (at + n <= sizeof c) memcpy(to, (char *)&c + at, n);
}
static u8 made_get_status(struct virtio_device *d) { return made_status; }
static void made_set_status(struct virtio_device *d, u8 s) { made_status = s; }
static void made_reset(struct virtio_device *d) { made_status = 0; }
static u64 made_features(struct virtio_device *d) { return BIT_ULL(VIRTIO_F_VERSION_1) | BIT_ULL(VIRTIO_RING_F_INDIRECT_DESC); }
static int made_finalize(struct virtio_device *d) { vring_transport_features(d); return 0; }
static const char *made_name(struct virtio_device *d) { return "mac"; }
static const struct virtio_config_ops made_ops = {
	.get = made_get, .get_status = made_get_status, .set_status = made_set_status, .reset = made_reset, .find_vqs = made_find_vqs, .del_vqs = made_del_vqs,
	.get_features = made_features, .finalize_features = made_finalize, .bus_name = made_name,
};
static void made_gone(struct device *d) { kfree(dev_to_virtio(d)); }

static int real_found(struct virtio_device *d) {
	struct virtqueue *vqs[2];
	struct virtqueue_info info[] = {{"knocks"}, {"wakes", woken}};
	int i, e = made ? -EBUSY : virtio_find_vqs(d, 2, vqs, info, NULL);
	struct scatterlist s;

	if (e) return e;
	knocks = vqs[0];
	wakes = vqs[1];
	e = -ENOMEM;
	shared = (void *)get_zeroed_page(GFP_KERNEL);
	made = kzalloc(sizeof *made, GFP_KERNEL);
	if (!shared || !made) goto bad;
	waker = (void *)(shared + 1);
	virtio_device_ready(d);
	for (i = 1; i <= WAKERS; i++) {
		sg_init_one(&s, waker + i, sizeof *waker);
		virtqueue_add_inbuf(wakes, &s, 1, waker + i, GFP_KERNEL);
	}
	virtqueue_kick(wakes);
	made->dev.parent = &d->dev;
	made->dev.release = made_gone;
	made->id.device = VIRTIO_ID_FS;
	made->id.vendor = d->id.vendor;
	made->config = &made_ops;
	e = register_virtio_device(made);
	if (!e) return 0;
	put_device(&made->dev);
	made = NULL;
bad:
	virtio_reset_device(d);
	d->config->del_vqs(d);
	kfree(made);
	made = NULL;
	free_page((unsigned long)shared);
	return e;
}
// It's there as long as Linux runs, and so is this module then.
static void real_gone(struct virtio_device *d) { virtio_break_device(d); }
static const struct virtio_device_id real_ids[] = {{63, VIRTIO_DEV_ANY_ID}, {0}};
static struct virtio_driver real = {.driver.name = "mac", .id_table = real_ids, .probe = real_found, .remove = real_gone, .driver.suppress_bind_attrs = true};

static int __init start(void) {
	int e = register_kretprobes(all, ARRAY_SIZE(all));

	if (e) return e;
	e = register_kprobe(&may);
	if (e) goto no_may;
	e = register_kprobe(&writes);
	if (e) goto no_writes;
	e = register_kprobe(&watches);
	if (e) goto no_watches;
	e = misc_register(&door);
	if (e) goto no_door;
	// Older versions of macOS don't have the device. Then "mac" is Apple's own way to share folders.
	e = register_virtio_driver(&real);
	if (!e) return 0;
	misc_deregister(&door);
no_door:
	unregister_kprobe(&watches);
no_watches:
	unregister_kprobe(&writes);
no_writes:
	unregister_kprobe(&may);
no_may:
	unregister_kretprobes(all, ARRAY_SIZE(all));
	return e;
}
module_init(start);
MODULE_DESCRIPTION("What Linux can't know by itself about the Mac's folders");
MODULE_LICENSE("GPL");
