# Switchyard

[![CI](https://github.com/hwennnn/switchyard/actions/workflows/ci.yml/badge.svg)](https://github.com/hwennnn/switchyard/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio-5f43e9)](https://github.com/hwennnn/switchyard/blob/main/docs/MCP.md)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/hwennnn/switchyard/blob/main/LICENSE)
![Local First](https://img.shields.io/badge/local--first-no%20cloud-0f766e)
![MCP Ready](https://img.shields.io/badge/MCP-ready-111827)

Give each AI agent worktree its own local HTTP runtime: ports, URLs, logs, and agent-readable status.

Switchyard lets you run multiple AI coding agents against one repo without port fights, mystery processes, or lost terminal state. Each task gets an isolated git worktree plus its own services, branch-scoped URLs, logs, and runtime summary.

[Install](#install) · [Run two branches](#quick-start) · [Connect an agent](#mcp-setup) · [Configure services](#config)

## Why

Git worktrees isolate code, but they do not isolate your local runtime. If two
worktrees both want `localhost:3000`, `localhost:8080`, `.env.local`, and the
same terminal scrollback, you are back to manual bookkeeping.

Switchyard is useful when you want to:

- Let several agents work on branches at the same time without port clashes.
- Give each branch stable local URLs that humans and agents can both open.
- Keep logs discoverable after the terminal that started a service is gone.
- Let an agent ask for runtime state through CLI JSON or MCP instead of guessing.
- Use shared local infra for one branch and isolated services for another.
- Stay local-first, with no cloud control plane or public tunnel.

Example branch runtime:

```txt
web.feature-login.entropic.localhost:7331 -> 127.0.0.1:41000
api.feature-login.entropic.localhost:7331 -> 127.0.0.1:41001
```

Agents can ask for the current state directly:

```sh
switchyard brief feature/login --json
switchyard where web feature/login --json
switchyard logs web --branch feature/login --json
```

Example output:

```json
{
  "configured_services": ["api", "web"],
  "services": [
    {
      "service": "web",
      "status": "running",
      "url": "http://web.feature-login.entropic.localhost:7331",
      "port": 41000
    }
  ],
  "checkouts": [],
  "env_warnings": [],
  "recent_errors": []
}
```

## Local Trust Model

Switchyard is intentionally local-first:

- No cloud account or hosted control plane.
- No Docker required for the default path.
- No UI lock-in.
- No public tunnels by default.
- One small `switchyard.toml`.
- No telemetry.
- Binds to loopback by default and rejects non-loopback service/proxy hosts.
- Does not expose public tunnels, LAN sharing, ngrok, or Tailscale endpoints.
- Treats `switchyard.toml` service commands as executable local project code.
- Executes service commands without a shell; put pipes, redirects, or `&&` in a script.
- Links or copies only configured env paths, and rejects env paths outside the project/worktree.

Reference docs:

- [API reference](https://github.com/hwennnn/switchyard/blob/main/docs/API.md)
- [MCP guide](https://github.com/hwennnn/switchyard/blob/main/docs/MCP.md)

To smoke path-free MCP setup from a project that has `switchyard.toml`:

```sh
switchyard mcp smoke --json
```

## Install

Use Python 3.11 or newer and Git. The examples use a POSIX shell.

Recommended for CLI use: install with `pipx`. It gives Switchyard its own
small environment and puts the `switchyard` command on your shell path.

On macOS with Homebrew:

```sh
brew install pipx
pipx ensurepath
```

Restart your terminal, or reload your shell:

```sh
source ~/.zshrc
```

Then install Switchyard from PyPI:

```sh
pipx install switchyard-dev
switchyard --version
```

If you do not use Homebrew:

```sh
python3 -m pip install --user pipx
python3 -m pipx ensurepath
```

Then restart your terminal and run:

```sh
pipx --version
pipx install switchyard-dev
switchyard --version
```

If `switchyard` says `command not found`, your shell probably has not loaded
pipx's bin directory yet. Run `pipx ensurepath`, restart the terminal, and
check that `~/.local/bin` is on `PATH`:

```sh
echo "$PATH"
pipx list
```

You can also install with pip inside an active virtualenv:

```sh
python3 -m pip install switchyard-dev
```

The package distribution name is `switchyard-dev`; the installed commands are
`switchyard` and `sy`.

For source development:

```sh
git clone https://github.com/hwennnn/switchyard.git
cd switchyard
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
```

Or run from source:

```sh
PYTHONPATH=src python3 -m switchyard --help
```

## Quick Start

For a first run, use a disposable Git repository with a committed `index.html`,
no secrets and no package manifest. Start at the repository root. New
worktrees start from committed files. Uncommitted edits and installed
dependencies such as `node_modules` stay in the original checkout.

If you don't have `switchyard.toml`, preview the defaults, then write them
after checking the commands and env links.

```sh
switchyard init --dry-run
switchyard init
```

Review `[services.web]` before starting anything. For the demo, keep the
generated Python server if it binds to `{host}` on `{port}`. It serves the
worktree directory, so use only synthetic demo files. Older versions may
generate a command without a bind address. In that case, replace just the
web section before continuing.

```toml
[services.web]
command = "python3 -m http.server {port} --bind {host}"
port = 8000
```

Check `services` and `env_warnings`. Missing `.env` and `.env.local` links are
expected in this demo. For a real app, review any missing files before setup.
The commands below assume a service named `web` and two new branch names.
Use exact Git branch names in every selector. Even if `feature/login` and
`feature_login` produce the same URL slug, they are distinct branches. Pick
names with different slugs for concurrent worktrees.

```sh
switchyard doctor --json
switchyard create feature/login
switchyard create feature/search
switchyard list --json
```

Set up any app dependencies in **each** listed worktree. From the original
checkout, start both copies and compare the results.

```sh
switchyard up feature/login web
switchyard up feature/search web
switchyard where web feature/login --json
switchyard where web feature/search --json
switchyard brief feature/login --json
switchyard logs web --branch feature/search --json
```

Each `where` result should have a different `url`, `port`, `pid`, and `log_file`.
Open each URL and check the response. If `*.localhost` does not resolve, try
`http://127.0.0.1:<port>/` with the service port from `where`. If the app
exits, inspect its branch logs and check its executable and bind arguments.

Stop one branch and verify the other is still running. Then stop the second.

```sh
switchyard down --branch feature/login web
switchyard status --branch feature/search --json
switchyard down --branch feature/search web
```

`down` leaves the Git worktrees in place. The proxy can serve other projects
on the same port. Run `switchyard proxy stop` only when nobody still needs it.

`brief --json` and `switchyard://project/brief` include
`configured_services`, so agents can discover valid service names before
starting or querying runtime state. They also include `env_warnings` for
missing configured env link/copy sources, so agents can catch setup gaps before
creating a worktree.

### Optional profiles

Use profiles when a project has more than one local runtime shape, such as
isolated backing services or shared local infrastructure. To try this with
just `web`, add the following section to `switchyard.toml` before startup.

```toml
[profiles.shared]
services = ["web"]
[profiles.shared.env]
POSTGRES_PORT = "5432"
REDIS_PORT = "6379"
```

Then start that mode explicitly:

```sh
switchyard up feature/login --profile shared
```

Stop the service with `switchyard down --branch feature/login web`.

Profile values cannot override runtime placeholders such as `{host}`,
`{port}`, `{branch}` and `{url}`. The app still receives its assigned `HOST`
and `PORT`.

## MCP Setup

The following command starts a stdio server and waits for an MCP client.
Skip it for normal CLI use or Codex installation.

```sh
switchyard mcp
```

When launched from a project or any child directory, `switchyard mcp` pins
itself to the nearest `switchyard.toml`. You should not need to hand-write a
project path argument for normal setup.
When launched from a Switchyard-registered worktree, it keeps the parent
project as the server boundary while defaulting requests to that worktree's
branch.

For Codex, run the installer from inside the project. It detects the real
project root once, stores it as a local Switchyard alias, and writes MCP config
without making you type or maintain a path:

```sh
switchyard mcp install
```

The generated Codex block uses a stable project alias:

```toml
args = ["mcp", "--project", "name"]
```

If the `switchyard` executable is not visible to the current shell, the helper
prints a commented fallback that launches the current Python interpreter with
`args = ["-m", "switchyard", "mcp", "--project", "name"]`. Either way, the
project is resolved through the local alias, and the generated block does not
emit `cwd`, `--cwd`, or an absolute project path.
If `SWITCHYARD_HOME` is set during setup, the generated block includes an
`[mcp_servers.name.env]` table so the MCP server can find the same local alias
state when Codex launches it later.

To inspect the config first, use the setup helper. It registers the same local
alias and prints ready-to-paste TOML:

```sh
switchyard mcp config
switchyard mcp config --json
switchyard mcp install --dry-run --json
```

Use `--json` when an agent or script needs the generated TOML, launch command,
alias state, or setup error envelope without scraping prose.

To see registered aliases:

```sh
switchyard mcp projects --json
```

The JSON includes `home` and `state_path` so agents can tell which local
Switchyard registry they are inspecting.

Use `--name` if you want a different MCP server name. If an alias already
points at another project, Switchyard refuses to repoint it unless you pass
`--force`. Start from the checkout you are configuring so setup stays path-free:

```sh
switchyard mcp install --name switchyard-entropic
switchyard mcp config --name switchyard-entropic
```

The MCP server exposes agent-friendly tools:

```txt
switchyard_doctor
switchyard_create
switchyard_list
switchyard_status
switchyard_brief
switchyard_where
switchyard_logs
switchyard_up
switchyard_checkout
switchyard_uncheckout
switchyard_down
```

Agents should usually read `switchyard://project/brief` first, or call
`switchyard_brief` when resources are unavailable. Then use `switchyard_where`
or `switchyard_logs` for focused follow-up. `switchyard_create`,
`switchyard_up`, `switchyard_checkout`, `switchyard_uncheckout`, and
`switchyard_down` change local state, so MCP clients should keep user approval
enabled for them.
Switchyard marks read-only discovery tools and local mutation tools with MCP
tool annotations so clients can present safer approval UI.

MCP clients that prefer resources can read stable, read-only context first:

```txt
switchyard://project/brief
switchyard://project/doctor
switchyard://agent/guide
```

These MCP resources do not initialize Switchyard state.

MCP clients that expose prompts can offer ready-made agent workflows:

```txt
switchyard_runtime_handoff
switchyard_branch_runtime
```

Shell-only agents can run `switchyard brief --json` from a registered worktree;
Switchyard resolves the parent project and current branch automatically.

## Agent Skill

Switchyard ships a Codex skill for agents that prefer skill-guided workflows:

```sh
switchyard skill install
```

Use it with prompts like:

```txt
Use $switchyard to inspect this project's local agent runtime.
```

## Config

```toml
[project]
name = "entropic"
# Optional: keep Switchyard-created worktrees inside the repo.
# worktree_root = ".worktrees/switchyard"

[env]
link = [".env", ".env.local"]
copy = []

[proxy]
host = "127.0.0.1"
port = 7331
tld = "localhost"

[ports]
start = 41000
end = 49999

[services.web]
command = "npm run dev -- --port {port}"
port = 3000

[services.api]
command = "npm run api -- --port {port}"
port = 8080
```

See the
[examples directory](https://github.com/hwennnn/switchyard/tree/main/examples)
for fuller configs, including a multi-service app with Docker backing services
and peer placeholders.

Desired ports are preferences. If `3000` is busy, Switchyard allocates a free port and injects:

```sh
PORT
HOST
CANONICAL_PORT
SWITCHYARD_URL
SWITCHYARD_BRANCH
SWITCHYARD_SERVICE
SWITCHYARD_WEB_URL
SWITCHYARD_WEB_PORT
SWITCHYARD_API_URL
SWITCHYARD_API_PORT
```

Service commands should either honor `PORT`/`HOST` or include placeholders such
as `{port}` and `{host}`. Otherwise the process may ignore Switchyard's assigned
port and bind its own default.

Commands may use tokens:

```txt
{port}
{host}
{url}
{service}
{branch}
{branch_slug}
{project}
{project_slug}
{web_url}
{web_port}
{api_url}
{api_port}
```

Peer tokens are based on service names. Hyphens are available as underscores,
so a `db-main` service can be referenced as `{db_main_port}` and
`{db_main_url}`.

## When A Tool Requires localhost:3000

Some dev tools refuse dynamic ports. Checkout maps one branch back onto the canonical port while the rest stay isolated:

```sh
switchyard checkout feature/login web
```

Example:

```txt
127.0.0.1:3000 -> 127.0.0.1:41000
```

Undo:

```sh
switchyard uncheckout --branch feature/login web
```

Today, checkout is HTTP-focused. Raw TCP services such as Postgres and Redis are not yet managed by the built-in forwarder.

## Recover a stopped or unverified runtime

- **Partial stop.** If any target fails, `down` and `uncheckout` exit
  nonzero and the corresponding MCP tools return `isError: true`.
  Successful targets stay stopped. Check `switchyard brief feature/login --json` for
  remaining services and mappings. Resolve ownership or shutdown problems
  before retrying only the affected branch and service.
- **Backend lost.** Stop sending requests to the old URL and canonical port.
  A different process may now own that port, even if the original process
  is still alive. Inspect `switchyard brief feature/login --json`
  and `switchyard where web feature/login --json`. If you own the mapping,
  remove it with `switchyard uncheckout --branch feature/login web`.
  Once the original service has stopped, start it again and verify its
  response before recreating the mapping.
- **Unverified ownership.** Old records without `process_identity` are
  unverified. Switchyard retains them while the process group exists. Compare
  the original launch session, worktree, start time and listening process.
  On macOS, use `lsof -nP -iTCP:41000 -sTCP:LISTEN` with the actual port.
  Check the listener’s working directory with `lsof -a -p <pid> -d cwd` and
  its start time and group with `ps -p <pid> -o lstart,pgid,comm`.
  A PID or command line alone cannot establish ownership. Stop a confirmed
  service through its original session or supervisor, then check that its
  workers and listeners have exited before retrying a branch-specific stop.
  If ownership remains uncertain, leave the process and registry alone.
- **Env sync failed after creation.** Keep the registered worktree. Match
  its path in `git worktree list` and `switchyard list --json`. Repeating
  `create` does not repair it. Before starting services, manually check each
  configured link and copy, preserve local edits and restore missing entries
  using the [env recovery steps](https://github.com/hwennnn/switchyard/blob/main/SECURITY.md#local-secrets).

## Commands

```txt
switchyard init [--force] [--dry-run] [--json]
switchyard doctor [--json]
switchyard create <branch> [--base ref] [--path path] [--force-env] [--json]
switchyard list [--json]
switchyard up [branch] [services...] [--profile name] [--json]
switchyard down [--branch branch] [services...] [--json]
switchyard checkout <branch> [services...] [--json]
switchyard uncheckout [--branch branch] [services...] [--json]
switchyard status [--branch branch] [--json]
switchyard logs [service] [--branch branch] [-n lines] [-f] [--json]
switchyard open <service> [branch] [--print-only]
switchyard where <service> [branch] [--json]
switchyard brief [branch] [--json]
switchyard mcp [--project name]
switchyard mcp config [--name name] [--force] [--json]
switchyard mcp install [--name name] [--dry-run] [--force] [--json]
switchyard mcp projects [--json]
switchyard mcp smoke [project] [--nested path] [--name name] [--json]
switchyard skill show
switchyard skill install [--target dir] [--force]
switchyard proxy stop
```

## State And Logs

For the service log, use `switchyard logs web --branch feature/login`.
For the checkout forwarder, run `switchyard brief feature/login --json`
and read `log_file` on the `web` entry in `checkouts`. New forwarder logs
live under `checkouts/<service>.log` in the branch log directory.

By default, Switchyard writes machine state to:

```txt
~/.switchyard/state.json
~/.switchyard/logs/
~/.switchyard/worktrees/
```

Override with:

```sh
SWITCHYARD_HOME=/tmp/switchyard switchyard status
```

## Status And Benchmarks

Switchyard is alpha, but usable for local agent runtime coordination.

What works today:

- Git worktree creation with env link/copy preflight.
- Dynamic loopback ports and branch-scoped `.localhost` URLs.
- Agent-readable JSON for setup, logs, runtime state, and checkout mappings.
- Stdio MCP tools, resources, and prompts with schemas, annotations, and local mutation boundaries.
- One-command Codex MCP setup using local project aliases, not path args.
- Bundled Codex skill for agent workflow guidance.

Current benchmark guardrails:

| Check | Gate |
| --- | --- |
| MCP initialize + doctor | median under 2500 ms |
| service startup smoke | median under 5000 ms |
| `brief --json` payload | under 12000 bytes / 3000 estimated tokens |
| source tree | under 250 KB |

The full release gate also builds and install-smokes the wheel, and keeps the
wheel artifact under 350 KB.

From a repository checkout:

```sh
python3 scripts/benchmark.py --runs 3
python3 scripts/release_check.py
```

## Safety Defaults

- Binds to `127.0.0.1` by default.
- Rejects proxy and service hosts outside loopback addresses.
- Use branch-specific stops and verify that the original listener exited.
- Scopes stop actions to the current registered worktree branch when run inside one.
- Does not replace existing env targets by default; `--force-env` is explicit.
- Rejects env paths outside the project/worktree.
- Keeps generated state outside the repo by default.
- No public sharing, ngrok, Tailscale, or LAN exposure in v0.

## Current Limits

- Built-in proxy is HTTP, not TLS.
- Built-in proxy is not a full WebSocket/HMR replacement yet.
- Canonical checkout forwards HTTP only.
- Docker Compose, Caddy, Portless, and Worktrunk adapters are planned, not shipped.
