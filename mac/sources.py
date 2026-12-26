#!/usr/bin/env python3
"""Gets the source code and the licences of everything in the app that others wrote: python3 -I mac/sources.py ENGINE FOLDER

ENGINE is where engine/tools/make.sh left the engine, with its origins.txt. Leaves in FOLDER:

    licenses/      a file for each program with its licences and notices, which goes into the app
    sources.tar    the source code of the programs in Linux and of the docker tools, which goes next to the app when it's published. Several
                   are under the GPL, which asks for that.

Alpine's recipe for each program comes from Alpine's own Git, at the commit that the signed list of packages names, and has the checksums of
the rest, which comes from Alpine's collection of source code. Nothing that's downloaded is run. It's kept in mac/cache/sources.
"""
import concurrent.futures, hashlib, io, pathlib, re, shutil, sys, tarfile, urllib.error, urllib.parse, urllib.request, zipfile

HERE = pathlib.Path(__file__).resolve().parent
CACHE = HERE / "cache/sources"
RELEASE = "v3.25"
BLOOD = "0.0.19"
# The versions in mac/docker.sh.
TOOLS = dict(re.findall(r"^(docker|compose|buildx)=([\d.]+)$", (HERE / "docker.sh").read_text(), re.M))
GITHUB = {"docker": ("docker/cli", TOOLS["docker"]), "compose": ("docker/compose", TOOLS["compose"]), "buildx": ("docker/buildx", TOOLS["buildx"])}
# Compose doesn't bring the code of others along. Most of it is in the other two as well, and this is where the rest is.
ELSEWHERE = {"go.uber.org/mock": "uber-go/mock", "gopkg.in/ini.v1": "go-ini/ini"}
# Alpine wrote these itself and put no licence next to them, so they get the text of the one they name.
BARE = {"alpine-baselayout": "busybox", "ca-certificates": "libpathrs"}
NAME = re.compile(r"(un)?(licen[cs]es?|copying|copyright|notice|patents)[^/]*", re.I)


def get(url, name, sha512=None):
    """The file at `url`, kept as `name`."""
    kept = CACHE / name
    if not kept.exists():
        kept.parent.mkdir(parents=True, exist_ok=True)
        assert url.startswith("https://")
        for turn in range(3):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hemodock-sources"}), timeout=60) as r, open(f"{kept}.new", "wb") as f:
                    shutil.copyfileobj(r, f)
                break
            except urllib.error.HTTPError as e:
                sys.exit(f"{url} says {e.code}.")
            except OSError:
                if turn == 2:
                    raise
        pathlib.Path(f"{kept}.new").rename(kept)
    if sha512:
        with open(kept, "rb") as f:
            if hashlib.file_digest(f, "sha512").hexdigest() != sha512:
                kept.unlink()
                sys.exit(f"{url} isn't the one that it should be.")
    return kept


def of_alpine(name, folder, commit):
    """Alpine's recipe for a program, its patches, and the code that they're for."""
    path = f"{folder}/{name}"
    recipe = get(f"https://gitlab.alpinelinux.org/alpine/aports/-/archive/{commit}/aports.tar.gz?path={path}", f"{name}-{commit[:12]}/recipe.tar.gz")
    with tarfile.open(recipe) as t:
        files = {m.name.split(f"/{path}/", 1)[1]: t.extractfile(m).read() for m in t if m.isfile() and f"/{path}/" in m.name}
    all_ = [recipe]
    for block in re.findall(r'^sha512sums="(.*?)"', files["APKBUILD"].decode(), re.M | re.S):
        for want, file in re.findall(r"^\s*([0-9a-f]{128})\s+(\S+)\s*$", block, re.M):
            assert "/" not in file, file
            if file in files:
                assert hashlib.sha512(files[file]).hexdigest() == want, f"{name}: {file} isn't the one in the recipe"
            else:
                all_.append(get(f"https://distfiles.alpinelinux.org/distfiles/{RELEASE}/{urllib.parse.quote(file)}", f"{name}-{commit[:12]}/{file}", want))
    return all_


def of_github(repo, tag, name):
    return get(f"https://github.com/{repo}/archive/{tag}.tar.gz", name)


def parts(program):
    """The Go modules in a program, which Go itself notes in there."""
    found = re.findall(rb"\n(?:dep|=>)\t([\w./~-]+)\t(v[\w.+-]+)", program.read_bytes())
    assert found, program
    return {(a.decode(), b.decode()) for a, b in found}


def licences(archive):
    """The path and the text of every licence in an archive: its own, and those of the code of others that's in there."""
    def fits(path):
        folders, _, file = path.partition("/")[2].rpartition("/")
        return NAME.fullmatch(file) and not file.endswith((".go", ".c", ".h", ".py", ".rs", ".sh", ".in", ".am")) and (not folders or re.match(r"(.*/)?vendor/|third.party/", folders)) or re.match(r"(LICENSES|Documentation/licenses|LICENSES/\w+)/[^/]+$", path.partition("/")[2])

    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            return [(n, z.read(n)) for n in z.namelist() if not n.endswith("/") and fits(n)]
    try:
        with tarfile.open(archive) as t:
            return [(m.name, t.extractfile(m).read()) for m in t if m.isfile() and fits(m.name)]
    except tarfile.ReadError:
        return []  # a patch


def all_licences(archives):
    return [l for a in archives for l in licences(a)]


def write(folder, name, found, about):
    """All of a program's licences in one file. The same text is only there once, with the names of all that have it."""
    texts = {}
    for path, text in found:
        texts.setdefault(text.decode("utf-8", "replace").strip().replace("\r\n", "\n"), []).append(path.partition("/")[2] or path)
    assert texts, f"{name} has no licence"
    line = "=" * 100
    (folder / f"{name}.txt").write_text(about + "\n" + "".join(f"\n{line}\n" + "\n".join(sorted(set(p))) + f"\n{line}\n\n{t}\n" for t, p in texts.items()))


def main():
    engine, out = map(pathlib.Path, sys.argv[1:])
    origins = [l.split(" ", 3) for l in (engine / "origins.txt").read_text().splitlines()]
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        linux = [(o, pool.submit(of_alpine, *o[:3])) for o in origins]
        tools = {n: pool.submit(of_github, repo, f"refs/tags/v{v}", f"tools/{n}-{v}.tar.gz") for n, (repo, v) in GITHUB.items()}
        blood = {n: pool.submit(get, f"https://raw.githubusercontent.com/anomalyco/blood/v{BLOOD}/{n}", f"blood-{BLOOD}/{n}") for n in ("LICENSE", "THIRD-PARTY-NOTICES.md", "UNICODE-LICENSE.txt")}
        linux = [(o, f.result()) for o, f in linux]
        tools = {n: f.result() for n, f in tools.items()}
        blood = {n: f.result() for n, f in blood.items()}
        # What compose has in it that neither of the others brings along.
        there = {re.sub(r"^.*?/vendor/|/[^/]*$", "", p) for n in ("docker", "buildx") for p, _ in licences(tools[n]) if "/vendor/" in p}
        more = []
        for module, version in sorted(parts(HERE / f"cache/compose-{TOOLS['compose']}")):
            if any(t == module or t.startswith(module + "/") or module.startswith(t + "/") for t in there):
                continue
            path = ELSEWHERE.get(module, module.removeprefix("github.com/")).split("/")
            assert module in ELSEWHERE or module.startswith("github.com/"), f"Where is {module}?"
            sub = "/".join(p for p in path[2:] if not re.fullmatch(r"v\d+", p))
            commit = re.search(r"[-.]\d{14}-([0-9a-f]{12})$", version)
            tag = commit.group(1) if commit else f"refs/tags/{sub + '/' if sub else ''}{version.removesuffix('+incompatible')}"
            more.append((module, version, pool.submit(of_github, "/".join(path[:2]), tag, f"tools/compose-parts/{module.replace('/', '_')}-{version}.tar.gz")))
        more = [(m, v, f.result()) for m, v, f in more]

    shutil.rmtree(out / "licenses", ignore_errors=True)
    (out / "licenses").mkdir(parents=True)
    found = {}
    with concurrent.futures.ProcessPoolExecutor(4) as pool:
        for ((name, _, _, licence), _), texts in zip(linux, pool.map(all_licences, (files for _, files in linux))):
            found.setdefault(name, (licence, []))[1].extend(texts)
    bare = [n for n, (_, texts) in found.items() if not texts and n not in BARE]
    assert not bare, f"no licence found for {bare}"
    for name, (licence, texts) in found.items():
        write(out / "licenses", name, texts or found[BARE[name]][1], f"{name}, in Hemodock's Linux. Alpine Linux says about it: {licence}")
    for name, file in tools.items():
        texts = licences(file)
        if name == "compose":
            for module, _, f in more:
                own = [(f"{module}/{p.partition('/')[2]}", t) for p, t in licences(f)]
                assert own, f"{module} has no licence"
                texts += [(f"x/{p}", t) for p, t in own]
        write(out / "licenses", {"docker": "docker-command"}.get(name, f"docker-{name}"), texts, f"The {'docker command' if name == 'docker' else 'docker ' + name} {TOOLS[name]}, by Docker."
              + (" The code of others in it that isn't named here is in docker-buildx.txt or docker-command.txt." if name == "compose" else ""))
    write(out / "licenses", "blood", [(f"x/{n}", f.read_bytes()) for n, f in blood.items()], f"Blood {BLOOD}, the language that Hemodock is written in, with its window and its terminal.")

    readme = f"""The source code of what others wrote in Hemodock.

linux/   The programs in Hemodock's Linux, which come from Alpine Linux {RELEASE}. Each folder has Alpine's recipe, with its patches and how
         it's built, and the code that it's for.
tools/   The docker command, compose and buildx.

What Hemodock adds, and how all of it is put together, is at https://github.com/AnonJon/hemodock
""".encode()
    with tarfile.open(out / "sources.tar", "w", format=tarfile.PAX_FORMAT) as t:
        def add(path, name=None, data=None):
            i = tarfile.TarInfo(name)
            i.size, i.mode, i.mtime = len(data) if data is not None else path.stat().st_size, 0o644, 0
            if data is not None:
                return t.addfile(i, io.BytesIO(data))
            with open(path, "rb") as f:
                t.addfile(i, f)
        add(None, "README.txt", readme)
        for _, files in linux:
            for f in files:
                add(f, f"linux/{f.relative_to(CACHE)}")
        for f in [*tools.values(), *(f for _, _, f in more)]:
            add(f, str(f.relative_to(CACHE)))
    size = lambda p: sum(f.stat().st_size for f in ([p] if p.is_file() else p.iterdir())) / 1e6
    print(f"ok: {len(list((out / 'licenses').iterdir()))} programs, {size(out / 'licenses'):.1f} MB of licences and {size(out / 'sources.tar'):.0f} MB of source code")


if __name__ == "__main__":
    main()
