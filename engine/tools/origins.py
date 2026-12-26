"""Notes where the source code of every program in Linux is, while Alpine's list still has it: python3 -I tools/origins.py

Reads out/packages.txt and the smallest Alpine in cache, and writes out/origins.txt with a line per source package:

    NAME FOLDER COMMIT LICENCE

FOLDER and COMMIT say where Alpine's own recipe for it is in https://gitlab.alpinelinux.org/alpine/aports. `mac/sources.py` gets them from there.
"""
import importlib.util, io, pathlib, re, tarfile

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("get", HERE / "get.py")
get = importlib.util.module_from_spec(spec); spec.loader.exec_module(get)
OUT = HERE.parent / "out"
# These come straight from the smallest Alpine, into start.img.
START = ("busybox", "musl")


def entries(text):
    for e in text.split("\n\n"):
        f = dict(l.split(":", 1) for l in e.splitlines() if l[1:2] == ":")
        if "P" in f:
            yield f


def main():
    t = tarfile.open(get.CACHE / "minirootfs.tar.gz")
    files = {m.name.lstrip("./"): t.extractfile(m).read() for m in t if m.isfile() and ("etc/apk/keys/" in m.name or m.name.endswith("apk/db/installed"))}
    keys = {n.split("/")[-1]: b for n, b in files.items() if "/keys/" in n}
    listed = {}
    for folder in ("main", "community"):
        index = get.signed(get.get(f"{get.SITE}/{folder}/aarch64/APKINDEX.tar.gz"), keys)
        for f in entries(tarfile.open(fileobj=io.BytesIO(index[-1][1])).extractfile("APKINDEX").read().decode()):
            listed[f"{f['P']}-{f['V']}"] = (f["o"], folder, f["c"])
    lines = {}
    for l in (OUT / "packages.txt").read_text().splitlines():
        name, licence = l.split()[0], re.search(r"\((.*)\)", l).group(1)
        assert name in listed, f"Alpine has a newer {name} by now. Build the engine again."
        lines.setdefault(listed[name], set()).add(licence)
    for f in entries(next(b for n, b in files.items() if n.endswith("installed")).decode()):
        if f["o"] in START:
            lines.setdefault((f["o"], "main", f["c"]), set()).add(f["L"])
    (OUT / "origins.txt").write_text("".join(f"{' '.join(k)} {' AND '.join(sorted(v))}\n" for k, v in sorted(lines.items())))
    print(f"ok: {len(lines)} source packages")


main()
