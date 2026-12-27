# Quickstart

Install Switchyard and see which service it would configure for a new
project. The preview writes no config and starts no servers.

## Install

Use Python 3.11+, Git and [pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html)
on macOS or Linux. In a fresh shell, install from [PyPI](https://pypi.org/project/switchyard-dev/).

```sh
pipx install switchyard-dev
switchyard --version
```

## Preview a project

Create a disposable Git repository and keep its Switchyard state separate.

```sh
demo=$(mktemp -d) && cd "$demo" && git init atlas && cd atlas
```

Check that you’re in the new `atlas` directory before continuing.

```sh
export SWITCHYARD_HOME="$demo/state"
switchyard init --dry-run --json
```

Expect `dry_run: true`, `written: false` and `would_fail: false`. Look for
`web` in `detected_service.name` and the proposed TOML in `config_text`.
You can repeat the preview in a trusted project to see what changes.

## Run two worktrees

**This demo requires Switchyard 0.1.2 or later.** If you have 0.1.1,
stop after the preview and [check your version](#upgrading-from-011).

Continue in the same temporary `atlas` checkout from
[Preview a project](#preview-a-project). You’ll need curl and lsof.
Keep only demo files under `public`. If a step fails, check the error
before continuing.

### Prepare the branches

```sh
mkdir public
echo Atlas > public/index.html
git add public/index.html
git -c user.name=Demo -c user.email=demo@example.org commit -m "Demo page"
cat > switchyard.toml <<'TOML'
[proxy]
host = "127.0.0.1"
port = 7331

[services.web]
host = "127.0.0.1"
command = "python3 -m http.server {port} --bind {host} --directory public"
port = 41000
TOML
switchyard doctor --json
lsof -nP -iTCP:7331 -sTCP:LISTEN
```

Check for `ok: true`, service `web` and no env warnings. The proxy needs
a free port. Expect no listener from lsof. If 7331 is busy, leave its
owner alone and set a free port in `[proxy]` before continuing.

```sh
switchyard create feature/login --path ../login
switchyard create feature/search --path ../search
echo Login > ../login/public/login
echo Search > ../search/public/search
```

### Start and check each route

```sh
switchyard up feature/login web
switchyard up feature/search web
switchyard where web feature/login --json
switchyard where web feature/search --json
```

Note which command reports `started proxy`. Expect distinct backend
`port` values (41000 and 41001 if free). Each `url` uses the same proxy
port with a different hostname. If you changed 7331, substitute the returned
URLs below and keep the paths. Give the listeners a moment to start.

```sh
curl --noproxy '*' -fsS http://web.feature-login.atlas.localhost:7331/login
curl --noproxy '*' -fsS http://web.feature-search.atlas.localhost:7331/search
switchyard logs web --branch feature/login --json
switchyard logs web --branch feature/search --json
```

Expect `Login`, then `Search`. In each log, check for a 200 response
to the matching path only.

[How it works](../ARCHITECTURE.md) lets you reverse the startup order
and trace a request without changing your running demo.

## Stop the demo

In the demo shell, stop Login first. Confirm Search still responds with
`Search`, then stop it too.

```sh
switchyard down --branch feature/login web
curl --noproxy '*' -fsS http://web.feature-search.atlas.localhost:7331/search
switchyard down --branch feature/search web
switchyard status --json
```

Expect an empty `services` array. Check both recorded backend ports with
`lsof -nP -iTCP -sTCP:LISTEN`. Only if this demo started the proxy and
nothing else uses it, run `switchyard proxy stop` in the same shell and
check that the proxy listener is gone too.

If a listener remains, verify its owner, command and working directory.
Only stop your own service through its launcher. Never act on a stale PID.
The repo, worktrees and logs remain under `$demo`. Close the shell to
leave the demo environment.

## Upgrading from 0.1.1

The 0.1.1 Python template can listen on all interfaces. Lookups can
return stale URLs, and on macOS `down` can leave a server running.
Check for running services before upgrading. The new version cannot
verify ownership of a process started without an identity record.
Stop only your own services and confirm their ports are free.

If you installed from PyPI with pipx, run `pipx upgrade switchyard-dev`
and check `switchyard --version` again. Wait for 0.1.2 or later before
starting services.

Upgrading leaves existing project files alone. For a Python HTTP server,
set `host = "127.0.0.1"` and include `--bind {host}` in its command.
