# Connect Codex *with MCP* {#switchyard-mcp}

Connect Codex to a trusted checkout. Preview the config, install it and
verify the connection without starting a service.

## Set up the connection {#codex}

[Install Switchyard](docs/quickstart.md#install) and start in a checkout with a reviewed
`switchyard.toml`. Use a persistent checkout and state directory. These examples
use the Atlas project with a `web` service.

<div class="steps" markdown>
<section markdown>

### Preview the change

```sh
switchyard mcp install --dry-run --json
```

Check `ok`, the file path in `would_update`, the alias in `would_register`
and the launch block in `config_text`. The preview
leaves Codex config and aliases untouched. Stop on `ok: false` and resolve
the setup error.

!!! warning "Before you install"
    Keep `default_tools_approval_mode = "prompt"` enabled. If the default name
    `switchyard` is taken, choose a unique `--name` for both preview and install.

</section>
<section markdown>

### Install the reviewed configuration

```sh
switchyard mcp install --json
```

Install updates the named block in `~/.codex/config.toml` (or
`$CODEX_HOME/config.toml`) and registers the project locally. Look for
`registered: true`, then list the aliases.

```sh
switchyard mcp projects --json
```

Find the alias in `projects`. Check that `root` points to your checkout.
A `status` of `ok` confirms only that `switchyard.toml` exists there.
Run `switchyard doctor --json` in the checkout to check its contents.

</section>
<section markdown>

### Verify the connection

Open a new Codex session with the updated config and ask it to read the brief.

```txt
Read switchyard://project/brief using Switchyard.
If resources are unavailable, call switchyard_brief with {}.
Report project, configured_services and services. Make no changes.
```

For Atlas, expect `project` to be `atlas` and `configured_services` to include
`web`. An empty `services` array is normal before the first start. Read
`switchyard://project/doctor` to check setup, or [look up a running service](AGENT_INTERFACE.md#mcp-tool-order).

</section>
</div>

## Direct stdio launch

A client that starts in the checkout can run this command directly.

```sh
switchyard mcp
```

It waits for newline-delimited JSON-RPC on stdin and replies on stdout.
There is no network listener or Codex config update. Codex launches its own
process from the installed block, so you can skip this command after install.

## Project aliases

To keep several projects separate, give each a distinct alias.
For manual setup in Atlas, generate the TOML in that checkout.

```sh
switchyard mcp config --name switchyard-atlas
```

This **registers the alias** and prints the block without editing Codex.
For the default name, `switchyard mcp config --json` also registers the
alias and returns launch details. Only use `--force` if you intend to repoint
an existing alias. The client can start outside the checkout
using just the alias.

```toml
args = ["mcp", "--project", "switchyard-atlas"]
```

If you set `SWITCHYARD_HOME`, keep the generated environment table
(`[mcp_servers.name.env]`, where `name` is the alias). Compare `home` and `state_path`
from `switchyard mcp projects --json` if the client cannot find the alias.

## Worktrees

Direct launch discovers the nearest `switchyard.toml` in a normal checkout.
In a registered worktree, Switchyard uses the parent project config and
defaults the brief to that branch. This also works with `--project` when
the worktree belongs to the selected project.

## Launch fallback and diagnostics

Switchyard avoids project-local executables. If it cannot find an external
`switchyard`, it can use the current Python interpreter with
`-m switchyard mcp --project switchyard-atlas`. If the interpreter is also
project-local, make sure `switchyard` is on the client's path.

```sh
switchyard mcp smoke --json
```

Run this from a configured project to test setup in temporary Switchyard
and Codex homes. It checks the preview, installs a temporary block and
reads the brief from outside the project. A pass verifies that temporary
setup. Repeat step 3 to verify your own client.

## Resources

Clients that support MCP resources can read stable, read-only context before
choosing a tool:

- `switchyard://project/brief`: `configured_services`, compact runtime state,
  service URLs, checkout state, changed files, `env_warnings`, and recent
  errors.
- `switchyard://project/doctor`: project setup, proxy config, services, and
  `env_warnings`.
- `switchyard://agent/guide`: short agent workflow guide.

Project resources use the server root detected by `switchyard mcp` or resolved
from `--project <name>`. Reading resources does not initialize Switchyard state.

## Prompts

Clients that support MCP prompts can expose ready-made Switchyard workflows:

- `switchyard_runtime_handoff`: asks the agent to read the brief,
  check setup as needed and request approval before making changes.
- `switchyard_branch_runtime`: requires a `branch` string and accepts
  optional `services` as a space-separated string such as `"web api"`.
  It suggests creation only on request and startup with approval.

Prompts are read-only templates. They do not create worktrees, start services,
or write Switchyard state.

## Tools

### Read-only tools

- `switchyard_doctor`: project config, proxy, services, Switchyard version, and
  `env_warnings` for missing configured env link/copy sources.
- `switchyard_list`: registered Switchyard worktrees for the project.
- `switchyard_status`: registered services with running/stale state.
- `switchyard_brief`: compact project/runtime summary, including configured
  services, running service state, checkout, changed-file, `env_warnings`, and
  recent-error state.
- `switchyard_where`: URL, port, PID, worktree, and log path for one service.
- `switchyard_logs`: recent log tail for one service or branch.

### Actions requiring approval

- `switchyard_create`: create a managed Git worktree and sync configured env files.
- `switchyard_up`: start local services for a branch/worktree.
- `switchyard_checkout`: map a branch runtime back to configured canonical ports.
- `switchyard_uncheckout`: stop canonical port mappings.
- `switchyard_down`: stop Switchyard-managed services.

For startup, mapping and stop tools, supply `services` as an array like
`["web"]`. An empty array can affect all services. Use
[Switchyard 0.1.2 or later](docs/quickstart.md#upgrading-from-011) for these actions.

Choose service names from `configured_services`, review `configured_profiles`
and check `env_warnings` before creating a worktree. See the
[agent workflow](AGENT_INTERFACE.md#mcp-tool-order) for tool arguments.

## Tool Annotations

Tool annotations are hints. The client controls approval.

- Discovery tools such as `switchyard_brief`, `switchyard_where`, and
  `switchyard_logs` are marked read-only and closed-world.
- `switchyard_up` is marked as a potentially destructive/open-world mutation
  because it executes configured project commands.
- `switchyard_checkout` is marked as a local, non-destructive mutation because
  it starts Switchyard-managed port forwarders.
- `switchyard_create`, `switchyard_uncheckout`, and `switchyard_down` are
  marked local destructive mutations because they create filesystem/git state or
  stop local runtime state.

## Structured Output

Tools advertise an MCP `outputSchema`. Read `structuredContent` on successful
calls, for example `{"services": []}` from `switchyard_status` before startup.
A resource read instead returns text in `contents[0].text`. Parse that text
as JSON for the brief and doctor.

If any target fails to stop, `switchyard_down` and `switchyard_uncheckout`
return `isError: true` even when other targets stopped successfully. Review
the separate target outcomes in `structuredContent.messages`. Refresh `switchyard_brief`
for the affected branch. Successful targets stay stopped. Failed or
unverified targets retain their records. Confirm ownership before retrying.

If env sync fails after registration, locate the worktree with
`switchyard_list`. A repeated `switchyard_create` can return
`created: false` for that existing checkout without syncing anything.
Check and repair configured links and copies manually before startup.

## Safety

Keep client approval enabled for **all five actions**. Create a worktree
only when requested. Review configured commands before approving startup
and limit runtime changes to the requested branch and services.

- Never replace existing env targets without explicit approval for `force_env`.
- When called from a registered worktree `cwd`, `switchyard_uncheckout` and
  `switchyard_down` default to that worktree's branch. From the project root,
  an omitted branch still means all matching Switchyard-managed runtime state.
- A running tool cannot yet be interrupted mid-call. If a client stops waiting,
  inspect the project brief and worktree list before retrying a mutation.
- Tool `cwd` must stay within the selected project or its registered worktrees.
  Avoid an absolute project path, `cwd` or the legacy `--cwd` flag in client config.
