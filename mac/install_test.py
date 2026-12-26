#!/usr/bin/env python3
"""Tests install.sh against a pretend GitHub on this Mac: python3 mac/install_test.py FOLDER

FOLDER is what mac/bundle.sh made. Nothing outside a temporary folder is touched.
"""
import concurrent.futures, hashlib, http.server, os, pathlib, plistlib, re, shutil, subprocess, sys, tempfile, threading, time

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "install.sh"
DIST = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "dist").resolve()
ZIP = next(DIST.glob("Hemodock_*_arm64.zip"))
VERSION = ZIP.name.split("_")[1]
GOOD = ZIP.read_bytes()


def sums(data, name=ZIP.name):
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()


class GitHub(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        # The first part of the path names the test, so that they can run in any order.
        _, test, rest = self.path.split("/", 2)
        if rest == "latest" and self.server.files.get(test):
            self.send_response(302)
            self.send_header("Location", f"/{test}/tag/v{VERSION}")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        data = b"page" if rest.startswith("tag/") else self.server.files.get(test, {}).get(rest)
        self.send_response(200 if data is not None else 404)
        self.send_header("Content-Length", str(len(data or b"")))
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(data or b"")

    do_HEAD = do_GET

    def log_message(self, *_):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
server.files = {}
threading.Thread(target=server.serve_forever, daemon=True).start()
ROOT = pathlib.Path(tempfile.mkdtemp(prefix="hemodock-test."))


def new_key(name):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", ROOT / f"{name}.key"], check=True)
    return ROOT / f"{name}.key"


def with_key(key=None):
    """install.sh with the public half of `key`, or without any, whatever the real one is."""
    public = " ".join(pathlib.Path(f"{key}.pub").read_text().split()[:2]) if key else ""
    text, n = re.subn(rb'^key=".*"$', f'key="{public}"'.encode(), SCRIPT.read_bytes(), flags=re.M)
    assert n == 1
    return text


def sign(data, key, purpose="hemodock-release"):
    return subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", purpose], input=data, capture_output=True, check=True).stdout


class Case:
    def __init__(self, name, data=GOOD, checksums=None, signature=None):
        self.name = name
        self.dir = ROOT / name
        self.to = self.dir / "My Apps"
        self.tmp = self.dir / "tmp"
        self.bin = self.dir / "bin"
        for d in (self.to, self.tmp, self.bin):
            d.mkdir(parents=True)
        self.app = self.to / "Hemodock.app"
        folder = f"download/v{VERSION}/"
        server.files[name] = {folder + ZIP.name: data, folder + "checksums.txt": sums(data) if checksums is None else checksums}
        if signature:
            server.files[name][folder + "checksums.txt.sig"] = signature

    def fake(self, program, script):
        """Puts a stand-in for a program in front of the real one."""
        p = self.bin / program
        p.write_text("#!/bin/sh\n" + script)
        p.chmod(0o755)

    def old(self, id="io.github.anonjon.hemodock"):
        """An app that's there already."""
        (self.app / "Contents").mkdir(parents=True)
        (self.app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": id}))
        (self.app / "old").write_text("old")

    def run(self, *args, script=None, more=None):
        env = {"PATH": f"{self.bin}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(self.dir), "TMPDIR": str(self.tmp),
               "HEMODOCK_FROM": f"http://127.0.0.1:{server.server_port}/{self.name}", "HEMODOCK_TO": str(self.to)}
        r = subprocess.run(["sh", "-s", "--", *args], input=script or with_key(), env=env | (more or {}), capture_output=True, timeout=60)
        self.said = (r.stdout + r.stderr).decode()
        assert not list(self.tmp.iterdir()), f"left behind: {list(self.tmp.iterdir())}"
        assert [p.name for p in self.to.iterdir()] in ([], ["Hemodock.app"]), list(self.to.iterdir())
        return r.returncode

    def works(self):
        assert not (self.app / "old").exists(), "the old app is still there"
        r = subprocess.run([self.app / "Contents/MacOS/hemodock", "--version"], capture_output=True, text=True, timeout=30)
        assert (r.stdout + r.stderr).strip() == f"hemodock {VERSION}"
        subprocess.run(["codesign", "--verify", "--strict", self.app], check=True)
        engine = self.app / "Contents/Resources/engine/engine"
        if engine.exists():  # macOS only starts it when it's fine with how it's signed
            assert "Usage: engine" in subprocess.run([engine], capture_output=True, text=True, timeout=30).stderr

    def refuses(self, why, *args, **more):
        had = (self.app / "old").exists()
        assert self.run(*args, **more) != 0, "it went on"
        assert why in self.said, self.said
        assert (self.app / "old").exists() == had and self.app.exists() == had, "it changed what was there"


def repacked(change):
    """The same release with the app changed by `change`, and checksums to match."""
    d = pathlib.Path(tempfile.mkdtemp(dir=ROOT))
    subprocess.run(["ditto", "-x", "-k", ZIP, d], check=True)
    change(d / "Hemodock.app")
    subprocess.run(["ditto", "-c", "-k", "--keepParent", d / "Hemodock.app", d / "z"], check=True)
    return (d / "z").read_bytes()


def edit_plist(**values):
    def change(app):
        p = app / "Contents/Info.plist"
        p.write_bytes(plistlib.dumps(plistlib.loads(p.read_bytes()) | values))
        subprocess.run(["codesign", "--force", "--sign", "-", app], check=True, capture_output=True)
    return change


def break_binary(app):
    p = app / "Contents/MacOS/hemodock"
    b = bytearray(p.read_bytes())
    b[len(b) // 2] ^= 1
    p.write_bytes(b)


def installs():
    c = Case("installs")
    assert c.run() == 0, c.said
    c.works()
    assert "Open it from Applications" in c.said and "To remove it" in c.said


def installs_a_version():
    for i, v in enumerate((VERSION, "v" + VERSION)):
        c = Case(f"version{i}")
        assert c.run(v) == 0, c.said
        c.works()
    c = Case("no_such_version")
    c.old()
    c.refuses("Couldn't download", "9.9.9")


def updates():
    c = Case("updates")
    c.old()
    assert c.run() == 0, c.said
    c.works()
    assert "quit it and open it again" in c.said


def refuses_odd_versions():
    c = Case("odd")
    for v in ("../../x", "1.0;ls", "latest"):
        c.refuses("isn't a version", v)


def refuses_a_damaged_download():
    for i, data in enumerate((GOOD[: len(GOOD) // 2], GOOD[:-9] + b"x" + GOOD[-8:], b"")):
        c = Case(f"damaged{i}", data, sums(GOOD))
        c.old()
        c.refuses("damaged")
    c = Case("no_checksum", GOOD, sums(GOOD, "Other.zip"))
    c.refuses("damaged")


def refuses_another_app():
    c = Case("another", repacked(edit_plist(CFBundleIdentifier="com.example.other")))
    c.old()
    c.refuses("isn't Hemodock")
    c = Case("changed", repacked(break_binary))
    c.old()
    c.refuses("isn't Hemodock")


def leaves_other_programs_alone():
    c = Case("other_program")
    c.old("com.example.hemodock")
    c.refuses("another program")


def needs_the_right_mac():
    c = Case("linux")
    c.fake("uname", "echo Linux")
    c.refuses("only runs on a Mac")
    c = Case("intel")
    c.fake("sysctl", "exit 1")
    c.refuses("Apple chip")
    c = Case("old_macos", repacked(edit_plist(LSMinimumSystemVersion="99.0")))
    c.old()
    c.refuses("needs macOS 99.0")


def says_when_there_is_no_release():
    c = Case("nothing")
    server.files["nothing"] = {}
    c.refuses("Couldn't find the newest version")


def brings_the_old_one_back():
    c = Case("stuck")
    c.old()
    # Moving the new app into place fails, everything else works.
    c.fake("mv", 'case $1 in *.new.*) exit 1 ;; esac\nexec /bin/mv "$@"')
    assert c.run() != 0 and (c.app / "old").exists(), c.said


def half_a_script_does_nothing():
    text = with_key()
    for i, part in enumerate((0.3, 0.6, 0.9)):
        c = Case(f"half{i}")
        c.old()
        c.run(script=text[: int(len(text) * part)])
        assert (c.app / "old").exists()
    c = Case("almost")
    c.old()
    c.run(script=text[: text.rindex(b"main")])
    assert (c.app / "old").exists()


def is_only_https_without_the_tests():
    assert re.search(rb'--proto "=https\$\{HEMODOCK_FROM:\+,http\}"', SCRIPT.read_bytes())


def checks_the_signature():
    ours, other = new_key("ours"), new_key("other")
    script = with_key(ours)
    c = Case("signed", signature=sign(sums(GOOD), ours))
    c.old()
    assert c.run(script=script, more={"HEMODOCK_SIGNED": "yes"}) == 0, c.said
    c.works()
    for name, signature in (("unsigned", None), ("other_key", sign(sums(GOOD), other)), ("other_sums", sign(sums(b"x"), ours)), ("other_purpose", sign(sums(GOOD), ours, "file")), ("nonsense", b"x")):
        c = Case(name, signature=signature)
        c.old()
        c.refuses("isn't signed" if signature else "Couldn't download", script=script)
    # What was signed for one version is no good for another.
    c = Case("replayed", signature=sign(sums(GOOD), ours))
    server.files["replayed"] = {k.replace(VERSION, "9.9.9"): v for k, v in server.files["replayed"].items()}
    c.old()
    c.refuses("damaged", "9.9.9", script=script)
    # Hemodock itself never goes without.
    c = Case("no_key")
    c.old()
    c.refuses("can't check whose", more={"HEMODOCK_SIGNED": "yes"})


def updates_itself():
    key = new_key("updates")

    def put_key(app, key=key):
        (app / "Contents/Resources/update/install.sh").write_bytes(with_key(key))
        subprocess.run(["codesign", "--force", "--sign", "-", app], check=True, capture_output=True)

    data = repacked(put_key)

    def ask(c, *args, source=None):
        work = c.dir / f"work{len(list(c.dir.iterdir()))}"
        work.mkdir()
        what, *rest = args
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(c.dir), "HEMODOCK_FROM": source or f"http://127.0.0.1:{server.server_port}/{c.name}"}
        subprocess.run(["sh", c.app / "Contents/Resources/update/update.sh", what, work, *rest], env=env, check=True, timeout=10)
        end = time.monotonic() + 40
        while not (work / "done").exists():
            assert time.monotonic() < end, "it took too long"
            time.sleep(0.05)
        return (work / "done").read_text() == "0\n", (work / "said").read_text().strip(), work

    def there(name, **more):
        c = Case(name, data, **more)
        subprocess.run(["ditto", "-x", "-k", ZIP, c.to], check=True)
        return c

    c = there("update", signature=sign(sums(data), key))
    # Without a key, it can only say that there's one.
    put_key(c.app, None)
    assert ask(c, "look")[:2] == (True, f"{VERSION} no")
    ok, said, _ = ask(c, "install", VERSION)
    assert not ok and "can't replace itself" in said, said
    put_key(c.app)
    assert ask(c, "look")[:2] == (True, f"{VERSION} yes")
    (c.app / "old").write_text("old")
    ok, said, work = ask(c, "install", VERSION)
    assert ok, said
    assert (work / "total").read_text() == str(len(data)) and not (c.app / "old").exists() and [p.name for p in c.to.iterdir()] == ["Hemodock.app"]
    c.works()
    # With another name it would put the new one next to itself.
    c.app.rename(c.to / "Mine.app")
    c.app = c.to / "Mine.app"
    assert ask(c, "look")[1].endswith(" no")

    c = there("update_unsigned", signature=sign(sums(data), new_key("thief")))
    put_key(c.app)
    (c.app / "old").write_text("old")
    ok, said, _ = ask(c, "install", VERSION)
    assert not ok and "isn't signed" in said and (c.app / "old").exists(), said
    ok, said, _ = ask(c, "look", source="http://127.0.0.1:9")
    assert not ok and said == "GitHub can't be reached.", said
    server.files["update_unsigned"] = {}
    assert not ask(c, "look")[0]


def links_the_docker_command():
    c = Case("links")
    subprocess.run(["ditto", "-x", "-k", ZIP, c.to], check=True)
    link, usr = c.app / "Contents/Resources/docker/link", c.dir / "usr"
    plugins = usr / "libexec/docker/cli-plugins"
    (usr / "bin").mkdir(parents=True); plugins.mkdir(parents=True)
    # Docker Desktop leaves dead links. Something that works stays.
    (usr / "bin/docker").symlink_to("/nowhere/docker"); (plugins / "docker-buildx").write_text("mine")
    go = lambda *a: subprocess.run([link, *a], env={"PATH": "/usr/bin:/bin", "LINK_TO": str(usr)}, capture_output=True, text=True, check=True).stdout
    assert "stays as it is" in go()
    for f in (usr / "bin/docker", plugins / "docker-compose"):
        assert "ersion" in subprocess.run([f, "version"] if f.name != "docker" else [f, "--version"], capture_output=True, text=True, timeout=30).stdout
    go("remove")
    assert [p.name for p in plugins.iterdir()] == ["docker-buildx"] and not list((usr / "bin").iterdir())


failed = 0
tests = [installs, installs_a_version, updates, refuses_odd_versions, refuses_a_damaged_download, refuses_another_app,
         leaves_other_programs_alone, needs_the_right_mac, says_when_there_is_no_release, brings_the_old_one_back,
         half_a_script_does_nothing, is_only_https_without_the_tests, checks_the_signature, updates_itself, links_the_docker_command]
try:
    # Each has its own folder, so they don't get in each other's way.
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for t, f in [(t, pool.submit(t)) for t in tests]:
            if e := f.exception():
                failed += 1
                print("FAIL", t.__name__, type(e).__name__, e)
            else:
                print("pass", t.__name__)
finally:
    shutil.rmtree(ROOT)
print(f"{len(tests) - failed} of {len(tests)} passed")
sys.exit(failed > 0)
