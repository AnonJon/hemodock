# Hemodock's engine

A small Linux with Docker in it, for Macs with an Apple chip. The Hemodock app brings it along.

**This is an early version.** It has only run on one Mac, an M1 Pro with macOS 27. [What hasn't been tested
yet](../README.md#not-tested-yet) is the same as for the app: other Macs and older macOS, the Mac's sleep, a power cut, changing networks, macOS's
question about the local network, external and network disks, and running for many hours.

In this folder:

```sh
tools/make.sh                      # downloads Alpine Linux, checks its signatures, and makes everything in out
out/engine start ~/try             # Docker answers at ~/try/run/docker.sock about a second later
DOCKER_HOST=unix://$HOME/try/run/docker.sock ../hemodock
curl -X POST --unix-socket ~/try/run/docker.sock http://docker/hemodock/stop
```

`engine start FOLDER [MEGABYTES] [SECONDS]` takes the most memory that Linux may use (4096), and how long it stays on without work (30). It
returns once the engine runs on its own. `engine run` is the engine itself: it stays until someone stops it. The folder can be new.

**What's where.** `out` has all that the engine is made of, and nothing in there ever changes: the program, the kernel, and Linux with Docker
as one packed file, 92 MB instead of 200, from which Linux starts just as fast. The folder has all that people keep. Its `run/disk.img` can
grow to 256 GB, but only takes up what's in it, 15 MB at first. An empty disk is formatted by the first start, without the internet and in
less than 0.1 seconds. A disk with anything else on it never is. Time Machine leaves the disk out.

**Updates.** A new version is a new `out`. Containers, images and volumes stay, since they aren't in there. `engine start` replaces an engine
from another version by itself, unless containers run in it: then it leaves it alone and returns 3. Going back to an older Docker isn't
something that Docker promises to survive. Containers made from this version on also need `crun`, which engines from before don't have.

**Questions.** `GET /hemodock` at the socket tells which build runs, how it is and how many containers run, without waking it.
`POST /hemodock/stop` stops the containers and ends the engine.

**Sleep of the Mac.** Linux's clock stands still while the Mac sleeps. The engine is made to notice
when it wakes up, and to set it right, but no test has put a Mac to sleep yet.

**Ports.** What a container publishes is open at `localhost` as long as it runs, for TCP and UDP, and only programs on this Mac can use it.
That's safer than Docker's own habit, which is to open every port to the whole network, and `docker ps` shows it as `127.0.0.1:8080`. Whoever
wants others to come in says so for each port, with `-p 0.0.0.0:8080:80`, and the engine writes that down. The address of one of the
Mac's own networks, as in `-p 192.168.1.5:8080:80`, isn't known inside, so Docker refuses it. A port that another program has stays theirs:
the engine says so, and opens it when they leave. Docker's answer to who starts a container waits until its ports are open, a few
milliseconds, so nobody comes too early.

Connections go straight to Linux's own address, and there through Docker's own helper, `docker-proxy`. Going around the helper would be three
times slower: macOS sends pieces of up to 64 KB, and to pass them on to a container Linux would have to cut up each one. If the straight way
doesn't work, connections take a slower one by themselves, for example when macOS keeps the engine off the local network. The engine
remembers that for each port, so one never slows down the others. macOS asks about the local network when an app started the engine,
and not the Terminal. That hasn't been tried yet. UDP only has the straight way. A container sees every visitor as the first address
of its own network, such as `172.17.0.1`, and not who they really are.

**The Mac, from a container.** `host.docker.internal` and `gateway.docker.internal` are this Mac, including programs that only listen at
`localhost`, as with Docker Desktop. So a container can use everything on this Mac that has a port and asks for no password. The ports that
other containers publish can also be reached at `172.17.0.1`. UDP only reaches programs that listen at every address. A call to a port where
nobody listens is accepted first, and then cut off.

All other names are asked of the Mac each time, so they follow its network and VPN. When no other virtual computer runs, macOS takes a
second or two after a start before it answers the first one. Until then the engine asks what every program on the Mac asks, so its VPN
counts there too. Only names in the local network, such as `printer.local`, have to wait. The name server has port 53 at 192.168.65.254
inside, so a container can't be published at `0.0.0.0:53`, but at `53` it can.

**Folders.** The Mac's `/Users`, `/Volumes`, `/tmp` and `/private/var/folders` are at the same places in Linux, so `-v ~/x:/x` works. A
folder that doesn't exist yet is made. A program that waits for changes hears of those made on the Mac too, in all folders that running
containers use, and also when there are so many at once that macOS gives up on telling about each. `guest/mac.c`, a small module for the
kernel, does that, and corrects what Linux remembers about these files. When a single
file is mounted, as in `-v ./a.conf:/a.conf`, and a program saves it by putting a new file in its place, the container can't open it any
more until it's restarted; with the folder around it that doesn't happen. `chown` seems to work but changes nothing: every file belongs to
this user on the Mac, and in a container to whoever asks. What's outside of these places, such as `/opt`, is Linux's own: `-v /opt/x:/x`
doesn't find the Mac's, and Docker makes an empty folder in Linux instead. What's put there stays in `/opt`, `/srv`, `/home`, `/mnt` and `/media`;
anywhere else, it's gone when Linux switches off. Small files are still slower than on Linux's own disk, so `node_modules` is better off in a
volume.

Since macOS 27 the engine serves these folders itself, which is two to four times as fast as Apple's own way for small files, and a program
hears of a change in 2 milliseconds instead of 20. Linux and `host/folders.c` write into the same memory, and while there's something to do,
both look at it all the time instead of waking each other up. That takes up to a whole core of the Mac while a container works with many
files, and nothing after that. `host/notice.c` watches what programs in containers watch. Good to know:

- What a container writes is on the Mac at once, and `fsync` does what it does for programs on the Mac: the file is handed to the disk, but
  the disk may still have it in its own memory when the power fails.
- Locks hold between all containers, but programs on the Mac don't see them.
- Before macOS 27, Apple's own way is used, and all else is the same, except that a container which starts within a second after its folder
  was deleted and made again may get the old, empty one.

A container only sees what it's given, and nobody in Linux can open the engine's own folder with the disk in it. But Linux itself can use
everything there that this user can, so a container that's `--privileged`, or gets `/` or Docker's socket, can too. And who breaks out of a
container has these folders, and not only Linux.

**Sleep.** When no container has run and nobody has worked with Docker for 30 seconds, Linux switches itself off and the Mac gets all of
its memory back. The next request switches it on again, which takes about a second. Asking for the list of containers doesn't, so an open
Hemodock can stay open: the engine answers that from what it wrote down before.

**Memory while containers run.** macOS keeps all memory that Linux ever touched, also after it's free again. When the Mac runs short, it
packs memory that nobody has used for a while, and the engine takes that as the sign to help: Linux hands over its free memory for less
than a second, except for 384 MB, and macOS is told to forget what's in there. What was packed is the Mac's again at once, and the rest is
only zeros then, which take nearly no room as soon as macOS packs them. Activity Monitor may go on counting those. As long as the Mac has
enough memory, nothing happens. If a container needs the memory at that very moment, Linux takes it back before it would end any program.
This needs macOS 27.

**Network.** Each engine keeps one network identity in `run/mac`. macOS has about 250 addresses for all virtual computers together and gives
each away for an hour, so a new identity at every start would use them up.

**Limits.** By itself, Linux lets a program open 4,096 files and have 65,530 areas of memory, which is too little for many databases. Containers
here may have 1,048,576 of both, as with other Docker apps for the Mac, and may watch as many files. Docker's own way to UDP ports keeps about
35 KB for each address that sent something in the last 90 seconds, and loses some messages when thousands of new ones come each second.

**Starting containers.** `crun` does it instead of Docker's usual `runc`, which takes about 15 ms longer for each one. Both come from Alpine,
and a test compares what a container may do and sees with either. `docker run --runtime runc` still works, containers from before keep it, and
so do the steps of builds.

**Saving.** What a program saves is on the Mac's drive when it goes on, but the drive may still have it in its own memory only. That's how
`fsync` works on a Mac. Making the drive write it down takes 13 to 27 ms, so the engine doesn't ask for it each time, but every 2 seconds as
long as something changes, and when Linux switches off. If Linux or the engine crashes, nothing that was saved is lost. If the power fails, the
last 2 or 3 seconds may be, also when a program was told that they're safe, and what's from then can be there only in part. No test here has
cut the power.

**Intel.** `docker run --platform linux/amd64` works, and so do builds for it, through Apple's Rosetta. If the Mac doesn't have that, all
else works, and the engine says how to install it. Rosetta's daemon keeps translations on the disk, up to about 2 GB, so programs start
faster the second time. For that, every container gets a `/dev/rosetta`, which `guest/runc.sh` adds. Good to know:

- When a container's first program calls `abort` or meets an illegal instruction, Rosetta hangs at full speed. `--init` prevents that.
- Programs for 32-bit Intel don't run, and `gdb` and `strace` don't work properly on Intel programs.
- Rosetta leaves small files in `~/.cache/rosetta`, also in images that are built. Where it can't write those, nothing is kept.
- `docker buildx ls` doesn't list `linux/amd64`, although builds for it work: Rosetta needs `/proc`, and Docker's check doesn't have it.

- `host` runs the virtual computer. `rules.blood` decides, `main.blood` acts, and `mac.m` has what only Apple's own language can do.
  `folders.c` serves the Mac's folders to Linux, and `notice.c` hears of changes in them.
- `guest` is what runs inside Linux.
- `blood test` in `host` checks the decisions, and `tools/live.py` checks the real thing in throwaway folders, in 5 minutes. It
  needs the internet, and ports 981, 18060 to 18065, 18070 to 18072, 18080 to 18087, 18090, 18095, 18260 to 18281 and 18300. For the update it makes an
  engine with an older Docker once, in `cache/old`.
- `out/packages.txt` lists the programs in Linux with their licences, and `out/origins.txt` where the source code of each one is. Several are
  under the GPL, so whoever gives the app to others has to offer their source code too. `mac/sources.py` collects it for that.

Linux starts with `init_on_alloc=0`. Otherwise it would fill the memory that it hands over with zeros first, and so have macOS unpack all of
it. That setting is only a second line of defence against mistakes in Linux itself, and it's off in Linux unless someone turns it on, as Alpine does.

What was tried for memory and doesn't work: Apple's own memory balloon (macOS ignores it, and Linux touches even more memory for it), adding
memory from a device of our own (it can be taken back completely, but the virtual computer crashes when a program runs from there, and disks
can't use it), saving the whole machine and starting it again (all memory counts as used then), and `init_on_free=1` (Linux touches all
memory at the start).
