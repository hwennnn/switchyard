---
template: home.html
description: Run coding agents in parallel on one machine. Switchyard gives each Git worktree its own local URL, port and logs.
hide:
  - navigation
  - toc
  - footer
---

## Switchyard *Docs*

<div class="doc-grid" markdown>
<section markdown>

### Get running

<a class="doc-card" href="#fast-start">
**Fast Start**
<span>Install the pinned build and run two worktrees.</span>
</a>
<a class="doc-card" href="MCP/">
**MCP Guide**
<span>Connect Codex and verify your first brief.</span>
</a>
<a class="doc-card" href="AGENT_INTERFACE/">
**Agent Interface**
<span>Locate a branch, inspect logs and review changes.</span>
</a>
</section>
<section markdown>

### Look it up

<a class="doc-card" href="API/">
**API Reference**
<span>Find a CLI command, JSON field or MCP tool.</span>
</a>
<a class="doc-card" href="API/#switchyardtoml">
**Project configuration**
<span>Set ports, services, profiles and environment files.</span>
</a>
<a class="doc-card" href="ARCHITECTURE/">
**Architecture**
<span>Trace a request from hostname to local process.</span>
</a>
</section>
</div>

## Why It Helps

Switchyard is for the awkward middle layer between git worktrees and local
servers. It gives each branch a discoverable runtime: stable local URLs,
allocated ports, logs, JSON state, and MCP resources that agents can inspect
without guessing which terminal started what.

## Fast Start

Use Git, Python 3.11+, pipx, curl and lsof in a fresh shell on macOS or Linux.
The copy button gives you this [GitHub build](https://github.com/hwennnn/switchyard/commit/75b14732741e7a93672b58b248b8549f76c6de61).

**Before installing** — PyPI 0.1.1 can generate a Python server that listens
on all interfaces. On macOS, `down` can report a stale record while the server
keeps listening. Use the pinned build below and bind to loopback explicitly.

Already have Switchyard? Leave it in place and use a separate clean environment
for this demo. If a server is still listening, check the port owner, command
and working directory. Stop only a server you recognize through its original
launcher. If ownership is unclear, ask the owner. Never act on a stale PID alone.

<pre><code id="command">pipx install git+https://github.com/hwennnn/switchyard.git@75b14732741e7a93672b58b248b8549f76c6de61</code></pre>

Both builds report 0.1.1. Check that the executable is in pipx’s app directory
and the frozen source matches the full Git revision above. Stop here if either
check fails or pipx reports an existing installation.

```sh
command -v switchyard
pipx list
pipx runpip switchyard-dev freeze
```

### Run two worktrees

Use the same shell throughout. This creates a temporary repository and private
Switchyard state. Keep the directory free of secrets. The server serves only
the demo’s `public` folder. If any step fails, stop and check the error.

```sh
demo=$(mktemp -d) && cd "$demo" && git init atlas && cd atlas
```

Confirm you’re in the new `atlas` directory before writing any files.

```sh
export SWITCHYARD_HOME="$demo/state"
mkdir public
echo Atlas > public/index.html
git add public/index.html
git -c user.name=Demo -c user.email=demo@example.org commit -m "Demo page"
cat > switchyard.toml <<'TOML'
[proxy]
host = "127.0.0.1"
port = 7331

[services.web]
command = "python3 -m http.server {port} --bind {host} --directory public"
port = 41000
TOML
switchyard doctor --json
switchyard create feature/login --path ../login
switchyard create feature/search --path ../search
echo Login > ../login/public/login
echo Search > ../search/public/search
```

Both services request port 41000. Switchyard picks another free port when
needed. If proxy port 7331 is busy, leave its owner alone and choose a free
loopback port in `[proxy]` before starting.

```sh
switchyard up feature/login web
switchyard up feature/search web
switchyard where web feature/login --json
switchyard where web feature/search --json
```

With the proxy on 7331, expect `Login` and `Search`. Each log should show
its own request. If you changed the proxy port, use the URLs from `where`.

```sh
curl --noproxy '*' http://web.feature-login.atlas.localhost:7331/login
curl --noproxy '*' http://web.feature-search.atlas.localhost:7331/search
switchyard logs web --branch feature/login --json
switchyard logs web --branch feature/search --json
```

### Stop the demo

Stop login first and confirm search still responds. Then stop search.

```sh
switchyard down --branch feature/login web
curl --noproxy '*' http://web.feature-search.atlas.localhost:7331/search
switchyard down --branch feature/search web
```

Check that both backend ports from `where` are free with
`lsof -nP -iTCP -sTCP:LISTEN`. Only if the first `up` reported
`started proxy` and no other runtime uses it, run `switchyard proxy stop`
in this same shell. Verify that its listener is gone too. The temporary
repo, worktrees and logs remain under `$demo`. Close the shell to leave
the demo environment.

For agent setup, preview `switchyard mcp install --dry-run --json` in your
own trusted project. See the [MCP guide](MCP.md).
