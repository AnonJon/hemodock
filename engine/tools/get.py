"""Downloads Alpine Linux and checks that it's genuine: python3 -I tools/get.py

 1. The smallest Alpine has to match its checksum, and to be signed by Alpine's release key.
 2. The keys inside it have to have signed the list of packages.
 3. The packages of the kernel, and of what's needed to build a module for it, have to match what that list says.
"""
import base64, hashlib, io, os, pathlib, re, subprocess, sys, tarfile, tempfile, urllib.request, zlib

SITE = "https://dl-cdn.alpinelinux.org/alpine/v3.25"
VERSION = "3.25.1"
# Natanael Copa, who signs Alpine's releases.
RELEASE_KEY = "0482D84022F52DF1C4E7CD43293ACD0907D9495A"
CACHE = pathlib.Path(__file__).resolve().parent.parent / "cache"


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hemodock-engine"}), timeout=60) as r:
        return r.read()


def parts(data):
    """The gzip streams that a package is made of, each packed and unpacked."""
    out = []
    while data:
        d = zlib.decompressobj(31)
        plain = d.decompress(data) + d.flush()
        out.append((data[: len(data) - len(d.unused_data)], plain))
        data = d.unused_data
    return out


def first_file(plain):
    t = tarfile.open(fileobj=io.BytesIO(plain), ignore_zeros=True)
    m = t.next()
    return m.name, t.extractfile(m).read()


def signed(data, keys):
    """The rest of `data`, after checking the signature at its start."""
    pieces = parts(data)
    name, signature = first_file(pieces[0][1])
    kind, key = re.fullmatch(r"\.SIGN\.(RSA|RSA256)\.([\w.@-]+)", name).groups()
    rest = data[len(pieces[0][0]):]
    # An index is signed as a whole, a package only as far as its second part, which has the checksum of the third.
    covered = rest if len(pieces) < 3 else pieces[1][0]
    with tempfile.TemporaryDirectory() as d:
        for n, b in (("key", keys[key]), ("sig", signature), ("data", covered)):
            pathlib.Path(d, n).write_bytes(b)
        subprocess.run(["openssl", "dgst", "-sha256" if kind == "RSA256" else "-sha1", "-verify", f"{d}/key", "-signature", f"{d}/sig", f"{d}/data"],
                       check=True, stdout=subprocess.DEVNULL)
    return pieces


def smallest(arch):
    """The smallest Alpine, after checking it."""
    name = f"alpine-minirootfs-{VERSION}-{arch}.tar.gz"
    base = f"{SITE}/releases/{arch}/{name}"
    root = get(base)
    want = get(base + ".sha256").decode().split()[0]
    assert hashlib.sha256(root).hexdigest() == want, "the checksum is wrong"
    with tempfile.TemporaryDirectory(dir="/tmp") as d:
        env = os.environ | {"GNUPGHOME": d}
        pathlib.Path(d, "key").write_bytes(get("https://alpinelinux.org/keys/ncopa.asc"))
        pathlib.Path(d, "sig").write_bytes(get(base + ".asc"))
        pathlib.Path(d, "root").write_bytes(root)
        subprocess.run(["gpg", "--batch", "-q", "--import", f"{d}/key"], env=env, check=True, capture_output=True)
        r = subprocess.run(["gpg", "--batch", "--status-fd", "1", "--verify", f"{d}/sig", f"{d}/root"], env=env, capture_output=True, text=True)
        subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True)
        assert r.returncode == 0 and re.search(rf"^\[GNUPG:\] VALIDSIG .*\b{RELEASE_KEY}\b", r.stdout, re.M), "the release isn't signed by Alpine\n" + r.stderr
    print("ok: Alpine", VERSION, "for", arch, "is signed by", RELEASE_KEY)
    return root


def main():
    CACHE.mkdir(exist_ok=True)
    if sys.argv[1:] == ["intel"]:  # only the tests need it
        return (CACHE / "minirootfs-x86_64.tar.gz").write_bytes(smallest("x86_64"))
    root = smallest("aarch64")
    t = tarfile.open(fileobj=io.BytesIO(root))
    keys = {os.path.basename(m.name): t.extractfile(m).read() for m in t if "/etc/apk/keys/" in "/" + m.name.lstrip("./") and m.isfile()}

    index = signed(get(f"{SITE}/main/aarch64/APKINDEX.tar.gz"), keys)
    text = b"".join(tarfile.open(fileobj=io.BytesIO(index[-1][1])).extractfile("APKINDEX").read().splitlines(True)).decode()
    print("ok: the list of packages is signed")
    (CACHE / "minirootfs.tar.gz").write_bytes(root)
    # The kernel comes last, because `make.sh` takes it as a sign that everything's there.
    for name in ("linux-virt-dev", "linux-virt"):
        entry = next(dict(l.split(":", 1) for l in e.splitlines()) for e in text.split("\n\n") if f"\nP:{name}\n" in "\n" + e)
        package = get(f"{SITE}/main/aarch64/{name}-{entry['V']}.apk")
        pieces = signed(package, keys)
        assert entry["C"] == "Q1" + base64.b64encode(hashlib.sha1(pieces[1][0]).digest()).decode(), f"{name} isn't the one in the list"
        _, info = first_file(pieces[1][1])
        datahash = re.search(rb"^datahash = (\w+)$", info, re.M).group(1).decode()
        assert hashlib.sha256(b"".join(p for p, _ in pieces[2:])).hexdigest() == datahash, f"{name} is damaged"
        (CACHE / f"{name}.apk").write_bytes(package)
        print(f"ok: {name} {entry['V']} is signed and whole, {len(package) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
