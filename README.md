# Hemodock

**Docker for your Mac, 8 times smaller than Docker Desktop and over 15 times faster at copying data.** It's free
and open source, also at work, and needs no account. Written in [Blood](https://blood-lang.org).

| | Hemodock | Docker Desktop | |
|---|---|---|---|
| Size on your Mac | **272 MB** | 2.2 GB | 8 times smaller |
| Download | **138 MB** | 577 MB | 4 times smaller |
| Memory when nothing runs, asleep | **87 MB** | 560 MB | 6 times less |
| Memory when nothing runs, awake | **0.6 GB** | 1.3 GB | half |
| Copy from a container to the Mac | **4,880 MB/s** | 214 MB/s | 23 times faster |
| Copy from the Mac to a container | **3,650 MB/s** | 233 MB/s | 16 times faster |
| Start and remove a container | **0.07 s** | 0.13 s | twice as fast |
| First container after sleep | **1.1 s** | 2.0 s | 1.9 times faster |

Heavy work inside a container and writing to its disk are about as fast in both. [How this was measured](#how-it-was-measured)

**This is an early version.** It has only run on one Mac so far, so keep a copy of any data you can't lose.
[What hasn't been tested yet](#not-tested-yet)

![Hemodock with made-up containers](docs/hemodock.png)

It shows your containers, their logs and what they use. It can start and stop them, and clean up the disk.

## Install

On a Mac with an Apple chip (M1 or newer) and macOS 15 or newer, paste this in a terminal:

```sh
curl -fsSL https://raw.githubusercontent.com/AnonJon/hemodock/main/install.sh | sh
```

It downloads 138 MB, checks it and puts Hemodock in Applications, without asking for your password.
It takes up 272 MB there.

**Updates** come from GitHub. Hemodock looks for a newer version when it opens and every 4 hours, and shows it in the
menu. It only installs one when you say so, and only if it's signed with Hemodock's own key. If something goes wrong,
the version you have stays. GitHub sees your internet address when Hemodock looks, as with any website. You can switch that
off under Updates. Running the line above again updates it too.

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
press “Connect”, it also knows Hemodock's engine by name: `docker --context hemodock ps`.

**The `docker` command** comes along too, with `docker compose` and `docker buildx`, straight from Docker. To use
them in every terminal, paste this in one. It asks for your password, and leaves what's there already alone:

```sh
sudo /Applications/Hemodock.app/Contents/Resources/docker/link
```

In Hemodock's engine, a container's port is only open to this Mac. That's safer than Docker's own habit,
which is to open it to the whole network. To let your phone or another computer in, ask for it:
`docker run -p 0.0.0.0:8080:80 …`

When you open a container's port for the first time, macOS may ask whether Hemodock may find devices
on the local network. The small Linux counts as one. If you say no, UDP ports don't
work and large downloads from your containers are slower. Everything else should work, but nobody has
tried that yet.

To remove Hemodock, stop its engine under Engine, quit it, and delete it from Applications. What its
containers, images and volumes hold goes when you delete `~/Library/Application Support/Hemodock`. If you
use its `docker` command in every terminal, undo that first:
`sudo /Applications/Hemodock.app/Contents/Resources/docker/link remove`

The app isn't signed with an Apple developer account. If you download the zip with a browser instead,
macOS blocks it until you allow it in System Settings, under Privacy & Security.

## What it does

- Lists the containers, with those of a Compose project folded together. A click on the project opens it or
  folds it away.
- Starts, stops, restarts and resumes them, one by one or a whole project at once. A slow one doesn't hold up
  the others. A project's containers all start at the same time, not in the order of its Compose file.
- Deletes stopped ones, or a whole stopped project, after asking. It never deletes a running one, and leaves its image and volumes.
- Shows what a container is on its Info tab: its image, its addresses, its ports, and its volumes and
  folders. A click on a port, or on the link button in the list, opens it in the browser.
- Opens a shell in a running container on its Terminal tab, with colors, the mouse, and programs that fill the screen, such
  as `vim` and `top`. It stays open while you look at other containers, up to 8 at once, and ends when you close Hemodock. Some
  containers come without a shell, and then it says so.
- Opens one in your Mac's own Terminal too, with the Terminal ↗ button.
- Shows how much processor time and memory each one uses, every 2 seconds or so. 100% is one processor
  kept busy. The Stats tab has graphs of the last 5 minutes, or since Hemodock opened.
- Shows what fills the disk, with a page each for images, volumes and the build cache. It deletes only what you pick, after
  asking, and nothing that a container needs. Volumes hold data, so you can only pick them one by one.
- Shows a container's log live on the Logs tab, starting with its last 5,000 lines. It keeps up to 50,000.
- Searches the log as you type.
- Makes room when you need it: the button next to the name shrinks the menu to its icons, and Hemodock
  remembers that. In a narrow window the menu is always small.
- Goes on by itself when a container, or Docker, comes back.

| Key | |
| --- | --- |
| ⌘F | go to the log and search it |
| ⌘C, ⌘V, ⌘F | in a shell: copy, paste and search it. All keys without ⌘ go to the shell |
| ⌃⌘S | make the menu small, or wide again |
| Esc | close the question or the open line, clear the search, or pick nothing |
| ↑ ↓ | previous or next container |
| Page Up, Page Down | scroll the log |
| End | go to the newest line |

Click a line to see all of it, with its time. Lines over 8,192 bytes are cut.

![The page with the images](docs/images.png)

Images share parts, so deleting one frees less than its size. Hemodock says how much comes free at
least. If another Docker takes over before you say yes, nothing is deleted from that one.

If other programs count on an image that no container uses, Docker doesn't know that, and
neither does Hemodock.

## Not tested yet

Hemodock and its engine have only run on one MacBook Pro with an M1 Pro and macOS 27. Nobody has tried these yet:

- **Other Macs and older macOS.** It's made for macOS 15 and newer. Before macOS 27, files in the Mac's folders are
  slower, and memory only comes back when the engine sleeps.
- **The Mac going to sleep** and waking up while containers run.
- **A power cut.** What was saved in the last 2 or 3 seconds may be lost.
- **Changing networks:** turning a VPN on or off, or moving to another Wi-Fi.
- **macOS's question about the local network,** and what happens if you say no.
- **Folders on external or network disks.**
- **Running for many hours** without a break.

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

`docker` talks to Docker and knows nothing about windows. Only [`act.blood`](docker/act.blood) and
[`shell.blood`](docker/shell.blood) in it change anything. `app` is the window. The terminal in it is Blood's own, `ui.terminal`. [`engine`](engine) is the small Linux with Docker in it, and is built and
tested on its own. The tests use a pretend Docker, never yours:

```sh
blood test --release
```

`mac/bundle.sh` packs the app with its engine, which has to be built before, and with the `docker` tools, which
`mac/docker.sh` downloads and checks. `mac/sources.py` collects the licences and the source code of what others wrote. After that, `python3
mac/install_test.py` tries `install.sh` and the updates on it, in a temporary folder. `python3
mac/engine_test.py` tries the app itself with its engine: it opens the window a few times, for some
seconds each.

To release a new version, change it in `docker/package.blood`, `app/package.blood` and `app/main.blood`, build
the engine with `engine/tools/make.sh VERSION`, and commit and push that. Then `mac/release.sh draft` tests, signs and
uploads it as a draft, and `mac/release.sh publish` gives it to everyone. That has to be done on a Mac with the key, since
GitHub's machines can't run Linux inside themselves, and so can't build the engine. `mac/release.sh key` made the key, once.

## How it was measured

On one MacBook Pro with an M1 Pro and 16 GB of memory: Docker Desktop 4.103.0 with its normal settings on 24 December
2026, and Hemodock 0.1.0 on macOS 27 a day later. The Mac was busy and short of memory both times, so take small
differences lightly.

- **Speed:** the middle one of several rounds. Copying means 1 GB through a port at `localhost`.
- **Memory:** both with their window open. Of Hemodock's 87 MB asleep, 77 MB are the window. Docker Desktop's memory and
  its time after sleep are from single measurements.
- **Not compared yet:** files in the Mac's folders, Intel containers and battery use.
- **What Docker Desktop has and Hemodock doesn't:** Kubernetes, extensions, support
  for companies, and versions for Windows and Linux, for example.

## License

MIT. What others wrote in the app has its own licenses, which are in `Hemodock.app/Contents/Resources/licenses`. The
[small Linux](engine) is from Alpine Linux, and the `docker` tools are Docker's. Several programs in there are under the GPL,
so the source code of all of them is next to each release, as `Hemodock_VERSION_sources.tar`.
