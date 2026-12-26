# Security

Switchyard runs local developer commands. Treat `switchyard.toml` as executable configuration.

On PyPI 0.1.1 the generated Python server can listen on all interfaces.
On macOS, a stale record reported by `down` can leave a listener running.
Use the [Quickstart preview](https://switchyard.hwendev.com/docs/quickstart/)
before running any service. Verify the listener and its owner independently.
Stop only a confirmed process through its original launcher or supervisor.

## Local defaults

- The proxy binds to `127.0.0.1` by default.
- Does not expose services publicly through its proxy. Child processes can
  ignore `HOST`. Review their bind arguments and the files they serve.
- Rejects proxy and service bind hosts outside `127.0.0.1`, `localhost`, or `::1`.
- Does not use ngrok, Tailscale, or LAN sharing in v0.
- Review generated env links before creation. Env sync uses the configured paths.
- Rejects env file paths that escape the project/worktree.
- Serializes runtime operations per project to reduce port/state races.
- Treat a PID or matching command line alone as insufficient proof of ownership.
- Pins MCP tool calls to the server startup directory or registered worktrees.
- Parses service commands with shell-like quoting and executes them without a shell.
- Treat the local registry as trusted input. Keep other users from modifying it.

## Local state

By default, `~/.switchyard` holds `state.json`, logs and managed worktrees.
Use a private `SWITCHYARD_HOME` to change this location. A configured
`project.worktree_root` can place worktrees elsewhere. Keep that directory
out of Git when it is inside a checkout. Worktrees share a user account and
can share credentials. Logs, error excerpts and MCP responses can contain
private paths or application data. Redact them before sharing.

## Reporting

Report vulnerabilities through GitHub private vulnerability reporting when it is
enabled for the repository. If private reporting is unavailable, ask for a
private security contact in a minimal public issue. Keep technical details and
local secrets private.

## Local Secrets

Use `env.link` for files like `.env.local` when you want every worktree to see the same local secret file.

Use `env.copy` only when you want a point-in-time copy.

Make sure secret files are gitignored. Before authorizing `--force-env`, save
any local edits in a private backup outside Git. Check whether the target is
a link before copying or restoring it. Writing through a link can change the
shared source for every worktree.

If preflight rejected an unsafe source before Git created a worktree, fix the
source and retry creation. If the error says the worktree was registered but
env sync failed, use the existing checkout. Compare every `env.link` and
`env.copy` path with its source under the original project root. Manually
restore missing links to the intended source and missing copies as private,
independent files. Preserve any edited targets and check permissions before
starting services. Repeating `create` does not rerun sync for that checkout.

If replacement fails or is interrupted, stop further sync attempts.
When a forced replacement involving a directory cannot restore the original,
look beside the target for `.switchyard-recovery-<suffix>/previous`. Use the
exact recovery path in the error. A successful replacement normally removes
this rollback copy.

Preserve the target, any recovery copy and any remaining staging directory.
These can contain secrets. Inspect them locally without
printing their contents into logs. Compare against your private backup, restore
the intended file or directory only after confirming the destination, and
verify permissions and link targets before removing any recovery copy.
Do not assume a failed operation restored all paths.

`env.link` and `env.copy` accept relative paths inside the repository only.
Absolute paths, `..`, and empty path components are rejected before filesystem
mutation.

Service commands inherit the environment of the shell that starts Switchyard.
Start Switchyard from the environment you intend those local processes to see.
Commands are split like shell argv, but are not run through a shell. Put pipes,
redirects, `&&`, or other shell features in a checked-in script and call that
script from `switchyard.toml`.

## MCP

Preview setup from inside a trusted project with
`switchyard mcp install --dry-run --json`. The preview does not register
an alias. Both setup commands below register an alias, so choose one.

To write the server block to `$CODEX_HOME/config.toml` (default
`~/.codex/config.toml`), run

```sh
switchyard mcp install
```

To print the block for manual setup, run

```sh
switchyard mcp config
```

The installed/generated config pins project lookup to a local project alias
registered from the detected root. The generated TOML uses
`args = ["mcp", "--project", "name"]`, so normal setup should not require
hard-coded path arguments, `cwd`, or `--cwd` in MCP client config.
Setup skips project-local executables. Without an external Switchyard executable, setup can use the
current Python interpreter with
`args = ["-m", "switchyard", "mcp", "--project", "name"]`. If that interpreter
is also project-local, the client must resolve `switchyard` on its PATH.
Direct `switchyard mcp`
startup from a project or child directory auto-pins to the nearest
`switchyard.toml`. Tool calls can only load the alias's project, subdirectories
under it, or worktrees already registered for that project.
If `SWITCHYARD_HOME` is set during setup, generated config includes an
`[mcp_servers.name.env]` table so the MCP server resolves aliases from the same
local state directory when the client launches later.
If startup happens from a registered worktree, the server keeps the parent
project as its boundary and treats that worktree as the default request cwd.
Managed worktrees may still be created in Switchyard's configured local
worktree directory, such as `SWITCHYARD_HOME` or `[project].worktree_root`.
`[project].worktree_root` must be a non-empty string path.
Keep approval enabled for
`switchyard_create`, `switchyard_up`, `switchyard_checkout`,
`switchyard_uncheckout`, and `switchyard_down`, because those tools create
worktrees, start port forwarders, or start and stop local processes.
The MCP tool list also includes read-only/destructive/idempotent hints for
clients that surface tool risk in their approval UI.
MCP resources such as `switchyard://project/brief`,
`switchyard://project/doctor`, and `switchyard://agent/guide` are read-only and
do not initialize Switchyard state.
MCP prompts such as `switchyard_runtime_handoff` and
`switchyard_branch_runtime` are read-only templates. Review any actions a
client proposes after reading them.
