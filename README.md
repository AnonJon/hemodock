# Hemodock

**Docker for your Mac, 16 times smaller than Docker Desktop and over 15 times faster at copying data.** It's free
and open source, also at work, and needs no account. Written in [Blood](https://blood-lang.org).

| | Hemodock | Docker Desktop | |
|---|---|---|---|
| Size on your Mac | **136 MB** | 2.2 GB | 16 times smaller |
| Download | **94 MB** | 577 MB | 6 times smaller |
| Memory when nothing runs, asleep | **87 MB** | 560 MB | 6 times less |
| Memory when nothing runs, awake | **0.6 GB** | 1.3 GB | half |
| Copy from a container to the Mac | **4,880 MB/s** | 214 MB/s | 23 times faster |
| Copy from the Mac to a container | **3,650 MB/s** | 233 MB/s | 16 times faster |
| Start and remove a container | **0.07 s** | 0.13 s | twice as fast |
| First container after sleep | **1.1 s** | 2.0 s | 1.9 times faster |

Heavy work inside a container and writing to its disk are about as fast in both. [How this was measured](#how-it-was-measured)

![Hemodock with made-up containers](docs/hemodock.png)

It shows your containers, their logs and what they use. It can start and stop them, and clean up the disk.

## Install

On a Mac with an Apple chip (M1 or newer) and macOS 15 or newer, paste this in a terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/AnonJon/hemodock/main/install.sh | sh
```

It downloads 94 MB, checks it and puts Hemodock in Applications, without asking for your password.
It takes up 136 MB there. Run it again to update.

## Which Docker

Hemodock comes with an engine of its own: a small Linux with Docker in it. It also works with the
Docker that you have already. If there's one, Hemodock shows that. If not, it asks which one you
want. You can change that at any time, under Engine.

**Hemodock's engine** has its own containers, images and volumes. When no container runs, it sleeps
and gives its memory back, and it wakes up in about a second when you need it. Containers go on
running when you close the window, unless you choose otherwise. If you update Hemodock, everything
in it stays. It keeps all of that in `~/Library/Application Support/Hemodock`, which Time Machine
leaves out. The disk in there looks like 256 GB, which is the most it can grow to, but only takes up
what's in it.

**The Docker you have** can be OrbStack, Docker Desktop or Colima. So far only OrbStack has been
tried. Hemodock never starts it, stops it or changes its settings.

Whichever you choose, the `docker` command goes on using the Docker that it used before. When you
press “Add the context”, it also knows Hemodock's engine by name: `docker --context hemodock ps`.
Hemodock doesn't bring that command itself.

In Hemodock's engine, a container's port is only open to this Mac. That's safer than Docker's own habit,
which is to open it to the whole network. To let your phone or another computer in, ask for it:
`docker run -p 0.0.0.0:8080:80 …`

When you open a container's port for the first time, macOS may ask whether Hemodock may find devices
on the local network. The small Linux counts as one. If you say no, UDP ports don't
work and large downloads from your containers are slower. Everything else works.

To remove Hemodock, stop its engine under Engine, quit it, and delete it from Applications. What its
containers, images and volumes hold goes when you delete `~/Library/Application Support/Hemodock`.

The app isn't signed with an Apple developer account. If you download the zip with a browser instead,
macOS blocks it until you allow it in System Settings, under Privacy & Security.

## What it does

- Lists the containers, grouped by Compose project, and keeps the list up to date.
- Starts, stops, restarts and resumes them. A slow one doesn't hold up the others.
- Deletes stopped ones, after asking. It never deletes a running one, and leaves its image and volumes.
- Shows how much processor time and memory each one uses, every 2 seconds or so. 100% is one processor
  kept busy.
- Shows what fills the disk: images, volumes and the build cache. It deletes only what you pick, after
  asking, and nothing that a container needs. Volumes hold data, so you can only pick them one by one.
- Shows a container's log live, starting with its last 5,000 lines. It keeps up to 50,000.
- Searches the log as you type.
- Goes on by itself when a container, or Docker, comes back.

| Key | |
| --- | --- |
| ⌘F | search the log |
| Esc | close the question or the open line, clear the search, or pick nothing |
| ↑ ↓ | previous or next container |
| Page Up, Page Down | scroll the log |
| End | go to the newest line |

Click a line to see all of it, with its time. Lines over 8,192 bytes are cut.

![The disk page](docs/disk.png)

Images share parts, so deleting one frees less than its size. Hemodock says how much comes free at
least. If another Docker takes over before you say yes, nothing is deleted from that one.

If other programs count on an image that no container uses, Docker doesn't know that, and
neither does Hemodock.

## Build it

With Blood 0.0.19:

```sh
blood build hemodock.main --release -o hemodock
./hemodock
```

`./hemodock --demo` shows made-up containers, without Docker.

Built like this it has no engine. `engine/tools/make.sh` builds [the engine](engine), which takes the internet
and Apple's developer tools for macOS 27. Set `HEMODOCK_ENGINE` to the full path of `engine/out` to use it, and `HEMODOCK_HOME` to keep everything
in another folder than usual.

It looks for Docker where OrbStack, Docker Desktop and Colima put it. Set `DOCKER_HOST` to use another
one. That only works for a Docker on this computer (`unix://...`).

## Work on it

`docker` talks to Docker and knows nothing about windows. Only [`act.blood`](docker/act.blood) in it changes
anything. `app` is the window. [`engine`](engine) is the small Linux with Docker in it, and is built and
tested on its own. The tests use a pretend Docker, never yours:

```sh
blood test --release
```

`mac/bundle.sh` packs the app with its engine, which has to be built before, and `python3
mac/install_test.py` then tries `install.sh` on it, in a temporary folder. `python3
mac/engine_test.py` tries the app itself with its engine: it opens the window a few times, for some
seconds each.

To release a new version, change it in `docker/package.blood`, `app/package.blood` and `app/main.blood`, and build
the engine with `engine/tools/make.sh VERSION`. GitHub's machines can't do that, since they can't run Linux
inside themselves.

## How it was measured

On one MacBook Pro with an M1 Pro and 16 GB of memory: Docker Desktop 4.103.0 with its normal settings on 24 December
2026, and Hemodock 0.1.0 on macOS 27 a day later. The Mac was busy and short of memory both times, so take small
differences lightly.

- **Speed:** the middle one of several rounds. Copying means 1 GB through a port at `localhost`.
- **Memory:** both with their window open. Of Hemodock's 87 MB asleep, 77 MB are the window. Docker Desktop's memory and
  its time after sleep are from single measurements.
- **Not compared yet:** files in the Mac's folders, Intel containers and battery use.
- **What Docker Desktop has and Hemodock doesn't:** Kubernetes, extensions, a terminal in the window, support
  for companies, and versions for Windows and Linux, for example.

## License

MIT
