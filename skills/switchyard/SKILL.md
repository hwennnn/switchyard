---
name: switchyard
description: Use when Codex is working in a repository that uses Switchyard, or when the user asks to inspect, start, stop, debug, or configure local runtimes for parallel agent worktrees, localhost port conflicts, service URLs, logs, MCP setup, or agent-readable runtime state.
---

# Switchyard

## Overview

Switchyard gives every agent worktree its own local runtime identity: services,
dynamic ports, stable URLs, logs, changed files, and recent errors. Use its
compact state before broad shell exploration.

## First Move

If the project has no `switchyard.toml`, preview first-run setup without writing
files:

```sh
switchyard init --dry-run --json
```

Review commands and env links before writing config. Check that the app
honors its allocated port and binds to loopback. A child process can ignore
`HOST`. New worktrees need committed source files and their own app dependencies.

Once configured, prefer the smallest state query that answers the question:

```sh
switchyard doctor --json
switchyard brief --json
```

Read `env_warnings` from `switchyard brief --json`,
`switchyard://project/brief`, `switchyard doctor --json`, or
`switchyard_doctor` before creating worktrees; missing env sources should be
fixed or reported.
Use `configured_services` from `switchyard brief --json` or
`switchyard://project/brief` to choose valid service names before calling
`switchyard_where`, `switchyard_logs`, or `switchyard_up`.

If MCP tools are available, use this order:

1. Read `switchyard://project/brief` if MCP resources are available, otherwise call `switchyard_brief`
2. `switchyard_where`
3. `switchyard_logs`
4. `switchyard_create` only when a missing branch runtime is needed
5. `switchyard_up`, `switchyard_checkout`, `switchyard_uncheckout`, or `switchyard_down` only when runtime changes are needed

`switchyard://project/doctor` exposes project setup and `env_warnings`.
`switchyard://agent/guide` exposes a short read-only workflow guide.

If MCP prompts are available, `switchyard_runtime_handoff` starts a read-only
runtime inspection workflow, and `switchyard_branch_runtime` guides branch
runtime setup while leaving all mutations to explicit tools.

MCP tool annotations mark discovery tools as read-only, `switchyard_up` as a
conservative project-command action, and runtime tools as mutations; still keep
user approval enabled for mutation tools.

## CLI Workflow

Inspect state:

```sh
switchyard list --json
switchyard status --json
switchyard where web feature/name --json
switchyard logs web --branch feature/name -n 120 --json
```

Use exact branch names from `switchyard list --json`. Never substitute a URL
slug or a similarly named branch, even if the names normalize to the same
slug. Check `git worktree list` if the current checkout differs from the record.

Compare `url`, `port`, `pid`, and `log_file` from `where` for each branch.
For a forwarder log, use `switchyard brief feature/name --json` and read
`checkouts[].log_file` for the matching service. New forwarders write to
`checkouts/<service>.log` under the branch log directory. The service has
its own log. Profile env cannot override runtime command placeholders such
as `{host}`, `{port}`, `{branch}` or `{url}`, or the assigned `HOST` and `PORT`.
Check `configured_profiles` before passing `--profile`. From the project root,
always specify the intended branch for `down` and `uncheckout` unless asked
to affect all matching branches. Other projects may share the proxy.

Start or stop services only when the user asked or verification requires it:

```sh
switchyard up feature/name web api --json
switchyard checkout feature/name web --json
switchyard down --branch feature/name web --json
```

Action JSON returns an `ok` field and a JSON error envelope on failure.
For `down` and `uncheckout`, a nonzero exit or MCP `isError: true` can mean
a partial stop. Review CLI `messages` or MCP `structuredContent.messages`
when available. Successful targets stay stopped. Failed and unverified
targets retain their records. Refresh the branch brief and confirm ownership
before retrying the remaining targets.

In `switchyard.toml`, service commands can reference their own `{port}` and
peer placeholders such as `{api_url}`, `{api_port}`, or `{db_main_port}` for a
hyphenated `db-main` service.

## MCP Setup

Preview with `switchyard mcp install --dry-run --json`. For a trusted project,
choose one authorized setup action inside the repo. Both register an alias,
and only `install` writes Codex config.

```sh
switchyard mcp install
# Or print the config for manual setup
switchyard mcp config
```

If the server is launched directly, run `switchyard mcp` from the project or any
child directory; it resolves the nearest `switchyard.toml` automatically. Avoid
hard-coded project path args in normal setup.
From a Switchyard-registered worktree, MCP defaults to that worktree's branch
while still using the parent project as the server boundary.

`switchyard mcp install` detects the project root, registers a local project alias,
and writes the server block to `$CODEX_HOME/config.toml` (default
`~/.codex/config.toml`).
`switchyard mcp config` registers the same alias and prints the trusted config
snippet with `args = ["mcp", "--project", "name"]`, keeping setup free of
hard-coded project paths. If there is no external `switchyard` executable,
the current Python interpreter can launch the module with
`args = ["-m", "switchyard", "mcp", "--project", "name"]`. If that interpreter
is also inside the project, setup uses the bare command `switchyard`. Make
sure the client can find a trusted installation on its PATH. Generated MCP client
config should not contain `cwd`, `--cwd`, or an absolute project path. Keep
approval enabled for tools that create worktrees, start port forwarders, or
start/stop services.
If `SWITCHYARD_HOME` is set during setup, generated config includes an
`[mcp_servers.name.env]` table so the alias state is available when the MCP
client launches later.
Use `switchyard mcp config --json` or
`switchyard mcp install --dry-run --json` when an agent needs machine-readable
setup details or setup errors instead of prose/TOML scraping.
Use `switchyard mcp projects --json` to inspect registered aliases and confirm
the local `home`/`state_path` used for alias lookup.
Use `switchyard mcp smoke --json` from a configured project when you need to
verify path-free setup end to end with temporary local state.
Use `--name` for multiple projects; use `--force` only when intentionally
replacing an alias.

## Safety

- Treat `switchyard.toml` commands as executable project code.
- Do not replace existing env targets unless the user explicitly asked for
  `--force-env`; never add tracked secret files.
- If env sync fails after registration, locate the existing worktree with
  `switchyard list --json`. Repeating `create` does not repair it. Verify
  and manually restore missing links or copies before startup.
- Before forced env replacement, safeguard local edits privately. On failure,
  preserve the worktree, target and any backup. Never log backup contents.
  If directory rollback fails, preserve the reported
  `.switchyard-recovery-<suffix>/previous` beside the target.
- Do not kill processes that Switchyard did not launch. A matching command
  or stored PID alone is insufficient. Switchyard retains unverified legacy
  records without `process_identity` while the process group exists.
  Confirm the launch session, worktree, start time and listener before asking
  the owner to stop it through the original session or supervisor. Verify
  workers have exited before retrying. Leave uncertain records untouched.
- After backend loss, stop using the old URL or port. Confirm ownership
  before removing a mapping, restarting or sending application traffic.
  A still-live backend can release its port. Managed checkout identity checks
  cannot detect another listener taking that port while the original process lives.
- Prefer targeted service actions over broad runtime changes.
- Treat `switchyard_create` as a visible filesystem/git action.
- Treat `switchyard_checkout` as a visible local port-forwarding action.
- Treat `switchyard_uncheckout` as a visible local port-forwarding action.
- When calling MCP stop tools from a registered worktree `cwd`, omit `branch`
  only when you intend to target that worktree's branch.
- Keep local scratch/research notes out of public commits.
