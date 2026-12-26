# API *Reference*

Jump to a command, inspect its [JSON output](#json-outputs) or look up an
[MCP tool](#mcp-tools). See [project configuration](#switchyardtoml) for
service and port settings.

<div class="command-index" markdown>

**Project setup** [`init`](#cli-init) [`doctor`](#cli-doctor) [`create`](#cli-create) [`list`](#cli-list)

**Inspect a branch** [`status`](#cli-status) [`brief`](#cli-brief) [`where`](#cli-where) [`logs`](#cli-logs) [`open`](#cli-open)

**Manage services** [`up`](#cli-up) [`down`](#cli-down) [`checkout`](#cli-checkout) [`uncheckout`](#cli-uncheckout) [`proxy stop`](#cli-proxy-stop)

**Connect agents** [`mcp`](#cli-mcp) [`mcp config`](#cli-mcp-config) [`mcp install`](#cli-mcp-install) [`mcp projects`](#cli-mcp-projects) [`mcp smoke`](#cli-mcp-smoke) [`skill show`](#cli-skill-show) [`skill install`](#cli-skill-install)

</div>

## CLI

Use `switchyard` or its alias `sy` from a configured checkout, a child
directory or a registered worktree. Use `init` before configuration.
Skill commands, `mcp projects` and launching with a registered `--project`
also work outside a checkout.

### Project setup

<div class="syntax" markdown>

- `switchyard init`{#cli-init} `[--force]` `[--dry-run]` `[--json]`
- `switchyard doctor`{#cli-doctor} `[--json]`
- `switchyard create`{#cli-create} `<branch>` `[--base ref]` `[--path path]` `[--force-env]` `[--json]`
- `switchyard list`{#cli-list} `[--json]`

</div>

### Inspect a branch

<div class="syntax" markdown>

- `switchyard status`{#cli-status} `[--branch branch]` `[--json]`
- `switchyard brief`{#cli-brief} `[branch]` `[--json]`
- `switchyard where`{#cli-where} `<service>` `[branch]` `[--json]`
- `switchyard logs`{#cli-logs} `[service]` `[--branch branch]` `[-n lines]` `[-f]` `[--json]`
- `switchyard open`{#cli-open} `<service>` `[branch]` `[--print-only]`

</div>

### Manage services

<div class="syntax" markdown>

- `switchyard up`{#cli-up} `[branch]` `[services...]` `[--profile name]` `[--json]`
- `switchyard down`{#cli-down} `[--branch branch]` `[services...]` `[--json]`
- `switchyard checkout`{#cli-checkout} `<branch>` `[services...]` `[--json]`
- `switchyard uncheckout`{#cli-uncheckout} `[--branch branch]` `[services...]` `[--json]`
- `switchyard proxy stop`{#cli-proxy-stop}

</div>

### Connect agents

<div class="syntax" markdown>

- `switchyard mcp`{#cli-mcp} `[--project name]`
- `switchyard mcp config`{#cli-mcp-config} `[--name name]` `[--force]` `[--json]`
- `switchyard mcp install`{#cli-mcp-install} `[--name name]` `[--dry-run]` `[--force]` `[--json]`
- `switchyard mcp projects`{#cli-mcp-projects} `[--json]`
- `switchyard mcp smoke`{#cli-mcp-smoke} `[project]` `[--nested path]` `[--name name]` `[--json]`
- `switchyard skill show`{#cli-skill-show}
- `switchyard skill install`{#cli-skill-install} `[--target dir]` `[--force]`

</div>

!!! note "Integration boundaries"
    Use the public interfaces above for integrations. Python modules under
    `src/switchyard/` can change between releases.

For a registered worktree, use the exact branch from `switchyard list --json`.
Do not substitute a URL slug or another name that normalizes to the same
slug. Check `git worktree list` if someone has switched the branch in a
registered directory. Resolve the mismatch before running commands there.

## JSON Outputs

The examples use the [Atlas project](index.md#run-two-worktrees) at
`/repo/atlas` with state in `/repo/state`. They show selected fields at
different stages. Use paths and ports from your own results.

### `doctor --json`

Check the project root, service names and missing env sources. The CLI
returns a `project` object. MCP doctor returns the name in `project` and
the path in `project_root`.

```json
{
  "ok": true,
  "switchyard": "0.1.1",
  "home": "/repo/state",
  "project": {
    "name": "atlas",
    "root": "/repo/atlas",
    "config": "/repo/atlas/switchyard.toml"
  },
  "proxy": {
    "host": "127.0.0.1",
    "port": 7331,
    "url": "http://127.0.0.1:7331"
  },
  "profiles": [],
  "services": ["web"],
  "env_warnings": []
}
```

### `list --json`

Use `branch` for commands and `slug` for the hostname.

```json
{
  "worktrees": [
    {
      "branch": "feature/login",
      "slug": "feature-login",
      "path": "/repo/login",
      "updated_at": "2026-06-23T00:00:00+00:00"
    }
  ]
}
```

### `status --json`

Use `switchyard status --branch feature/login --json` to narrow the results.
A running process may still be starting its HTTP listener.

```json
{
  "services": [
    {
      "service": "web",
      "branch": "feature/login",
      "status": "running",
      "url": "http://web.feature-login.atlas.localhost:7331",
      "port": 41000,
      "pid": 12345,
      "log_file": "/repo/state/logs/atlas-6428c131/feature-login/web.log",
      "recent_errors": []
    }
  ]
}
```

### `brief --json`

Start with `switchyard brief feature/login --json`. The example shows a
registered branch before startup.

For a managed checkout, match
the branch and service in `checkouts` and read that entry's `log_file`.
New forwarders write to `checkouts/<service>.log` under the branch log
directory. For example, the `web` forwarder uses `checkouts/web.log`, while
a service named `checkout-web` uses `checkout-web.log`. The `log_file` from
`where` and the output of `logs` refer to the service itself.

```json
{
  "project": "atlas",
  "project_root": "/repo/atlas",
  "branch": "feature/login",
  "configured_services": ["web"],
  "configured_profiles": [],
  "services": [],
  "checkouts": [],
  "changed_files": [],
  "env_warnings": [],
  "recent_errors": []
}
```

### `where --json`

```sh
switchyard where web feature/login --json
```

Returns one verified service record with URL, port, PID and log path. Use `brief`
for recent errors and `logs` for the branch log tail.

When Switchyard verifies a canonical port mapping, both `where --json` and
`switchyard_where` include a `checkout` object with `listen_host`, `listen_port`,
`target_host`, and `target_port`. Missing or stale mappings omit `checkout`.
The mapping alone does not establish HTTP readiness. Request the URL and
check the response before handing it to a user. After backend loss, do not
use a response on the old port as proof of identity. Inspect the new service
record and confirm ownership before sending application data.

### `logs --json`

```sh
switchyard logs web --branch feature/login -n 80 --json
```

The outer `lines` is the requested count per service. Each inner `lines`
array holds the actual tail. Omit `--json` when following with `-f`.

```json
{
  "lines": 80,
  "logs": [
    {
      "service": "web",
      "branch": "feature/login",
      "log_file": "/repo/state/logs/atlas-6428c131/feature-login/web.log",
      "lines": ["..."]
    }
  ]
}
```

### Failed stops

When one or more targets fail to stop, `down` and `uncheckout` exit nonzero.
With `--json`, check for `ok: false`. Read the individual target outcomes in
`messages` when present. Treat `error` as a human-readable diagnostic.

Successful targets stay stopped. Failed or unverified targets remain
registered. If a checkout cannot stop, its backend may also remain running.
Inspect the branch brief and confirm ownership before retrying the remaining
targets.

### Setup Error Envelopes

Setup commands that support `--json` return `ok: false` instead of printing
only human stderr when they can represent the error safely:

```json
{
  "ok": false,
  "error": "could not find switchyard.toml from /repo/atlas; run `switchyard init` there first"
}
```

## MCP Server

A client can launch `switchyard mcp` in the project to exchange
newline-delimited JSON-RPC over stdio. To configure Codex, preview the
change first and follow the [connection guide](MCP.md#codex).

```sh
switchyard mcp install --dry-run --json
```

The generated arguments use the registered alias in place of `name`.

```toml
args = ["mcp", "--project", "name"]
```

Generated config should not contain `cwd`, `--cwd`, or an absolute project
path. Use `switchyard mcp projects --json` to inspect local aliases.

## MCP Resources

| URI | MIME type | Description |
| --- | --- | --- |
| `switchyard://project/brief` | `application/json` | Compact runtime context: configured services, current services, checkouts, env warnings, changed files, recent errors. |
| `switchyard://project/doctor` | `application/json` | Project setup, Switchyard home, proxy config, service names, env warnings. |
| `switchyard://agent/guide` | `text/markdown` | Short agent workflow guide. |

Resources are read-only and do not initialize Switchyard state.

## MCP Prompts

| Prompt | Arguments | Description |
| --- | --- | --- |
| `switchyard_runtime_handoff` | none | Read-only starter workflow that tells an agent to inspect the project brief first. |
| `switchyard_branch_runtime` | `branch` required, `services` optional | Read-only branch-runtime workflow for creating or starting a branch runtime. |

Prompts are templates. Runtime mutations still happen only through MCP tools or
CLI commands.

## MCP Tools

| Tool | Read-only | Mutates local state | Purpose |
| --- | --- | --- | --- |
| `switchyard_doctor` | yes | no | Return project setup, proxy, service names, and env warnings. |
| `switchyard_status` | yes | no | Return registered service state. |
| `switchyard_list` | yes | no | Return registered worktrees. |
| `switchyard_brief` | yes | no | Return compact agent runtime context. |
| `switchyard_where` | yes | no | Return one service URL, port, PID, and log path. |
| `switchyard_logs` | yes | no | Return recent log lines. |
| `switchyard_create` | no | yes | Create a git worktree and sync configured env files. |
| `switchyard_up` | no | yes | Start configured project service commands. |
| `switchyard_checkout` | no | yes | Start canonical-port HTTP forwarders. |
| `switchyard_uncheckout` | no | yes | Stop canonical-port HTTP forwarders. |
| `switchyard_down` | no | yes | Stop Switchyard-managed service processes. |

The optional `cwd` must be under the project root or in one of its
registered worktrees. It defaults to the detected root or the registered
worktree where the server started.

- At the project root, `brief`, `status`, `down` and `uncheckout` without
  a branch include all matching branches. In a registered worktree they
  default to that worktree's branch.
- `where`, `logs` and `up` default to the current branch. `create` and
  `checkout` require a branch.
- Keep MCP client approval enabled for all five mutations. See the
  [agent examples](AGENT_INTERFACE.md#mcp-tool-order) for read-only calls.

## `switchyard.toml`

For the [Fast Start](index.md#fast-start) example, serve only the demo’s
`public` directory. The service must honor the loopback host and assigned port.

```toml
[project]
name = "atlas"

[services.web]
command = "python3 -m http.server {port} --bind {host} --directory public"
port = 41000
```

Optional sections for a project with local env files follow. The default
port range is 41000–49999. This example narrows it to 41000–41999.

```toml
[env]
link = [".env.local"]
copy = ["secrets/dev.env"]

[proxy]
host = "127.0.0.1"
port = 7331
tld = "localhost"

[ports]
start = 41000
end = 41999
```

Service command placeholders:

- `{port}` and `{host}` expand to the assigned loopback bind values.
- Use the name of a running or newly allocated peer on this branch,
  for example `{api_url}` or `{db_main_port}` for `api` or `db-main`.
- Commands are parsed with shell-like quoting and executed without a shell.
  Put shell operators such as `&&`, pipes, or redirects in a script.
- Profile env keys are also available as lowercase placeholders, so
  `POSTGRES_PORT = "5432"` can be referenced as `{postgres_port}`.

Profiles can select only services already defined in the config. For
example, add this profile to the `web` project above.

```toml
[profiles.shared]
services = ["web"]
[profiles.shared.env]
POSTGRES_PORT = "5432"
REDIS_PORT = "6379"
```

`switchyard up feature/login --profile shared` starts that profile's services when
no explicit service names are passed. Explicit service names override the
profile service list while still applying profile env.

Profile env keys are lowercased for command placeholders. For example,
`REDIS_PORT` supplies `{redis_port}` unless a running or newly allocated
`redis` service supplies its own port. Runtime values take precedence for
`{host}`, `{port}`, `{url}`, `{service}`, `{branch}`, `{branch_slug}`, `{project}`,
`{project_slug}` and available peer URL and port placeholders. In the child
environment, Switchyard sets `HOST` and `PORT` to the assigned values even
if the profile or service defines them.

Service environment variables:

- `PORT`
- `HOST`
- `CANONICAL_PORT` (preferred port, or assigned port if unspecified)
- `SWITCHYARD=1`
- `SWITCHYARD_PORT`
- `SWITCHYARD_PROJECT_SLUG`
- `SWITCHYARD_BRANCH_SLUG`
- `SWITCHYARD_SERVICE`
- `SWITCHYARD_BRANCH`
- `SWITCHYARD_PROJECT`
- `SWITCHYARD_URL`
- `SWITCHYARD_<SERVICE>_URL`
- `SWITCHYARD_<SERVICE>_PORT`

Env sync rules:

- `env.link` creates symlinks.
- `env.copy` copies files.
- Sources must stay inside the project and target directories inside the worktree.
- Only pass `--force-env` with explicit approval to replace existing targets.

## Local State

Default state lives under `~/.switchyard`:

```txt
~/.switchyard/state.json
~/.switchyard/logs/
~/.switchyard/worktrees/
```

To select an existing state directory for one command, run this from the
Atlas project root in the demo.

```sh
SWITCHYARD_HOME="$PWD/../state" switchyard status --json
```

MCP setup preserves `SWITCHYARD_HOME` in generated client config when it is set
during setup.

## Compatibility Fixtures

MCP compatibility requests live in `tests/fixtures/mcp_*.jsonl`.
`scripts/release_check.py` replays those fixtures and validates CLI JSON,
MCP resources, MCP prompts, package build/install, benchmarks, and release
workflow guardrails.
