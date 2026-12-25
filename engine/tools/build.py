"""Makes the files that the virtual computer starts from: python3 -I tools/build.py [FOLDER] [VERSION OF ALPINE, SUCH AS v3.23, FOR DOCKER]"""
import gzip, pathlib, re, struct, sys, tarfile, zlib

HERE = pathlib.Path(__file__).resolve().parent.parent
CACHE, GUEST, OUT = HERE / "cache", HERE / "guest", pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "out"
# What it takes to find the disk.
EARLY = ["virtio_blk", "erofs", "overlay"]


class Pack:
    """A cpio archive, the form in which Linux gets its first files."""

    def __init__(self):
        self.files = {}

    def add(self, name, mode, data=b"", dev=(0, 0)):
        name = name.strip("/")
        for parent in reversed(pathlib.PurePosixPath(name).parents[:-1]):
            self.files.setdefault(str(parent), (0o040755, b"", (0, 0)))
        self.files[name] = (mode, data, dev)

    def write(self, path):
        out = bytearray()
        for i, (name, (mode, data, dev)) in enumerate([*self.files.items(), ("TRAILER!!!", (0, b"", (0, 0)))], 1):
            n = name.encode() + b"\0"
            out += b"070701" + "".join(f"{x:08x}" for x in (i, mode, 0, 0, 1, 0, len(data), 0, 0, *dev, len(n), 0)).encode() + n
            out += b"\0" * (-len(out) % 4) + data
            out += b"\0" * (-len(out) % 4)
        path.write_bytes(gzip.compress(bytes(out), 6, mtime=0))
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")


def base(only=None):
    p = Pack()
    for m in (t := tarfile.open(CACHE / "minirootfs.tar.gz")):
        name = m.name.strip("./")
        if not name or only and not re.match(only, name):
            continue
        if m.isdir():
            p.add(name, 0o040000 | m.mode)
        elif m.issym():
            p.add(name, 0o120777, m.linkname.encode())
        elif m.isfile() or m.islnk():
            p.add(name, 0o100000 | m.mode, t.extractfile(m).read())
    for d in ("dev", "proc", "sys", "mnt"):
        p.add(d, 0o040755)
    p.add("dev/console", 0o020600, dev=(5, 1))
    return p


OUT.mkdir(exist_ok=True)
apk = tarfile.open(CACHE / "linux-virt.apk", ignore_zeros=True)
files = {m.name: apk.extractfile(m).read() for m in apk if m.isfile() and m.name.startswith(("boot/vmlinuz", "lib/modules/"))}

# The kernel unpacks itself on other machines, but here it has to be unpacked already.
k = files["boot/vmlinuz-virt"]
assert k[4:8] == b"zimg" and k[24:28] == b"gzip"
at, size = struct.unpack("<II", k[8:16])
image = zlib.decompressobj(31).decompress(k[at:at + size])
assert image[56:60] == b"ARM\x64"
(OUT / "kernel").write_bytes(image)
print(f"kernel: {len(image) / 1e6:.1f} MB")

modules = {n: d for n, d in files.items() if n.startswith("lib/modules/")}
where = next(iter(modules)).split("/kernel")[0].split("/modules.")[0]

setup = base()
for n, d in modules.items():
    setup.add(n, 0o100644, d)
setup.add("init", 0o100755, (GUEST / "setup.sh").read_bytes())
if len(sys.argv) > 2:
    where_from = "etc/apk/repositories"
    setup.add(where_from, 0o100644, re.sub(rb"/v[\d.]+/", f"/{sys.argv[2]}/".encode(), setup.files[where_from][1]))
for f in ("engine.sh", "tidy.sh", "port.sh", "woke.sh", "runc.sh", "told.sh", "mac.c", "address.sh", "call.c"):
    setup.add(f, 0o100755, (GUEST / f).read_bytes())
setup.add("linux-virt-dev.apk", 0o100644, (CACHE / "linux-virt-dev.apk").read_bytes())
setup.write(OUT / "setup.img")

dep = {}
for line in modules[f"{where}/modules.dep"].decode().splitlines():
    a, b = line.split(":")
    dep[re.sub(r"\.ko.*", "", a.split("/")[-1]).replace("-", "_")] = [a, *b.split()]
start = base(r"(bin/(busybox|sh|mount|sleep)$|sbin/(modprobe|switch_root|poweroff)$|lib/ld-musl|lib/libc\.musl|usr$|usr/s?bin$|bin$|sbin$|lib$)")
for f in sorted({f for m in EARLY for f in dep[m]}):
    start.add(f"{where}/{f}", 0o100644, modules[f"{where}/{f}"])
for f in ("dep", "alias", "symbols", "softdep", "builtin"):
    start.add(f"{where}/modules.{f}", 0o100644, modules[f"{where}/modules.{f}"])
start.add("init", 0o100755, (GUEST / "init.sh").read_bytes())
start.write(OUT / "start.img")
