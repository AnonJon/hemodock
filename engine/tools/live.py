"""Tests the real engine, each time with a new disk, two at once: python3 -I tools/live.py [NAME...]. Other Dockers aren't touched."""
import concurrent.futures as cf, errno, hashlib, http.client, io, json, os, pathlib, platform, queue, random, re, shutil, signal, socket, struct, subprocess, sys, tarfile, tempfile, threading, time

HOME = pathlib.Path(__file__).resolve().parent.parent
J = {"Content-Type": "application/json"}
IDLE = 3


class Engine:
    def __init__(self, mb=1024, idle=IDLE, out=HOME / "out"):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="hde.", dir="/tmp"))
        (self.dir / "run").mkdir()
        # The same one each time, since macOS has only so many network addresses to give away.
        os.symlink(HOME / "cache" / ("mac-" + os.environ.get("SLOT", sys.argv[-1])), self.dir / "run/mac")
        self.sock, self.args = str(self.dir / "run/docker.sock"), [out / "engine", "run", self.dir, str(mb), str(idle)]
        self.start()

    def start(self):
        self.err = open(self.dir / "said", "a+")
        self.p = subprocess.Popen(self.args, stderr=self.err)
        until(lambda: os.path.exists(self.sock))

    def address(self): return re.search(r"address (\d\S+)", (self.dir / "run/run.log").read_text())[1]
    def said(self): return (self.dir / "said").read_text()
    def vm(self):
        """The process of the virtual computer: who has the disk open, besides the engine."""
        o = subprocess.run(["lsof", "-t", self.dir / "run/disk.img"], capture_output=True, text=True).stdout.split()
        return next((x for x in o if x != str(self.p.pid)), None)

    def stop(self):
        t = time.monotonic(); self.p.send_signal(signal.SIGTERM); code = self.p.wait(40)
        return code, time.monotonic() - t

    def __enter__(self): return self

    def __exit__(self, kind, *_):
        # What goes wrong at the very start is before Linux said anything.
        log = self.dir / "run/run.log"
        if kind: print("engine said:\n" + self.said() + "Linux said:\n" + (log.read_text()[-1500:] if log.exists() else "nothing"))
        if self.p.poll() is None:
            try: self.stop()
            except subprocess.TimeoutExpired: self.p.kill()
        if pid(self): os.kill(pid(self), signal.SIGKILL)
        shutil.rmtree(self.dir)

    def ask(self, method, path, body=None, headers={}, timeout=40):
        c = http.client.HTTPConnection("docker", timeout=timeout)
        c.sock = socket.socket(socket.AF_UNIX); c.sock.settimeout(timeout); c.sock.connect(self.sock)
        c.request(method, path, json.dumps(body) if isinstance(body, dict) else body, headers or J)
        r = c.getresponse(); data = r.read(); c.close()
        return r.status, data

    def ok(self, *a, **k):
        s, d = self.ask(*a, **k)
        assert s in (200, 201, 204, 304), (a[:2], s, d[:300])
        return d

    def image(self):
        self.ok("POST", "/images/create?fromSrc=-&repo=toy&tag=1", (HOME / "cache/minirootfs.tar.gz").read_bytes(), {"Content-Type": "application/x-tar"})

    def run(self, name, script, ports={}, **host):
        # A port is a number, or "ADDRESS:NUMBER", or either of them with "/udp" at the end.
        def split(b):
            b, _, kind = str(b).partition("/"); ip, _, port = b.rpartition(":")
            return kind or "tcp", {"HostPort": port, "HostIp": ip.strip("[]")}
        ports = {f"{a}/{split(b)[0]}": split(b)[1] for a, b in ports.items()}
        host["PortBindings"] = {a: [b] for a, b in ports.items()}
        self.ok("POST", f"/containers/create?name={name}", {"Image": "toy:1", "StopTimeout": 1, "Cmd": ["sh", "-c", script], "Labels": {"com.docker.compose.project": "toys"}, "ExposedPorts": {a: {} for a in ports}, "HostConfig": host})
        self.ok("POST", f"/containers/{name}/start")

    def wait(self, name): return json.loads(self.ok("POST", f"/containers/{name}/wait"))["StatusCode"]
    def state(self, name): return json.loads(self.ok("GET", f"/containers/{name}/json"))["State"]

    def log(self, name):
        raw, out = self.ok("GET", f"/containers/{name}/logs?stdout=1&stderr=1"), b""
        while raw:
            n = struct.unpack(">I", raw[4:8])[0]; out, raw = out + raw[8:8 + n], raw[8 + n:]
        return out.decode().strip()

    def asleep(self): return self.said().count("Off, because") == self.said().count("On after")


def until(f, limit=20):
    t = time.monotonic()
    while not (r := f()):
        assert time.monotonic() - t < limit, "it took too long"
        time.sleep(0.005)
    return time.monotonic() - t


def visit(host, port, limit):
    """A connection. macOS has 16,384 ports for those who call, and keeps each for 30 s after they hang up first, as these tests do. When it has none
    left it says so to the caller, and the engine never hears of it. So that's no fault of the engine, and this waits."""
    for _ in range(80):
        try: return socket.create_connection((host, port), limit)
        except OSError as e:
            if e.errno != errno.EADDRNOTAVAIL: raise
        time.sleep(0.5)
    raise OSError("macOS has no free ports")


def get(port, host="127.0.0.1", send=b"", limit=10):
    try:
        with visit(host, port, limit) as s:
            s.settimeout(limit)
            if send: s.sendall(send)
            s.shutdown(socket.SHUT_WR)
            out = b""
            while b := s.recv(1 << 20): out += b
            return out
    except OSError:
        return b""


def pull(port, host):
    """How many bytes come until the other side says that it's done. This side never hangs up first."""
    n, b = 0, bytearray(1 << 20)
    with visit(host, port, 5) as s:
        while k := s.recv_into(b): n += k
    return n


# The image has no web server that can take many at once, so this borrows the engine's own socat.
WEB = 'exec chroot /host socat TCP-LISTEN:80,fork,reuseaddr,backlog=256 "SYSTEM:echo it works"'
HOST = ["/:/host"]


def ports():
    with Engine() as e:
        e.image()
        e.run("web", WEB, {80: 18080}, Binds=HOST)
        print(f"  reachable {until(lambda: get(18080) == b'it works' + bytes([10])) * 1000:.0f} ms after it started")
        assert get(18080, "::1") == b"it works\n"
        with cf.ThreadPoolExecutor(50) as x:
            assert set(x.map(lambda _: get(18080), range(200))) == {b"it works\n"}
        assert pull(18080, "127.0.0.1") == 9
        # Someone else's port stays theirs, without a single visit from the engine, and is taken as soon as they leave.
        others = {18081: ("127.0.0.1", socket.AF_INET, False), 18082: ("0.0.0.0", socket.AF_INET, False), 18085: ("::", socket.AF_INET6, True), 18086: ("::1", socket.AF_INET6, False)}
        others = {p: socket.create_server((a, p), family=f, dualstack_ipv6=d) for p, (a, f, d) in others.items()}
        for p in others: e.run(f"late-{p}", WEB, {80: p}, Binds=HOST)
        until(lambda: e.said().count("another program has it") == 4); time.sleep(1)
        for p, s in others.items():
            s.settimeout(0.05)
            try: raise AssertionError(f"the engine visited {p}: {s.accept()}")
            except TimeoutError: pass
            s.settimeout(5)
            with socket.create_connection(("::1" if p == 18086 else "127.0.0.1", p), 5) as c:
                c.settimeout(5); a, _ = s.accept(); a.sendall(b"mine"); assert c.recv(9) == b"mine"; a.close()
            s.close()
        for p in others: until(lambda: get(p) == b"it works\n" and get(p, "::1") == b"it works\n")
        # Ports below 1024 have to be opened to the whole network, but others on it get nothing.
        e.run("low", WEB, {80: 981}, Binds=HOST); until(lambda: get(981) == b"it works\n")
        me = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); me.connect(("192.0.2.1", 9)); me = me.getsockname()[0]
        assert get(981, me) == b"" and get(18080, me) == b"", "the network can come in"
        # Big ones, whole and in both directions.
        data = os.urandom(1 << 20) * 64
        e.run("sum", "exec nc -l -p 80 -e sha256sum", {80: 18083}); until(lambda: "18083" in e.ok("GET", "/containers/json").decode())
        time.sleep(0.5); t = time.monotonic(); got = get(18083, send=data)
        assert got.split()[0].decode() == hashlib.sha256(data).hexdigest(), got
        up = len(data) / (time.monotonic() - t) / 1e6
        big = "head -c 200000000 /dev/zero > /host/data/big; echo ready; exec chroot /host socat -b 262144 TCP-LISTEN:80,fork,reuseaddr EXEC:'cat /data/big',nofork"
        e.run("zeros", big, {80: 18084}, Binds=HOST); until(lambda: e.log("zeros") == "ready"); time.sleep(0.3)
        ip = e.address()
        out = {}
        for name, host in {"localhost": "127.0.0.1", "straight to Linux": ip}.items():
            for _ in range(5):
                t = time.monotonic(); n = pull(18084, host); t = time.monotonic() - t; assert n == 200000000, (name, n)
                out[name] = max(out.get(name, 0), n / t / 1e6)
        print(f"  {up:.0f} MB/s in (with a checksum), out:", ", ".join(f"{v:.0f} MB/s {k}" for k, v in out.items()))
        assert out["localhost"] > 1500, "that's not the fast way"
        e.ok("POST", "/containers/web/stop"); until(lambda: get(18080) == b"")
        def is_free():
            try: return socket.create_server(("127.0.0.1", 18080)).close() is None
            except OSError: return False
        until(is_free, 2)
        assert e.stop()[0] == 0 and get(18081) == b""


def sleeps():
    with Engine() as e:
        e.image(); e.run("once", "echo done"); e.ok("POST", "/containers/once/wait")
        e.run("busy", "exec sleep 5")
        # An app that looks every now and then, as Hemodock does. It mustn't keep the engine awake, nor wake it.
        looks = [("GET", "/containers/json?all=1"), ("HEAD", "/_ping"), ("GET", "/v1.44/containers/json"), ("GET", "/version")]
        t = time.monotonic()
        while time.monotonic() - t < 4.5:
            for l in looks: e.ok(*l)
            assert not e.asleep(), "it slept while a container ran"
            time.sleep(0.2)
        took = until(lambda: [e.ok(*l) for l in looks] and e.asleep())
        until(lambda: e.vm() is None)
        assert IDLE - 0.5 < took < IDLE + 4, took  # it counts from when the last container ended
        t = time.monotonic(); all = json.loads(e.ok("GET", "/containers/json?all=1")); ms = (time.monotonic() - t) * 1000
        assert {c["Names"][0]: c["State"] for c in all} == {"/once": "exited", "/busy": "exited"}
        for _ in range(10):
            for l in looks: e.ok(*l)
            time.sleep(0.1)
        assert e.asleep() and e.vm() is None, "a glance woke it"
        f = subprocess.run(["footprint", "-p", str(e.p.pid)], capture_output=True, text=True).stdout
        print(f"  asleep: {re.search(r'phys_footprint: (.*)', f)[1]}, looking takes {ms:.1f} ms")
        with cf.ThreadPoolExecutor(20) as x:
            t = time.monotonic(); r = list(x.map(lambda _: e.ask("GET", "/images/json")[0], range(20))); ms = (time.monotonic() - t) * 1000
        assert set(r) == {200}; print(f"  20 at once wake it in {ms:.0f} ms")
        assert e.said().count("On after") == 2
        assert e.ok("GET", "/containers/once/logs?stdout=1")[8:] == b"done\n"
        # So does work without any container, up to when it ends.
        for _ in range(4): e.ok("GET", "/images/json"); time.sleep(1.6)
        assert e.said().count("On after") == 2, "it slept in the middle of work"
        # Someone who's connected keeps it awake, also when nothing's said.
        s = socket.socket(socket.AF_UNIX); s.connect(e.sock); s.sendall(b"GET /events HTTP/1.1\r\nHost: d\r\n\r\n"); time.sleep(IDLE + 2)
        assert not e.asleep(), "it slept while someone listened"
        s.close(); until(e.asleep)
        code, t = e.stop(); assert code == 0 and t < 1.5, (code, t)


# Says how much Linux's network card has received, which is nothing for what comes through a door.
CARD = "exec chroot /host socat TCP-LISTEN:80,fork,reuseaddr 'SYSTEM:cat >/dev/null; cat /sys/class/net/eth0/statistics/rx_bytes'"


def ways():
    """Connections go straight to Linux if they can, and through the door if not. Either way they work and end."""
    with Engine() as e:
        e.image(); e.run("card", CARD, {80: 18060}, Binds=HOST); until(lambda: get(18060))
        def is_fast():
            n = [int(get(18060, send=bytes(1 << 20)) or 0) for _ in range(2)]
            assert all(n), n
            return n[1] - n[0] > 1 << 20
        assert is_fast()
        # A port that can't be reached straight is asked all the time, and that's no reason for the others to become slow.
        e.run("local", WEB, {80: "127.0.0.1:18061"}, Binds=HOST); e.run("six", WEB, {80: "[::1]:18063"}, Binds=HOST); until(lambda: get(18061) and get(18063))
        with cf.ThreadPoolExecutor(2) as x:
            t = time.monotonic(); asks = [x.submit(lambda p: [get(p) for _ in iter(lambda: time.monotonic() - t < 4, False)], p) for p in (18061, 18063)]
            fast = [is_fast() for _ in iter(lambda: time.monotonic() - t < 4, False)]
            for a in asks: assert set(a.result()) == {b"it works\n"}
        assert all(fast) and len(fast) > 5, f"{fast.count(False)} of {len(fast)} took the slow way"
        # Someone who only says that they're done sending still gets everything, however late it comes.
        late = "exec chroot /host socat -t9 TCP-LISTEN:80,fork,reuseaddr 'SYSTEM:cat; sleep 2; echo late'"
        for name, port in {"late": 18062}.items(): e.run(name, late, {80: port}, Binds=HOST)
        until(lambda: get(18062, send=b"hello ") == b"hello late\n")
        address = e.address()
        # When the address turns out to be wrong, the other way is there at once, and the right one is found again.
        e.run("moves", "exec chroot /host sh -c 'echo \"[0] address 192.0.2.7\" > /dev/console'", Binds=["/:/host", "/dev:/host/dev"], Privileged=True); e.wait("moves")
        until(lambda: not is_fast()); t = time.monotonic(); assert all(get(18060) for _ in range(20)) and time.monotonic() - t < 1.5
        assert get(18062, send=b"hello ") == b"hello late\n"
        for name, port in {"holds-slow": 18065}.items(): e.run(name, "exec nc -lk -p 80 -e sleep 99", {80: port})
        time.sleep(1); slow = socket.create_connection(("127.0.0.1", 18065), 5)
        e.run("back", f"exec chroot /host sh -c 'echo \"[0] address {address}\" > /dev/console'", Binds=["/:/host", "/dev:/host/dev"], Privileged=True)
        print(f"  the fast way is back after {until(is_fast, 30):.0f} s")
        # Nobody waits for a Linux that's gone, whichever way they came.
        open_ = [slow, socket.create_connection(("127.0.0.1", 18065), 5)]; time.sleep(0.5)
        os.kill(int(e.vm()), signal.SIGKILL); t = time.monotonic()
        for s in open_:
            s.settimeout(5)
            try: assert s.recv(1) == b""
            except ConnectionResetError: pass
            s.close()
        print(f"  they hear that Linux is gone after {time.monotonic() - t:.1f} s")


def me():
    """This Mac's address on its own network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s: s.connect(("192.0.2.1", 9)); return s.getsockname()[0]


def udp(port, text, host="127.0.0.1"):
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536); s.settimeout(1); s.sendto(text, (host, port))
        try: return s.recv(65536)
        except OSError: return b""


def network():
    """Every kind of port: fast, and open to nobody who wasn't asked in."""
    with Engine(2048) as e:
        e.image(); mine = me()
        echo = "exec chroot /host socat -b 65536 UDP-RECVFROM:80,fork,reuseaddr EXEC:cat"
        for name, port in {"tcp-here": 18260, "tcp-local": "127.0.0.1:18261", "tcp-all": "0.0.0.0:18262", "tcp-six": "[::1]:18263"}.items(): e.run(name, WEB, {80: port}, Binds=HOST)
        for name, port in {"udp-here": "18264/udp", "udp-all": "0.0.0.0:18265/udp", "udp-tcp": "18262/udp"}.items(): e.run(name, echo, {80: port}, Binds=HOST)
        for p in range(18260, 18264):
            for h in ("127.0.0.1", "::1"): until(lambda: get(p, h) == b"it works\n")
        for p in (18262, 18264, 18265):
            for h in ("127.0.0.1", "::1"): until(lambda: udp(p, b"hello", h) == b"hello")
        until(lambda: udp(18264, b"x" * 60000) == b"x" * 60000)
        # Many at once, each with an answer of their own. The toy above can't do that, but a name server can.
        e.run("names", "exec chroot /host dnsmasq -k -h -p 80 -u root -A /x/1.2.3.4", {80: "18268/udp"}, Binds=HOST)
        def name(i): return udp(18268, struct.pack(">HHHHHH", i, 0x100, 1, 0, 0, 0) + b"\1x\0\0\1\0\1")
        until(lambda: name(1))
        # Each of them takes Linux an open file for a while, and it only has 4,096 for a program unless it's told otherwise.
        with cf.ThreadPoolExecutor(20) as x: r = list(x.map(name, range(9000)))
        assert all(a[:2] == struct.pack(">H", i) and a.endswith(bytes([1, 2, 3, 4])) for i, a in enumerate(r)), f"{r.count(b'')} of 9000 got no answer"
        assert get(18262, mine) == b"it works\n" and udp(18265, b"hello", mine) == b"hello"
        assert not any([get(18260, mine), get(18261, mine), get(18263, mine), udp(18264, b"hello", mine), udp(18262, b"hello", mine)]), "the network can come in"
        assert e.said().count("open to your whole network") == 2, e.said()
        # Big ones both ways, at 127.0.0.1 only.
        e.run("eats", "exec nc -lk -p 80 -e sh -c 'dd of=/dev/null bs=1000000 2>&1'", {80: "127.0.0.1:18266"}); e.run("gives", "exec nc -lk -p 80 -e dd if=/dev/zero bs=1000000 count=500", {80: "127.0.0.1:18267"}); time.sleep(1)
        def rate(f): t = time.monotonic(); n = f(); return n / (time.monotonic() - t) / 1e6
        def push():
            with socket.create_connection(("127.0.0.1", 18266), 5) as s:
                b = bytes(1 << 20)
                for _ in range(500): s.sendall(b)
                s.shutdown(socket.SHUT_WR); r = b""
                while k := s.recv(100): r += k
                assert b"524288000 bytes" in r, r
                return 500 << 20
        into, out = (max(rate(f) for _ in range(5)) for f in (push, lambda: pull(18267, "127.0.0.1")))
        print(f"  {into:.0f} MB/s in and {out:.0f} MB/s out"); assert into > 1500 and out > 1500, "that's not the fast way"


def home():
    """Containers reach the Mac, each other and the internet by name."""
    import socketserver, threading
    big = os.urandom(1 << 20) * 100; want = hashlib.sha256(big).hexdigest()
    class Hash(socketserver.BaseRequestHandler):
        def handle(s):
            h = hashlib.sha256()
            while b := s.request.recv(1 << 20): h.update(b)
            s.request.sendall(h.hexdigest().encode() + b"\n")
    class Six(socketserver.ThreadingTCPServer): address_family = socket.AF_INET6
    class Give(socketserver.BaseRequestHandler):
        def handle(s): s.request.sendall(big)
    class Hi(socketserver.BaseRequestHandler):
        def handle(s): s.request.sendall(b"hi from the Mac\n")
    class Page(socketserver.BaseRequestHandler):
        def handle(s): s.request.recv(1000); s.request.sendall(b"HTTP/1.0 200 OK\r\n\r\na page\n")
    class Echo(socketserver.BaseRequestHandler):
        def handle(s): s.request[1].sendto(s.request[0], s.client_address)
    socketserver.TCPServer.allow_reuse_address = True
    servers = [socketserver.ThreadingTCPServer(("127.0.0.1", 18277), Page), socketserver.ThreadingTCPServer(("127.0.0.1", 18270), Hash), socketserver.ThreadingTCPServer(("127.0.0.1", 18271), Give), Six(("::1", 18272), Hi), socketserver.ThreadingUDPServer(("0.0.0.0", 18273), Echo)]
    for s in servers: s.daemon_threads = True; s.request_queue_size = 128; s.socket.listen(128) if s.socket_type == socket.SOCK_STREAM else None; threading.Thread(target=s.serve_forever, daemon=True).start()
    with Engine(2048) as e:
        e.image()
        def said(script, **k):
            e.run("one", script, **k); e.wait("one"); r = e.log("one"); e.ok("DELETE", "/containers/one"); return r
        H = "host.docker.internal"
        t = time.monotonic(); assert said(f"nc {H} 18272") == "hi from the Mac"; print(f"  a container that calls the Mac took {time.monotonic() - t:.2f} s")
        # Only the end of the call says that the page is complete, and the visitor stays until then.
        assert said(f"timeout 5 wget -q -O - http://{H}:18277/ && echo whole").splitlines() == ["a page", "whole"]
        assert said("nc gateway.docker.internal 18272") == "hi from the Mac"
        assert said("nc mac 18272", ExtraHosts=["mac:host-gateway"]) == "hi from the Mac"
        assert said("nc 192.168.65.254 18272", NetworkMode="host") == "hi from the Mac"
        assert said(f"nc {H} 18271 </dev/null | sha256sum").split()[0] == want
        assert said(f"nc {H} 18271 </dev/null | nc {H} 18270") == want
        assert said(f"nc -w 5 {H} 18279 </dev/null; echo $?; time true") .startswith(("0", "1"))
        assert "hello" in said(f"echo hello | timeout 2 nc -u {H} 18273")
        r = said(f"for j in 1 2 3 4 5 6 7 8; do (i=0; while [ $i -lt 60 ]; do nc -w 9 {H} 18272 </dev/null || echo failed; i=$((i+1)); done) & done; wait").splitlines()
        assert r == ["hi from the Mac"] * 480, (len(r), set(r))
        # And when the Mac's calls to Linux don't come through, as with some VPNs. The answer may come long after the container has said all it has to say.
        block = lambda what: e.run("block", f"nsenter -t 1 -m -n iptables -t mangle -{what} PREROUTING -i eth0 -p tcp --dport 61000:64999 -j DROP && echo ok", Privileged=True, PidMode="host") or e.wait("block") or (e.log("block"), e.ok("DELETE", "/containers/block"))[0]
        assert block("I") == "ok"
        assert said(f"nc {H} 18271 </dev/null | nc {H} 18270") == want
        r = said(f"for j in 1 2 3 4 5 6 7 8; do (i=0; while [ $i -lt 60 ]; do echo $j | nc -w 9 {H} 18270 || echo failed; i=$((i+1)); done) & done; wait").splitlines()
        assert sorted(r) == sorted(hashlib.sha256(b"%d\n" % j).hexdigest() for j in range(1, 9) for _ in range(60)), (len(r), len(set(r)))
        assert block("D") == "ok"
        # At Docker's own address are the ports of others, and also what runs right in Linux.
        e.run("right", WEB.replace(":80,", ":18275,"), Binds=HOST, NetworkMode="host"); e.run("pub", WEB, {80: 18276}, Binds=HOST); until(lambda: get(18276) == b"it works\n")
        assert said("for p in 18275 18276; do nc 172.17.0.1 $p </dev/null; done").splitlines() == ["it works"] * 2
        # On a network of their own, as Compose makes them.
        e.ok("POST", "/networks/create", {"Name": "ours"}); e.run("web", WEB, {80: 18274}, Binds=HOST, NetworkMode="ours"); until(lambda: get(18274) == b"it works\n"); assert get(18274, me()) == b""
        assert said(f"nc web 80 </dev/null; nc {H} 18272; nc {H} 18274 </dev/null; wget -q -O - https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/aarch64/latest-releases.yaml | grep -c flavor", NetworkMode="ours").splitlines()[:3] == ["it works", "hi from the Mac", "it works"]
        # Two names at once, over and over: none may take the seconds of a lost question. The same goes for the very first ones.
        t = time.monotonic(); r = said(f"i=0; while [ $i -lt 300 ]; do ping -c1 -W1 {H} | grep -c '1 packets received'; i=$((i+1)); done"); t = time.monotonic() - t
        assert r.split() == ["1"] * 300; print(f"  300 names in {t:.1f} s"); assert t < 5
        ours, others = [], []
        for i in range(8):
            # Docker itself asks from Linux, and not from a container.
            who = "chroot /host " if i % 2 else ""
            n = e.said().count("On after"); assert e.stop()[0] == 0; e.start(); until(lambda: e.said().count("On after") > n)
            t = time.monotonic(); assert said(f"nc {H} 18272") == "hi from the Mac"; ours.append(time.monotonic() - t)
            t = time.monotonic(); r = said(f"{who}nslookup example.com", Binds=HOST); assert r.count("Name:") > 1, r; others.append(time.monotonic() - t)
        print(f"  right after a start, the Mac answers within {max(ours):.2f} s, and the name of another computer takes {max(others):.2f} s at most")
        assert max(ours) < 1.5 and max(others) < 4, (ours, others)
    for s in servers: s.shutdown(); s.server_close()


def comes_back():
    with Engine() as e:
        e.image(); e.run("web", WEB, {80: 18090}, Binds=HOST, RestartPolicy={"Name": "always"}); until(lambda: get(18090))
        time.sleep(3)  # Linux writes things down every second
        second = subprocess.run(e.args, capture_output=True, text=True, timeout=10)
        assert second.returncode == 1 and "running already" in second.stderr and get(18090), second
        os.kill(int(e.vm()), signal.SIGKILL)
        until(lambda: "stopped by itself" in e.said())
        print(f"  after a crash inside, the website is back in {until(lambda: get(18090)):.1f} s")
        e.p.kill(); e.p.wait(); e.start()
        print(f"  after a crash of the engine itself, in {until(lambda: get(18090)):.1f} s")
        code, t = e.stop(); assert code == 0; print(f"  off in {t:.1f} s")


def footprint(pid):
    o = subprocess.run(["footprint", "-p", str(pid)], capture_output=True, text=True).stdout
    n, unit = re.search(r"phys_footprint: ([\d.]+) (\w+)", o).groups()
    return float(n) * {"KB": 1e-3, "MB": 1, "GB": 1e3}[unit]


def containers():
    """What people do with Docker."""
    with Engine() as e:
        e.image()
        assert (e.dir / "run/mac").read_text().count(":") == 5
        address = e.address()  # fails when Docker answers before the network is there
        t = time.monotonic(); e.run("hello", "echo hello"); e.wait("hello"); print(f"  a container ran and ended in {time.monotonic() - t:.2f} s"); assert e.log("hello") == "hello"
        e.run("net", "(sleep 20; netstat -tuna) & wget -T 30 -q -O /tmp/x https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/aarch64/latest-releases.yaml && test -s /tmp/x && echo online"); e.wait("net"); assert e.log("net") == "online", e.log("net")
        # Whose processes a container sees: its own, everyone's, or those of another one.
        e.run("other", "sleep 7777"); see = {}
        for whose in ("", "host", "container:other"): e.run("see", "ps -o args", PidMode=whose); e.wait("see"); see[whose] = e.log("see"); e.ok("DELETE", "/containers/see")
        assert "7777" not in see[""] and "dockerd" in see["host"] and "7777" in see["host"] and "7777" in see["container:other"] and "dockerd" not in see["container:other"], see
        e.ok("DELETE", "/containers/other?force=1")
        e.run("limited", "x=a; while true; do x=$x$x; done", Memory=32 << 20); e.wait("limited"); assert e.state("limited")["OOMKilled"]
        # What databases ask for before they start, and programs that watch many files.
        e.run("room", "ulimit -Hn; ulimit -Sn; ulimit -Hu; ulimit -Hl; cd /proc/sys; cat vm/max_map_count fs/inotify/max_user_watches fs/inotify/max_user_instances vm/overcommit_memory"); e.wait("room")
        assert e.log("room").split() == ["1048576", "20480", "unlimited", "unlimited", "1048576", "1048576", "65536", "1"], e.log("room")
        e.run("open", "ulimit -n 30000 && i=0 && while [ $i -lt 9000 ]; do eval \"exec $((i + 10))</etc/passwd\" || exit 1; i=$((i + 1)); done; ls /proc/self/fd | wc -l"); e.wait("open"); assert int(e.log("open").split()[-1]) > 9000, e.log("open")
        e.run("web", WEB, {80: 18095}, Binds=HOST, RestartPolicy={"Name": "always"})
        e.run("client", "sleep 1; nc $(ip route | awk '/default/{print $3}') 18095 </dev/null"); e.wait("client"); assert e.log("client") == "it works", e.log("client")
        e.ok("POST", "/volumes/create", {"Name": "keep"}); e.run("writer", "echo kept > /v/x", Binds=["keep:/v"]); e.wait("writer")
        assert e.stop()[0] == 0; e.start(); until(lambda: get(18095) == b"it works\n")
        assert e.address() == address
        e.run("reader", "cat /v/x", Binds=["keep:/v"]); e.wait("reader"); assert e.log("reader") == "kept" and e.log("hello") == "hello"


def folders():
    """The Mac's folders in containers."""
    def once(script, *binds, **host):
        e.run("once", script, Binds=list(binds), **host); code, said = e.wait("once"), e.log("once"); e.ok("DELETE", "/containers/once"); return said if not code else (code, said)

    def happens(name, what, *want):
        """Does something on the Mac, and waits until the container called `name` hears of it."""
        before, t = len(e.log(name).splitlines()), time.monotonic(); what()
        try: until(lambda: set(want) <= set(e.log(name).splitlines()[before:]), 5)
        except AssertionError: raise AssertionError((name, want, e.log(name).splitlines()[before:][:20]))
        return time.monotonic() - t

    with Engine() as e, tempfile.TemporaryDirectory(dir=HOME / "run", prefix="play.") as users, tempfile.TemporaryDirectory(dir="/tmp", prefix="hde.play.") as tmp:
        e.image()
        for at in (users, tmp):
            d = pathlib.Path(at); x = f"{d}:/x"
            # Both ways, whole, and with odd names.
            big, odd = os.urandom(30_000_000), "é ü 日本 'x' $y"
            (d / "big").write_bytes(big); (d / odd).write_text("odd\n"); os.symlink("big", d / "link"); (d / "a").write_text("one\n")
            assert once("sha256sum </x/link; cp /x/big /x/back; cat \"/x/$(ls /x | grep 日)\"; mkdir -p /x/d/e; echo in >/x/d/e/f; mv /x/d /x/moved; ln -s a /x/soft; chmod 750 /x/moved", x) == f"{hashlib.sha256(big).hexdigest()}  -\nodd"
            assert (d / "back").read_bytes() == big and (d / "moved/e/f").read_text() == "in\n" and os.readlink(d / "soft") == "a" and (d / "moved").stat().st_mode & 0o777 == 0o750 and not (d / "d").exists()
            assert (d / "back").stat().st_uid == os.getuid()
            # One file, a folder that isn't there yet, and one that can only be read.
            assert once("cat /f; echo two >>/f; echo new >/y/z", f"{d}/a:/f", f"{d}/not/there:/y") == "one" and (d / "a").read_text() == "one\ntwo\n" and (d / "not/there/z").read_text() == "new\n"
            assert once("echo no >/x/a", f"{x}:ro")[0] == 1 and (d / "a").read_text() == "one\ntwo\n"
            # Everyone is told that it's theirs, also right after someone else has looked.
            assert once("mkdir /x/o; for i in 1 2 3; do stat -c %u /x/o; su nobody -s /bin/sh -c 'stat -c %u /x/o; echo mine >/x/o/f'; done", x).split() == ["0", "65534"] * 3
            # As databases do it: root makes the folder, and someone else uses it at once. Two at a time don't get in each other's way.
            assert once("mkdir /x/db; chown nobody /x/db; ls -ld /x/db >/dev/null; su nobody -s /bin/sh -c 'touch -d 2020-01-01 /x/db && chmod 700 /x/db && mkdir /x/db/in && echo fine'", x) == "fine"
            e.run("two", "u() { su $1 -s /bin/sh -c 'n=0; for i in $(seq 1 500); do [ $(stat -c %u /x/db/in) = $(id -u) ] && ls /x/db/in >/dev/null || n=$((n+1)); done; echo $n'; }; u nobody & u daemon & wait", Binds=[x])
            # What Linux hears from the Mac meanwhile doesn't either.
            while e.state("two")["Running"]: (d / "db/in/f").write_text("1"); (d / "db/f").write_text("1")
            wrong = e.log("two").split(); assert len(wrong) == 2 and all(int(n) < 5 for n in wrong), wrong; e.ok("DELETE", "/containers/two")
            # Two that aren't root at the same file and folder at once are never refused by mistake.
            (d / "both").mkdir(); (d / "both/f").write_text("1\n")
            said = once("chmod 700 /x/both; chmod 600 /x/both/f; u() { su $1 -s /bin/sh -c 'n=0; for i in $(seq 1 3000); do read x </x/both/f || n=$((n+1)); done 2>/dev/null; echo $n'; }; for i in 1 2; do u nobody & u daemon & done; wait", x).split(); assert said == ["0"] * 4, said
            # Programs save by putting a new file in the place of the old one. Who reads meanwhile finds one or the other.
            (d / "saved").write_text("0\n"); e.run("reader", "for i in $(seq 1 2000); do read n </x/saved || echo gone; done 2>/dev/null | wc -l", Binds=[x])
            while e.state("reader")["Running"]: (d / "t").write_text("1\n"); (d / "t").rename(d / "saved")
            assert int(e.log("reader")) < 20, e.log("reader"); e.ok("DELETE", "/containers/reader")
            # A container sees what it was given, and nothing else.
            assert once("ls /Users /mac /Volumes /private 2>/dev/null; ls /dev/mac 2>/dev/null; mount | grep -c virtiofs", x) == "1" and once("grep -c virtiofs /proc/mounts") == (1, "0")
            # Who watches hears what happens on the Mac, and then finds the new state at once. A volume inside the folder stays where it is.
            (d / "sub").mkdir(); (d / "f").write_text("1")
            e.run("eyes", "echo vol >/x/sub/v; ls -lR /x >/dev/null; inotifyd - /x:cndymwDe & sleep 60", Binds=[x, "inner:/x/sub"])
            (d / "tell").write_text('#!/bin/sh\necho "$(cat /x/f) $(stat -c %s /x/f)"\n'); (d / "tell").chmod(0o755)
            e.run("size", "while stat /x/f >/dev/null; do sleep .05; done & inotifyd /x/tell /x/f:c & sleep 60", Binds=[x])
            e.run("one", "inotifyd - /f:c & sleep 60", Binds=[f"{d}/f:/f"]); time.sleep(1)
            # When the Mac is busy, it may tell only now that this file was made. Whoever hears that must find what was in it then.
            early = e.log("size").splitlines(); assert set(early) <= {"1 1"}, early
            took = happens("eyes", lambda: (d / "f").write_text("two two"), "c\t/x\tf", "w\t/x\tf"); time.sleep(1)
            # Python empties the file before it writes, and whoever is quick sees that too.
            saw = [l.strip() for l in e.log("size").splitlines()[len(early):]]
            assert saw[-1:] == ["two two 7"] and set(saw) <= {"0", "two two 7"} and "c\t/f" in e.log("one"), (saw, e.log("one"))
            happens("eyes", lambda: (d / odd).unlink(), f"d\t/x\t{odd}"); happens("eyes", lambda: (d / "newdir").mkdir(), "n\t/x\tnewdir")
            happens("eyes", lambda: (d / "new").write_text("n"), "n\t/x\tnew"); (d / "t").write_text("whole"); happens("eyes", lambda: (d / "t").rename(d / "f"), "n\t/x\tf", "d\t/x\tt")
            happens("eyes", lambda: [(d / f"m{i}").write_text("x") for i in range(300)], *(f"n\t/x\tm{i}" for i in range(300)))
            e.ok("POST", "/containers/eyes/stop?t=0"); assert "vol" not in os.listdir(d / "sub") and once("cat /x/sub/v", x, "inner:/x/sub") == "vol"
            print(f"  {d.parent}: heard of a change after {took * 1000:.0f} ms")
            for n in ("eyes", "size", "one"): e.ok("DELETE", f"/containers/{n}?force=1&v=1")
        # The engine's own folder stays closed, however its name is written, also for a container that may do everything.
        said = once("ls /x/run /x/RUN; head -c 9 /x/run/disk.img; rm -f /x/run/disk.img; echo 1 >/x/Run/new; ls /x", f"{e.dir}:/x", Privileged=True)
        assert said.count("Permission denied") == 5 and said.splitlines()[-1] == "said", said
        assert once("printf 'GET /_ping HTTP/1.0\\r\\n\\r\\n' | nc local:/var/run/docker.sock", "/var/run/docker.sock:/var/run/docker.sock").endswith("OK")
        # What isn't one of the Mac's folders is made in Linux, and stays when that goes off.
        once("echo kept >/x/f", "/opt/hdtest/deep:/x"); assert not os.path.exists("/opt/hdtest")
        # Linux went off and on again, and the Mac still tells it.
        until(e.asleep); assert once("cat /x/f", "/opt/hdtest/deep:/x") == "kept"; d = pathlib.Path(users); e.run("eyes", "inotifyd - /x:c & sleep 60", Binds=[f"{d}:/x"]); time.sleep(1); happens("eyes", lambda: (d / "a").write_text("again"), "c\t/x\ta")


def burst():
    """The Mac's folders when a lot happens at once: nothing that a container sees is old, nobody waits forever, and nothing gets lost."""
    def seen(top):
        """All that's in a folder, in the same words as `LOOK` below."""
        names, sums = [], []
        for at, folders, files in os.walk(top):
            names += [os.path.join(at, n)[len(top) + 1:] for n in folders + files]
            sums += [f"{hashlib.md5(p.read_bytes()).hexdigest()}  ./{str(p)[len(top) + 1:]}" for p in (pathlib.Path(at, n) for n in files)]
        return hashlib.md5("".join(f"{x}\n" for x in sorted(f"./{n}" for n in names) + sorted(sums)).encode()).hexdigest()

    LOOK = "cd /x; export LC_ALL=C; while :; do n=$({ find . -mindepth 1 | sort; find . -type f -exec md5sum {} + | sort -k1; } 2>/dev/null | md5sum); [ \"$n\" = \"$o\" ] || echo \"$n\"; o=$n; done"
    def churn(d, r):
        names = [d / f"{a}{i}" for a in ("", "p/", "q/", "p/r/") for i in range(12)]
        for _ in range(r.choice((1, 5, 50, 500))):
            f, k = r.choice(names), r.randrange(8)
            try:
                if k < 3: f.parent.mkdir(parents=True, exist_ok=True); f.write_text(str(r.random()) * r.randrange(1, 300))
                elif k == 3: f.open("a").write("more")
                elif k == 4: f.unlink()
                elif k == 5: f.rename(r.choice(names))
                elif k == 6 and not r.randrange(6): shutil.rmtree(d / r.choice("pq"))
                elif k == 7 and not r.randrange(4): (d / "p").rename(d / "q")
            except OSError: pass

    with Engine(1536, 100) as e, tempfile.TemporaryDirectory(dir=HOME / "run", prefix="play.") as d:
        e.image(); d = pathlib.Path(d); x = f"{d}/x:/x"; (d / "x").mkdir(); new = int(platform.mac_ver()[0].split(".")[0]) > 26
        # Whatever the Mac does, a container that looks all the time finds just the same right after.
        e.run("look", LOOK, Binds=[x]); r = random.Random(7); took = []
        for _ in range(40):
            churn(d / "x", r); want = seen(f"{d}/x"); t = time.monotonic()
            until(lambda: e.log("look").splitlines()[-1:] == [f"{want}  -"], 5); took.append(time.monotonic() - t)
        e.ok("DELETE", "/containers/look?force=1"); took.sort()
        # Linux finds out by itself after a second, so it has to be sooner. macOS is late now and then.
        assert took[36] < 0.3, took
        # So much at once that macOS gives up on telling about it all. Whoever watches still hears what happened. The engine doesn't listen meanwhile.
        (d / "x/in").mkdir(exist_ok=True); (d / "x/deep/in").mkdir(parents=True); (d / "x/many").mkdir()
        for n in "abc": (d / "x/in" / n).write_text("0"); (d / "x/deep/in" / n).write_text("0")
        # With this many in a folder, only macOS's own list of events tells of them.
        for i in range(1100): (d / f"x/in/more{i}").touch()
        e.run("eyes", "ls -lR /x >/dev/null; inotifyd - /x/in:cdny & while :; do n=$(for i in a b c g h; do [ -e /x/deep/in/$i ] && cat /x/deep/in/$i && echo || echo gone; done | xargs); [ \"$n\" = \"$o\" ] || echo $n; o=$n; sleep .05; done", Binds=[x]); until(lambda: "0 0 0 gone gone" in e.log("eyes")); time.sleep(.5)
        os.kill(e.p.pid, signal.SIGSTOP)
        try:
            for i in range(30000): (d / f"x/many/a-name-that-is-rather-long-{i % 3000}").write_text("1")
            for at in ("in", "deep/in"): (d / "x" / at / "a").write_text("new"); (d / "x" / at / "b").unlink(); (d / "x" / at / "c").rename(d / "x" / at / "h"); (d / "x" / at / "g").write_text("1")
            for i in range(30000): (d / f"x/many/b-name-that-is-rather-long-{i % 3000}").write_text("1")
        finally: os.kill(e.p.pid, signal.SIGCONT)
        want = {"c\t/x/in\ta", "d\t/x/in\tb", "d\t/x/in\tc", "n\t/x/in\tg", "n\t/x/in\th", "new gone gone 1 0"}
        try: until(lambda: want <= set(e.log("eyes").splitlines()), 10)
        except AssertionError: raise AssertionError(want - set(e.log("eyes").splitlines()))
        e.ok("DELETE", "/containers/eyes?force=1"); shutil.rmtree(d / "x"); (d / "x").mkdir()
        # A folder that was made again just before is the new one. Apple's own way to share, before macOS 27, gets this wrong.
        for i in range(5 if new else 0): shutil.rmtree(d / "x"); (d / "x").mkdir(); (d / "x/i").write_text(str(i)); e.run("again", "cat /x/i", Binds=[x]); assert e.wait("again") == 0 and e.log("again") == str(i), (i, e.log("again")); e.ok("DELETE", "/containers/again")
        shutil.rmtree(d / "x"); (d / "x").mkdir()
        # Who watches a file hears of a change very soon, one file or many.
        (d / "x/a").write_text("0"); e.run("eyes", "echo ready; exec inotifyd - /x:c", Binds=[x]); until(lambda: "ready" in e.log("eyes")); time.sleep(.5); took = []
        for i in range(30):
            n = e.log("eyes").count("/x\ta"); t = time.monotonic(); (d / "x/a").write_text(str(i)); until(lambda: e.log("eyes").count("/x\ta") > n, 5); took.append(time.monotonic() - t); time.sleep(.05)
        # When it changes twice, whoever hears of it finds the last state in the end.
        (d / "tell").write_text("#!/bin/sh\ncat /x/a\n"); (d / "tell").chmod(0o755); e.run("last", "echo ready; exec inotifyd /tell /x/a:c", Binds=[x, f"{d}/tell:/tell"]); until(lambda: "ready" in e.log("last")); time.sleep(.5)
        for i in range(10): (d / "x/a").write_text("first\n"); time.sleep(.004); (d / "x/a").write_text(f"last{i}\n"); until(lambda: e.log("last").splitlines()[-1:] == [f"last{i}"], 5)
        e.ok("DELETE", "/containers/last?force=1")
        print(f"  heard of a change after {sorted(took)[15] * 1000:.1f} ms"); assert sorted(took)[15] < (0.008 if new else 0.05), took
        e.ok("DELETE", "/containers/eyes?force=1")
        # New words of the same length in a file that claims to be as old as before.
        k = d / "x/k"; k.write_text("one"); was = k.stat(); e.run("same", "cat /x/k; echo; until [ -e /x/go ]; do sleep .02; done; cat /x/k", Binds=[x]); until(lambda: e.log("same") == "one")
        k.write_text("two"); os.utime(k, ns=(was.st_atime_ns, was.st_mtime_ns)); (d / "x/go").touch(); assert e.wait("same") == 0 and e.log("same") == "one\ntwo", e.log("same"); k.unlink(); (d / "x/go").unlink()
        # Locks hold between containers, a file that's deleted lives on for who has it open, and a long list is whole and stays so while it's deleted.
        (d / "x/n").write_text("0\n"); count = "for i in $(seq 1 300); do flock /x/lock sh -c 'read n </x/n; echo $((n+1)) >/x/n'; done"
        e.run("one", count, Binds=[x]); e.run("two", count, Binds=[x]); assert (e.wait("one"), e.wait("two")) == (0, 0) and (d / "x/n").read_text() == "600\n", (d / "x/n").read_text()
        e.run("odd", """cd /x; echo old >f; exec 3<>f; rm f; echo new >f; echo more >&3; cat f; stat -L -c %s /proc/self/fd/3; read a </proc/$$/fd/3; echo $a
            mkdir l; cd l; for i in $(seq 1 3000); do : >a-file-with-some-name-$i; done; ls | wc -l; find . -type f | sort | uniq -d | wc -l; cd ..; rm -r l; ls | xargs
            mkdir w; echo 12345678 >w/t; : >w/t; stat -c %s w/t; dd if=/dev/zero of=w/s bs=1M seek=9 count=1 conv=fsync 2>/dev/null; stat -c %s w/s; head -c 4 w/s | od -An -tx1; for i in 1 2 3; do echo $i >>w/a; done; cat w/a | xargs; rm -r w; sync""", Binds=[x])
        assert e.wait("odd") == 0 and e.log("odd").split() == "new 5 more 3000 0 a f lock n 0 10485760 00 00 00 00 1 2 3".split(), e.log("odd")
        # Many at once, for a while, each with its own files. An answer that nobody is woken up for would stop them.
        work = "mkdir /x/$1; cd /x/$1; for i in $(seq 1 150); do echo $1 $i >f; cp f g; mv g h; read a b <h; [ \"$a $b\" = \"$1 $i\" ] || echo wrong; rm f h; done; echo done"
        t = time.monotonic(); e.run("many", "w() { %s; }; for n in $(seq 1 12); do w $n & done; wait" % work, Binds=[x]); until(lambda: not e.state("many")["Running"], 40)
        assert e.log("many").split() == ["done"] * 12, e.log("many")
        # The engine's own folder can't be moved out of the way, or deleted.
        e.run("bad", "mv /x/run /x/other; rmdir /x/run; mkdir /x/new; mv /x/new /x/run; mv -T /x/new /x/run; ls /x", Binds=[f"{e.dir}:/x"]); e.wait("bad"); assert e.log("bad").splitlines()[-3:] == ["new", "run", "said"] and sorted(os.listdir(e.dir)) == ["new", "run", "said"], e.log("bad")
        # A program that's changed loses its rights, and nothing from a container runs on the Mac with someone else's.
        e.run("bits", "cp /bin/busybox /x/b; chmod 6755 /x/b", Binds=[x]); e.wait("bits"); assert (d / "x/b").stat().st_mode & 0o7777 == 0o755


def ends():
    """Whoever waits for the end of a connection hears it, every time, in both directions."""
    with Engine(1024, 600) as e:
        e.image()
        e.run("tells", WEB, {80: 18070}, Binds=HOST)
        e.run("counts", WEB.replace("socat", "socat -t9").replace("echo it works", "wc -c"), {80: 18071}, Binds=HOST)
        until(lambda: get(18070) == b"it works\n" and get(18071, send=b"abc") == b"3\n")

        def docker(_):
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(5); s.connect(e.sock); s.sendall(b"GET /containers/json HTTP/1.0\r\n\r\n"); out = b""
                while b := s.recv(1 << 16): out += b
            return b"200 OK" in out and out.endswith(b"]\n")
        jobs = {"Docker": docker, "out of a container": lambda _: pull(18070, "127.0.0.1") == 9, "into a container": lambda _: get(18071, send=b"x" * 5000, limit=5) == b"5000\n"}
        for what, job in jobs.items():
            n, bad, t = 0, 0, time.monotonic()
            with cf.ThreadPoolExecutor(6) as x:
                # More than fit in Linux's own small table, but not so many that the Mac runs out of ports.
                while time.monotonic() - t < 25 and n < 5400 and not bad:
                    def one(i):
                        try: return job(i)
                        except OSError: return False
                    r = list(x.map(one, range(600))); n += len(r); bad += r.count(False)
            print(f"  {what}: {n} connections, {bad} without an end"); assert not bad


ORDER = r"""
#include <pthread.h>
#include <stdio.h>
#include <signal.h>
#include <setjmp.h>
#include <immintrin.h>
// An Intel chip shows writes to other threads in order, and an Arm chip doesn't have to.
static struct { volatile long data, a[15], flag, b[15]; } s[1024]; static volatile long turn;
static void *writes(void *_) { for (long r = 1; r <= 3000; r++) { while (turn != r) ; for (int i = 0; i < 1024; i++) { s[i].data = r; s[i].flag = r; } } return 0; }
static jmp_buf back; static void caught(int x) { siglongjmp(back, x); }
__attribute__((target("avx2"))) static int avx2(void) { int v[8]; _mm256_storeu_si256((void *)v, _mm256_add_epi32(_mm256_set1_epi32(21), _mm256_set1_epi32(21))); return v[7]; }
int main(int n, char **_) {
  if (n > 1) *(volatile int *)8 = 1;
  pthread_t t; long wrong = 0; pthread_create(&t, 0, writes, 0);
  for (long r = 1; r <= 3000; r++) { turn = r; for (int i = 1023; i >= 0; i--) { long f = s[i].flag, d = s[i].data; wrong += f == r && d != r; } while (s[1023].flag != r) ; }
  pthread_join(t, 0); signal(SIGSEGV, caught); int k = sigsetjmp(back, 1); if (!k) *(volatile int *)8 = 1;
  printf("%ld wrong, signal %d, avx2 %d\n", wrong, k, avx2());
}"""


def intel():
    """Programs for Intel chips, through Rosetta."""
    small, tar = HOME / "cache/minirootfs-x86_64.tar.gz", {"Content-Type": "application/x-tar"}
    with Engine(2048, 600) as e:
        if "Rosetta isn't installed" in e.said(): return print("  not tested, because Rosetta isn't installed")
        if not small.exists(): subprocess.run([sys.executable, "-I", HOME / "tools/get.py", "intel"], check=True)
        e.image(); e.ok("POST", "/images/create?fromSrc=-&repo=intel&tag=1&platform=linux/amd64", small.read_bytes(), tar)
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as t:
            for name, text in (("Dockerfile", "FROM intel:1\nRUN apk add -q gcc musl-dev\nCOPY order.c /\nRUN gcc -O2 -pthread order.c -o /order && uname -m > /built\n"), ("order.c", ORDER)):
                i = tarfile.TarInfo(name); i.size = len(text); t.addfile(i, io.BytesIO(text.encode()))
        said = e.ok("POST", "/build?t=tools:1&platform=linux/amd64", out.getvalue(), tar, timeout=100); assert b"Successfully built" in said, said[-600:]

        def run(script, image="tools:1", user="", **host):
            e.ok("POST", "/containers/create?name=job" + ("" if image == "toy:1" else "&platform=linux/amd64"), {"Image": image, "User": user, "Env": ["HOME=/tmp"], "Cmd": ["sh", "-c", script], "HostConfig": host})
            e.ok("POST", "/containers/job/start"); r = e.wait("job"), e.log("job"); e.ok("DELETE", "/containers/job"); return r
        assert (r := run("cat /built; uname -m; /order")) == (0, "x86_64\nx86_64\n0 wrong, signal 11, avx2 42"), r
        assert run("/order crash")[0] == 139 and run("sh -c 'kill -KILL $$'; exit $?")[0] == 137
        assert run("uname -m", "toy:1") == (0, "aarch64")
        # Translations are kept, also for a new container of someone who isn't root, and after switching off and on again. Rosetta needs a HOME for it.
        def compile(**host):
            t = time.monotonic(); assert run("cd /tmp; echo 'int x;' > a.c; for i in 1 2 3 4 5 6 7 8 9 10; do gcc -c a.c; done", user="1000", **host)[0] == 0
            return (time.monotonic() - t) * 100
        without = compile(Binds=["/tmp:/dev/rosetta"]); compile(); a = compile()
        e.stop(); e.start(); until(lambda: e.said().count("On after") == 2); b = compile()
        print(f"  gcc for Intel takes {a:.0f} ms, {b:.0f} ms after a restart, and {without:.0f} ms when nothing is kept"); assert max(a, b) < without * 0.8


def weigh():
    with Engine(4096, 600) as e:
        e.image(); vm = e.vm(); time.sleep(3); print(f"  no containers: {footprint(vm):.0f} MB, and {footprint(e.p.pid):.0f} MB for the engine")
        def cpu(pid):
            t = subprocess.run(["ps", "-o", "cputime=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            return sum(float(x) * 60 ** i for i, x in enumerate(reversed(t.split(":"))))
        a = cpu(vm), cpu(e.p.pid); time.sleep(10); b = cpu(vm), cpu(e.p.pid)
        print(f"  at rest: {(b[0] - a[0]) * 10:.1f}% of a core, and {(b[1] - a[1]) * 10:.1f}% for the engine")
        for i in range(6): e.run(f"toy-{i}", "x=$(head -c 24000000 /dev/zero | tr '\\0' a); while true; do echo tick; sleep 1; done")
        time.sleep(4); print(f"  6 containers with 24 MB each: {footprint(vm):.0f} MB")


def gives_back():
    """When the Mac is short of memory, it gets back what a container has used, while others go on."""
    def packed(pid):
        """How many megabytes of it macOS has packed or put on the disk."""
        o = subprocess.run(["footprint", "--swapped", "-p", str(pid)], capture_output=True, text=True).stdout
        n, unit = re.search(r"^ *[\d.]+ \w+ +([\d.]+) (\w+) .*App-Specific", o, re.M).groups()
        return float(n) * {"B": 0, "KB": 1e-3, "MB": 1, "GB": 1e3}[unit]
    with Engine(2048, 600) as e:
        e.image(); vm = e.vm()
        # Someone who'd notice if the wrong memory was taken.
        e.run("careful", "head -c 100000000 /dev/urandom > /dev/shm/x; a=$(sha256sum /dev/shm/x); while true; do [ \"$(sha256sum /dev/shm/x)\" = \"$a\" ] || exit 9; sleep 0.2; done", ShmSize=200 << 20)
        e.run("big", "head -c 900000000 /dev/urandom > /dev/shm/x; echo ready; sleep 99", ShmSize=1000 << 20); until(lambda: e.log("big") == "ready", 40)
        # The big one had 900 MB, and Linux keeps 384 MB to spare, which may be a part of that.
        most = footprint(vm); e.ok("DELETE", "/containers/big?force=1"); t = time.monotonic()
        while (now := footprint(vm)) > most - 480 and time.monotonic() - t < 45: time.sleep(0.5)
        print(f"  {most:.0f} MB with a big container, and {now:.0f} MB {time.monotonic() - t:.0f} s after it ended")
        # macOS only packs memory when it needs some, and until then there's nothing to give back.
        if now > most - 480:
            assert packed(vm) < 256, "macOS keeps what Linux doesn't need"
            print("  This Mac has enough memory, so NOTHING WAS TESTED here.")
        # Whoever needs much memory all of a sudden gets it.
        e.run("greedy", "for i in $(seq 40); do dd if=/dev/zero of=/dev/null bs=1300M count=1 2>/dev/null || exit 1; done"); assert e.wait("greedy") == 0 and not e.state("greedy")["OOMKilled"]
        time.sleep(1)
        assert e.state("careful")["Running"], "someone's memory has changed"


def starts():
    """The very first start, again and again, while others knock at the door all the time."""
    times, until_ = [], time.monotonic() + 35
    while time.monotonic() < until_:
        with Engine() as e:
            t = time.monotonic()
            with cf.ThreadPoolExecutor(8) as x: assert set(x.map(lambda _: e.ask("GET", "/images/json")[0], range(40))) == {200}
            times.append(time.monotonic() - t); assert e.stop()[0] == 0
    print(f"  {len(times)} good first starts, the slowest took {max(times):.2f} s")


def older():
    """What the engine is made of, but with Linux and Docker from two versions of Alpine ago. It's made once, which takes the internet."""
    old = HOME / "cache/old"
    if not (old / "version").exists():
        shutil.rmtree(old, ignore_errors=True); shutil.copytree(HOME / "out", old)
        subprocess.run([sys.executable, "-I", HOME / "tools/build.py", old, "v3.23"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([old / "engine", "setup", old / "setup", "2048"], check=True, stderr=subprocess.DEVNULL)
        size = int(re.search(r"SETUP OK (\d+)", (old / "setup/run/setup.log").read_text())[1])
        os.truncate(old / "setup/run/disk.img", size); (old / "setup/run/disk.img").rename(old / "system.img"); (old / "version").write_text("0.0.9 old")
    return old


def start(e, out=HOME / "out"):
    """What the app does to have an engine: `engine start`."""
    t = time.monotonic(); r = subprocess.run([out / "engine", "start", *e.args[2:]], capture_output=True, text=True, timeout=60)
    e.took = time.monotonic() - t
    return r.returncode


def status(e): return json.loads(e.ok("GET", "/hemodock"))
def pid(e): return int(subprocess.run(["pgrep", "-f", f"engine run {e.dir}"], capture_output=True, text=True).stdout or 0)


def leave(e):
    """Has the engine end, as the app does, and waits until it's gone."""
    e.ok("POST", "/hemodock/stop"); until(lambda: not pid(e), 40)


def updates():
    """A new version of the app brings another Linux and Docker, and everything that people have stays."""
    old, new = older(), HOME / "out"
    with Engine(out=old) as e:
        e.image(); before = json.loads(e.ok("GET", "/version"))["Version"]
        e.ok("POST", "/volumes/create", {"Name": "keep"}); e.run("writer", "echo kept > /v/x; echo inside > /y; echo said", Binds=["keep:/v"]); e.wait("writer")
        e.run("web", WEB, {80: 18300}, Binds=HOST, RestartPolicy={"Name": "always"}); until(lambda: get(18300) == b"it works\n")
        images = {i["Id"] for i in json.loads(e.ok("GET", "/images/json"))}
        # While a container runs, that's for its owner to say.
        assert start(e, new) == 3 and start(e, old) == 0 and get(18300) == b"it works\n" and e.p.poll() is None
        for out in (new, new):
            e.ok("POST", "/hemodock/stop"); e.p.wait(40) if e.p.poll() is None else until(lambda: not pid(e), 40)
            t = time.monotonic(); assert start(e, out) == 0; until(lambda: get(18300) == b"it works\n"); took = time.monotonic() - t
            now = json.loads(e.ok("GET", "/version"))["Version"]
            assert status(e)["version"] == (new / "version").read_text().strip() and now != before, (before, now)
            assert e.log("writer").startswith("said") and {i["Id"] for i in json.loads(e.ok("GET", "/images/json"))} == images and e.state("web")["Running"]
            # The container goes on with the files that it wrote, and so does a new one from the same image.
            e.ok("POST", "/containers/writer/restart"); e.wait("writer")
            assert b"inside" in e.ok("GET", "/containers/writer/archive?path=/y")
            name = f"reader-{time.monotonic_ns()}"; e.run(name, "cat /v/x", Binds=["keep:/v"]); e.wait(name); assert e.log(name) == "kept"
        print(f"  Docker {before} became {now}, and the website was back {took:.1f} s after the start")
        e.ok("DELETE", "/containers/web?force=1"); leave(e)
    # With nothing running, a new version takes over by itself.
    with Engine(out=old) as e:
        e.image(); assert start(e, new) == 0; e.p.wait(10); assert status(e)["version"] != "0.0.9 old" and b"toy:1" in e.ok("GET", "/images/json"); leave(e)


def alone():
    """The engine lives on its own, whoever started it, and a folder without anything in it is enough."""
    with Engine() as e:
        e.stop(); shutil.rmtree(e.dir / "run"); (e.dir / "run").mkdir(); os.symlink(HOME / "cache" / ("mac-" + os.environ.get("SLOT", "alone")), e.dir / "run/mac")
        with cf.ThreadPoolExecutor(3) as x: assert list(x.map(lambda _: start(e), range(3))) == [0, 0, 0]
        me = pid(e); assert os.getpgid(me) == me and subprocess.run(["ps", "-o", "ppid=", "-p", str(me)], capture_output=True, text=True).stdout.strip() == "1"
        e.image(); print(f"  a new disk takes {os.stat(e.dir / 'run/disk.img').st_blocks * 512 / 1e6:.0f} MB")
        assert start(e) == 0 and e.took < 0.5 and pid(e) == me, "it was started twice"
        # Asking how it is doesn't wake it, and stopping it says goodbye to the containers.
        until(lambda: status(e)["state"] == "off"); time.sleep(0.5); assert e.vm() is None and status(e) == {"version": (HOME / "out/version").read_text().strip(), "state": "off", "running": 0}
        e.run("polite", "trap 'echo bye; exit 3' TERM; while true; do sleep 0.1; done", StopTimeout=5); until(lambda: status(e)["running"] == 1)
        assert status(e)["state"] == "on"; time.sleep(1); leave(e)
        try: e.ask("GET", "/hemodock"); raise AssertionError("someone still answers")
        except ConnectionRefusedError: pass
        assert start(e) == 0 and e.log("polite") == "bye" and e.state("polite")["ExitCode"] == 3
        # Crashed, and started again by the app.
        os.kill(pid(e), signal.SIGKILL); until(lambda: not pid(e)); assert start(e) == 0 and e.log("polite") == "bye"
        # The Mac sleeps, and Linux's clock with it. The engine notices since it hasn't looked at the time itself for so long.
        e.run("clock", "while true; do date +%s > /host/data/new; mv /host/data/new /host/data/now; sleep 0.2; done", Privileged=True, Binds=HOST)
        late = lambda: time.time() - int(e.ok("GET", "/containers/clock/archive?path=/host/data/now")[512:530].split(b"\n")[0])
        e.run("slow", "date -s @$(($(date +%s) - 5000))", Privileged=True); e.wait("slow"); time.sleep(1); assert 4990 < late() < 5010, late()
        os.kill(pid(e), signal.SIGSTOP); time.sleep(6); os.kill(pid(e), signal.SIGCONT)
        print(f"  after waking up, Linux knows the time again within {until(lambda: abs(late()) < 3):.1f} s"); leave(e)
        size = os.stat(e.dir / "run/disk.img").st_blocks * 512 / 1e6; assert size < 60, f"the disk takes {size:.0f} MB"


# Writes down each time that the engine tells the drive to write everything down.
SAVES = """#include <fcntl.h>
#include <stdarg.h>
#include <stdlib.h>
#include <unistd.h>
static int f(int fd, int what, ...) {
  va_list l; va_start(l, what); void *x = va_arg(l, void *); va_end(l);
  int r = fcntl(fd, what, x);
  if (what == F_FULLFSYNC) { int o = open(getenv("SAVES"), O_WRONLY | O_APPEND | O_CREAT, 0600); write(o, r ? "-" : "+", 1); close(o); }
  return r;
}
__attribute__((used, section("__DATA,__interpose"))) static struct { void *a, *b; } i = {(void *)f, (void *)fcntl};
"""

# What a container may do and sees, whatever started it.
CAGE = """grep -E '^(Cap|Seccomp:|NoNewPrivs|Uid|Gid|Groups)' /proc/self/status; ulimit -a; cat /proc/self/oom_score_adj /proc/1/cgroup
awk '{ print $2, $3, $4 }' /proc/mounts | grep -v '^/ ' | sed 's/lowerdir.*//; s/inode64,*//' | sort; ls -l /dev | awk '{ print $1, $3, $4, $NF }'; ls /proc/self/ns; env | sort | grep -v HOSTNAME
for f in /proc/kcore /proc/keys /proc/timer_list /sys/firmware; do echo $f $(head -c 1 $f 2>&1 | wc -c) $(ls $f 2>&1 | head -3); done; for f in /proc/sys/kernel/x /proc/sysrq-trigger /sys/x /proc/bus/x; do (echo > $f) 2>&1; done
cd /sys/fs/cgroup; cat memory.max memory.swap.max cpu.max pids.max cpu.weight; mkdir x 2>&1; mount -t tmpfs t /mnt 2>&1; unshare -n true 2>&1; ls /proc/self/fd | wc -l; id; pwd; tty"""


def fast():
    """What makes containers start sooner and copy faster changes nothing else."""
    with tempfile.TemporaryDirectory(dir=HOME / "run") as d:
        pathlib.Path(d, "s.c").write_text(SAVES); subprocess.run(["cc", "-dynamiclib", "-o", f"{d}/s.dylib", f"{d}/s.c"], check=True)
        saves = pathlib.Path(d, "saves"); extra = {"DYLD_INSERT_LIBRARIES": f"{d}/s.dylib", "SAVES": str(saves)}
        os.environ.update(extra); e = Engine(2048, 60)
        for k in extra: del os.environ[k]
        with e:
            # Until macOS answers names, the engine does. When another virtual computer runs, that's over at once, so this asks it directly too.
            e.image()
            def said(script, **k):
                e.run("one", script, **k); e.wait("one"); r = e.log("one"); e.ok("DELETE", "/containers/one"); return r
            t = time.monotonic(); r = said("nslookup example.com"); t = time.monotonic() - t; assert r.count("Name:") > 1, r
            print(f"  the first name took {t:.2f} s with its container"); assert t < 1
            own = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip() + ".local"  # this Mac would answer at once
            r = said("chroot /host sh -c 'nslookup example.org 127.0.0.53; nslookup -type=a nothing.invalid 127.0.0.53; timeout 1 nslookup -type=a OWN 127.0.0.53; echo $?'".replace("OWN", own), Binds=HOST, NetworkMode="host")
            assert r.count("Name:") > 1 and "NXDOMAIN" not in r and "143" in r.splitlines(), r
            until(lambda: "127.0.0.53" not in said("cat /host/run/mac.conf", Binds=HOST)); time.sleep(6)
            r = said("chroot /host sh -c 'netstat -lun; nslookup example.org'", Binds=HOST, NetworkMode="host"); assert "127.0.0.53" not in r and r.count("Name:") > 1, r
            # Who comes in right after Docker's answer isn't too early, also on a connection that was used before.
            c = http.client.HTTPConnection("docker"); c.sock = socket.socket(socket.AF_UNIX); c.sock.connect(e.sock)
            for i in range(30):
                e.ok("POST", "/containers/create?name=web", {"Image": "toy:1", "Cmd": ["nc", "-lk", "-p", "80", "-e", "echo", "hi"], "ExposedPorts": {"80/tcp": {}}, "HostConfig": {"PortBindings": {"80/tcp": [{"HostPort": "18280"}]}}})
                if i % 2: e.ok("POST", "/containers/web/start")
                else: c.request("GET", "/_ping"); c.getresponse().read(); c.request("POST", "/containers/web/start"); r = c.getresponse(); r.read(); assert r.status == 204
                socket.create_connection(("127.0.0.1", 18280), 1).close()
                if i == 29: e.ok("POST", "/containers/web/restart?t=0"); socket.create_connection(("127.0.0.1", 18280), 1).close()
                e.ok("DELETE", "/containers/web?force=1"); until(lambda: get(18280) == b"")
            # Both of the programs that can start containers build the same cage. What differs: crun lets nobody write to the empty files
            # that hide some of Linux's own, and has a /dev/core.
            assert json.loads(e.ok("GET", "/info"))["DefaultRuntime"] == "crun"
            for how in ({}, {"CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges"], "ReadonlyRootfs": True}, {"Privileged": True}, {"Memory": 64 << 20, "NanoCpus": 5 * 10 ** 8, "PidsLimit": 50, "CapAdd": ["NET_ADMIN"], "Tmpfs": {"/x": "size=1m"}, "Ulimits": [{"Name": "nofile", "Soft": 99, "Hard": 100}], "Init": True, "ShmSize": 1 << 20},
                        {"SecurityOpt": ["seccomp=unconfined"], "IpcMode": "host", "PidMode": "host", "NetworkMode": "none"}):
                a, b = (said(CAGE, Runtime=r, **how).splitlines() for r in ("runc", "crun")); same = lambda x: sorted(re.sub(r"[0-9a-f]{64}|pts/\d+|(?<= tmpfs )r[ow],nosuid,size=65536k.*|(?<=^/sys/firmware tmpfs ).*|(?<=0::/)[./]+", "", l) for l in x if l != "lrwxrwxrwx root root /proc/kcore")
                assert len(a) > 60 and same(a) == same(b), (how, "\n".join(sorted(set(same(a)) ^ set(same(b)))))
            e.run("full", "x=$(head -c 90000000 /dev/zero | tr '\\0' a); echo survived", Memory=64 << 20, MemorySwap=64 << 20); assert e.wait("full") == 137 and e.state("full")["OOMKilled"], e.state("full")
            e.run("old", "sleep 99", Runtime="runc")
            for x in ("pause", "unpause", "restart?t=0", "kill"): e.ok("POST", f"/containers/old/{x}")
            e.run("new", "trap 'echo bye; exit 3' TERM; echo hi; while :; do sleep 0.1; done"); until(lambda: e.log("new") == "hi")
            e.ok("POST", "/containers/new/pause"); assert e.state("new")["Paused"]; e.ok("POST", "/containers/new/unpause")
            x = json.loads(e.ok("POST", "/containers/new/exec", {"Cmd": ["sh", "-c", "id -u; pwd; exit 5"], "User": "7", "WorkingDir": "/etc", "AttachStdout": True}))["Id"]
            assert e.ok("POST", f"/exec/{x}/start", {"Detach": False})[8:].startswith(b"7\n") and json.loads(e.ok("GET", f"/exec/{x}/json"))["ExitCode"] == 5
            e.ok("POST", "/containers/new/update", {"Memory": 99 << 20, "MemorySwap": 99 << 20}); e.ok("POST", "/containers/new/stop"); assert e.wait("new") == 3 and e.log("new").split() == ["hi", "bye"]
            # Much at once, whole both ways, with readers that are slow, and with some that leave in the middle.
            data = os.urandom(1 << 20) * 200; want = hashlib.sha256(data).hexdigest().encode()
            e.run("echo", "exec nc -lk -p 80 -e cat", {80: 18281}); until(lambda: get(18281, send=b"x") == b"x")
            def there_and_back(slow):
                h, n = hashlib.sha256(), 0
                with socket.create_connection(("127.0.0.1", 18281)) as s:
                    s.settimeout(30); w = threading.Thread(target=lambda: (s.sendall(data), s.shutdown(socket.SHUT_WR))); w.start()
                    while b := s.recv(1 << 20):
                        h.update(b); n += len(b)
                        if slow and n % 7 == 0: time.sleep(0.01)
                    w.join()
                return h.hexdigest().encode()
            t = time.monotonic()
            for _ in range(8):
                with cf.ThreadPoolExecutor(3) as x: assert set(x.map(there_and_back, (False, True, False))) == {want}
            t = time.monotonic() - t; print(f"  4.8 GB there and back in {t:.1f} s"); assert t < 20, "something waits"
            for _ in range(20):
                with socket.create_connection(("127.0.0.1", 18281)) as s:
                    s.settimeout(10); w = threading.Thread(target=s.sendall, args=(data[:9 << 20],)); w.start(); n = 0
                    while n < 8 << 20: n += len(s.recv(1 << 20))
                    w.join()
            assert get(18281, send=b"y") == b"y"
            # A program that never stops talking hears that its visitor left.
            e.run("talker", "exec nc -lk -p 80 -e yes", {80: 18280}); talks = lambda: "yes" in str(json.loads(e.ok("GET", "/containers/talker/top"))["Processes"]).replace("-e yes", "")
            time.sleep(0.5)
            with socket.create_connection(("127.0.0.1", 18280)) as s:
                n = 0
                while n < 50 << 20: n += len(s.recv(1 << 20))
                assert talks()
            until(lambda: not talks(), 5); e.ok("DELETE", "/containers/talker?force=1")
            until(lambda: len([l for l in subprocess.run(["ps", "-M", str(e.p.pid)], capture_output=True, text=True).stdout.splitlines()]) < 45, 10)
            # What's saved is on the drive for good within a few seconds, and nothing bothers the drive when there's nothing new.
            e.ok("DELETE", "/containers/echo?force=1"); time.sleep(6); n = len(saves.read_text())
            time.sleep(7); quiet = len(saves.read_text()) - n; assert quiet == 0, f"{quiet} for nothing"
            said("echo new > /new"); until(lambda: len(saves.read_text()) > n, 5); time.sleep(6); n = len(saves.read_text())
            assert e.stop()[0] == 0 and len(saves.read_text()) > n and "-" not in saves.read_text(), saves.read_text()
            print(f"  the drive was told to write everything down {len(saves.read_text())} times")


def strange():
    """A disk with something else on it is never formatted, and what can't work says so."""
    with Engine() as e:
        e.stop(); d = e.dir / "run/disk.img"
        with open(d, "r+b") as f: f.truncate(0); f.seek(500_000); f.write(b"mine"); f.truncate(1 << 30)
        assert start(e) == 0; until(lambda: not pid(e), 60)
        said = (e.dir / "run/engine.log").read_text(); assert "Linux doesn't start" in said and "can't use the disk" in (e.dir / "run/run.log").read_text(), said
        b = d.read_bytes(); assert b[500_000:500_004] == b"mine" and len(b.strip(b"\0")) == 4, "it changed the disk"
        # One that can't be read in full isn't taken for a new one, even if all that comes out is zeros.
        with open(d, "r+b") as f: f.truncate(0); f.truncate(512 << 10)
        assert start(e) == 0; until(lambda: not pid(e), 60); assert not d.read_bytes().strip(b"\0"), "it formatted a disk that it couldn't read"
        r = subprocess.run([HOME / "out/engine", "start", "/dev/null/x"], capture_output=True, text=True); assert r.returncode == 1 and "Can't use" in r.stderr, r


if __name__ == "__main__":
    (HOME / "run").mkdir(exist_ok=True)  # some tests play in there, and a fresh copy of the code doesn't have it
    tests = {t.__name__: t for t in (containers, folders, burst, ports, network, home, ways, ends, sleeps, comes_back, starts, intel, weigh, gives_back, updates, alone, fast, strange)}
    if len(sys.argv) == 2:
        began = time.monotonic(); tests[sys.argv[1]](); print(f"pass {sys.argv[1]} ({time.monotonic() - began:.0f} s)"); sys.exit()
    # Two at a time, each with a network address of its own. With the same one, what's meant for one Linux ends up at the other.
    lanes = queue.Queue(); lanes.put("1"); lanes.put("2")
    def job(n):
        lane = lanes.get()
        try: return subprocess.run([sys.executable, "-I", __file__, n], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=os.environ | {"SLOT": os.environ.get("SLOT", "test") + "-" + lane})
        finally: lanes.put(lane)
    with cf.ThreadPoolExecutor(2) as x:
        jobs = [x.submit(job, n) for n in sys.argv[1:] or tests]
        for j in cf.as_completed(jobs): print(j.result().stdout if not j.result().returncode else "FAIL " + j.result().stdout, end="", flush=True)
    sys.exit(any(j.result().returncode for j in jobs))
