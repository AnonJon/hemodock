#!/usr/bin/env python3
"""Tries the app with its own engine: python3 mac/engine_test.py [FOLDER WITH THE APP] [FOLDER WITH THE ENGINE'S CODE]

It opens Hemodock's window a few times, for some seconds each. Everything is kept in a temporary folder that plays the user's own, so other
Dockers, their settings and the real Hemodock's data aren't touched. It takes port 18310, and needs the engine's cache/minirootfs.tar.gz.
"""
import http.client, json, os, pathlib, plistlib, shutil, signal, socket, subprocess, sys, tempfile, time

DIST = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "dist").resolve()
CODE = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "engine").resolve()
ROOT = pathlib.Path(tempfile.mkdtemp(prefix="hde.app", dir="/tmp")).resolve()
APP, USER = ROOT / "My Apps/Hemodock.app", ROOT / "user"
DATA = USER / "Library/Application Support/Hemodock"
SOCK = str(DATA / "run/docker.sock")
# Does what the Dock's Quit does.
QUIT = """#import <AppKit/AppKit.h>
int main(int n, char **a) {
  for (int i = 0; i < 200; i++) {
    // Asked again each time, because a Mac that's busy may not know the app yet.
    NSRunningApplication *x = [NSRunningApplication runningApplicationWithProcessIdentifier:atoi(a[1])];
    if (x.isFinishedLaunching && [x terminate]) return 0;
    [NSRunLoop.currentRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.1]];
  }
  return 1;
}"""


def until(f, limit=20):
    t = time.monotonic()
    while not (r := f()):
        assert time.monotonic() - t < limit, "it took too long"
        time.sleep(0.02)
    return r


def ask(method, path, body=None, kind="application/json"):
    c = http.client.HTTPConnection("docker", timeout=40)
    c.sock = socket.socket(socket.AF_UNIX); c.sock.settimeout(40); c.sock.connect(SOCK)
    c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, {"Content-Type": kind})
    r = c.getresponse(); data = r.read()
    assert r.status < 400, (path, r.status, data)
    return data


def status():
    try: return json.loads(ask("GET", "/hemodock"))
    except OSError: return None


def engines(): return subprocess.run(["pgrep", "-f", f"engine run {DATA}"], capture_output=True, text=True).stdout.split()
def runs(name): return json.loads(ask("GET", f"/containers/{name}/json"))["State"]["Running"]


def page():
    try:
        with socket.create_connection(("127.0.0.1", 18310), 2) as s: s.settimeout(2); s.shutdown(socket.SHUT_WR); return s.recv(99)
    except OSError: return b""


def settings(**what): DATA.mkdir(parents=True, exist_ok=True); (DATA / "settings.json").write_text(json.dumps(what))


windows = []


def open_app():
    env = {"HOME": str(USER), "PATH": "/usr/bin:/bin", "TMPDIR": str(ROOT), "HEMODOCK_FROM": "http://127.0.0.1:9"}
    p = subprocess.Popen([APP / "Contents/MacOS/hemodock"], env=env, stderr=open(ROOT / "said", "a")); windows.append(p)
    time.sleep(1.5); assert p.poll() is None, (ROOT / "said").read_text()
    return p


def quit_(p): subprocess.run([ROOT / "quit", str(p.pid)], check=True); assert p.wait(10) == 0


def main():
    subprocess.run(["ditto", DIST / "Hemodock.app", APP], check=True)
    subprocess.run(["clang", "-x", "objective-c", "-", "-framework", "AppKit", "-o", ROOT / "quit"], input=QUIT.encode(), check=True)
    assert "small Linux" in plistlib.loads((APP / "Contents/Info.plist").read_bytes())["NSLocalNetworkUsageDescription"]
    before = os.readlink("/var/run/docker.sock") if os.path.islink("/var/run/docker.sock") else None

    # Nobody chose yet, so nothing is started and nothing is written.
    USER.mkdir(); p = open_app(); quit_(p); assert not DATA.exists() and not engines()

    settings(engine="ours"); p = open_app(); now = until(status)
    assert now["version"] == (APP / "Contents/Resources/engine/version").read_text().strip()
    until(lambda: status()["state"] == "on"); (one,) = engines()
    assert DATA.joinpath("run").stat().st_mode & 0o777 == 0o700 and os.stat(SOCK).st_mode & 0o077 == 0
    out = subprocess.run(["xattr", DATA / "run/disk.img"], capture_output=True, text=True).stdout
    assert "com_apple_backup_excludeItem" in out, "Time Machine would copy the disk"
    ask("POST", "/images/create?fromSrc=-&repo=toy&tag=1", (CODE / "cache/minirootfs.tar.gz").read_bytes(), "application/x-tar")
    ask("POST", "/containers/create?name=web", {"Image": "toy:1", "StopTimeout": 3, "Cmd": ["sh", "-c", "trap 'echo bye; exit 0' TERM; while true; do echo hi | nc -l -p 80; done"], "ExposedPorts": {"80/tcp": {}}, "HostConfig": {"Binds": ["site:/data"], "PortBindings": {"80/tcp": [{"HostPort": "18310"}]}}})
    ask("POST", "/containers/web/start"); until(lambda: page() == b"hi\n")
    # The Info tab reads all of it from the list.
    (c,) = json.loads(ask("GET", "/containers/json")); (net,) = c["NetworkSettings"]["Networks"].values(); (m,) = c["Mounts"]
    assert net["IPAddress"].count(".") == 3 and (m["Type"], m["Name"], m["Destination"], m["RW"]) == ("volume", "site", "/data", True), c
    assert {(q["PrivatePort"], q["PublicPort"], q["Type"]) for q in c["Ports"]} == {(80, 18310, "tcp")}, c

    # The terminal button uses the docker command that's in the app.
    docker = subprocess.run([APP / "Contents/Resources/docker/docker", "exec", "web", "sh", "-c", "echo in $(hostname | wc -c)"], capture_output=True, text=True, timeout=30,
        env={"HOME": str(USER), "PATH": "/usr/bin:/bin", "DOCKER_HOST": f"unix://{SOCK}"})
    assert docker.stdout.split() == ["in", "13"], docker
    print("  the docker command that comes along gets into a container")
    config, work = ROOT / "config", ROOT / "work"
    config.mkdir(); (work / "x").mkdir(parents=True)
    (config / "config.json").write_text(json.dumps({"cliPluginsExtraDirs": [str(APP / "Contents/Resources/docker/cli-plugins")]}))
    def cli(*a):
        r = subprocess.run([APP / "Contents/Resources/docker/docker", *a], cwd=work, capture_output=True, text=True, timeout=60,
            env={"HOME": str(ROOT / "work/x"), "PATH": "/usr/bin:/bin", "DOCKER_HOST": f"unix://{SOCK}", "DOCKER_CONFIG": str(config)})
        assert r.returncode == 0, (a, r.stdout, r.stderr); return r.stdout + r.stderr
    (work / "Dockerfile").write_text("FROM toy:1\nRUN --mount=type=cache,target=/c echo built > /said\nCMD cat /said\n")
    (work / "compose.yaml").write_text("services:\n  first:\n    build: .\n    image: made\n  second:\n    image: made\n    pull_policy: never\n    depends_on: {first: {condition: service_completed_successfully}}\n    command: ping -c 1 -w 5 second\n")
    said = cli("compose", "-p", "pair", "up", "--build")
    assert "built" in said and "1 packets received" in said, said
    cli("compose", "-p", "pair", "down", "--rmi", "all"); assert "pair" not in cli("ps", "-a", "--format", "{{.Names}}")
    print("  compose and buildx come along too, and build and run a project")

    # How the window ends the shells of its Terminal tab. Docker leaves them running when only the connection goes.
    script = CODE.parent.joinpath("docker/shell.blood").read_text().split('HANG_UP: str = "')[1].split('done"')[0].replace('\\"', '"').replace("$$", "$") + "done"
    def run(cmd, tty=False, env=()): return json.loads(ask("POST", "/containers/web/exec", {"AttachStdin": tty, "AttachStdout": tty, "Tty": tty, "Env": list(env), "Cmd": cmd}))["Id"]
    def programs(): return [q[-1] for q in json.loads(ask("GET", "/containers/web/top"))["Processes"]]
    for mark in ("one", "two"):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10); s.connect(SOCK); body = b'{"Tty":true}'
            s.sendall(f"POST /exec/{run(['sh'], True, ['HEMODOCK_SHELL=' + mark])}/start HTTP/1.1\r\nHost: docker\r\nContent-Type: application/json\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            assert b" 101 " in s.recv(4096); s.sendall(f"vi /tmp/{mark}\r".encode()); until(lambda: f"vi /tmp/{mark}" in programs())
    ask("POST", f"/exec/{run(['sh', '-c', script, 'sh', 'one'])}/start", {"Detach": True}); until(lambda: "vi /tmp/one" not in programs())
    time.sleep(0.5); left = programs(); assert left.count("sh") == 1 and "vi /tmp/two" in left, left
    print("  hanging up ends one shell and what runs in it, and no other")

    p.send_signal(signal.SIGKILL); p.wait(); time.sleep(1)
    assert engines() == [one] and runs("web"), "the engine went with the window"
    print("  the containers go on when the window crashes")

    a, b = open_app(), open_app(); assert engines() == [one] and runs("web"); quit_(a); quit_(b); time.sleep(1)
    assert engines() == [one] and runs("web")
    print("  two windows share one engine, and it stays when both are closed")

    os.kill(int(one), signal.SIGKILL); until(lambda: not engines()); p = open_app(); until(status); ask("POST", "/containers/web/start"); (two,) = engines()
    os.kill(int(two), signal.SIGKILL); t = time.monotonic(); until(lambda: status() and engines() != [two]); print(f"  a crashed engine is back after {time.monotonic() - t:.1f} s"); quit_(p)

    settings(engine="ours", stays_on=False); p = open_app(); ask("POST", "/containers/web/start"); quit_(p); until(lambda: not engines())
    settings(engine="ours"); p = open_app(); until(status); assert not runs("web")
    print("  the engine stops with the window when that's what was chosen, and the container stays")
    t = time.monotonic(); until(lambda: status()["state"] == "off", 50); print(f"  with the window open, the engine falls asleep after {time.monotonic() - t:.0f} s")
    for _ in range(60): assert status()["state"] == "off", "the window woke it"; time.sleep(0.1)
    quit_(p)
    ask("POST", "/hemodock/stop"); until(lambda: not engines())

    assert not (USER / ".docker").exists() and sorted(x.name for x in USER.iterdir()) == ["Library"] and [x.name for x in (USER / "Library/Application Support").iterdir()] == ["Hemodock"]
    assert before == (os.readlink("/var/run/docker.sock") if os.path.islink("/var/run/docker.sock") else None)


try:
    main(); print("pass")
finally:
    for p in windows:
        if p.poll() is None: p.kill()
    for e in engines(): os.kill(int(e), signal.SIGTERM)
    if sys.exc_info()[0]:
        for f in ("run/engine.log", "run/run.log"): print(f, (DATA / f).read_text()[-600:] if (DATA / f).exists() else "missing")
        print((ROOT / "said").read_text() if (ROOT / "said").exists() else "")
    until(lambda: not engines(), 40); shutil.rmtree(ROOT)
