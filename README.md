# Hemodock

A small window for Docker, written in [Blood](https://blood-lang.org). It shows your containers and
their logs.

![Hemodock with made-up containers](docs/hemodock.png)

**It only looks.** It can't start, stop or delete anything yet. It never sends Docker anything but
questions.

It's a window, not a replacement for OrbStack, Docker Desktop or Colima: one of those has to run
Docker. So far it has only been tried on macOS (Apple silicon) with OrbStack.

## What it does

- Lists the containers, grouped by Compose project, and keeps the list up to date.
- Shows a container's log live, starting with its last 5,000 lines. It keeps up to 50,000.
- Searches the log as you type.
- Goes on by itself when a container, or Docker, comes back.

| Key | |
| --- | --- |
| ⌘F | search the log |
| Esc | close the open line, or clear the search |
| ↑ ↓ | previous or next container |
| Page Up, Page Down | scroll the log |
| End | go to the newest line |

Click a line to see all of it, with its time. Lines over 8,192 bytes are cut.

## Try it

With Blood 0.0.19:

```sh
blood build hemodock.main --release -o hemodock
./hemodock
```

`./hemodock --demo` shows made-up containers, without Docker.

It looks for Docker where OrbStack, Docker Desktop and Colima put it. Set `DOCKER_HOST` to use another
one. That only works for a Docker on this computer (`unix://...`).

## Work on it

`docker` talks to Docker and knows nothing about windows. `app` is the window. The tests use a pretend
Docker, never yours:

```sh
blood test --release
```

## License

MIT
