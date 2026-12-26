# Agent *Interface* {#how-agents-use-switchyard}

Inspect a running branch without changing it. Follow `web` on
`feature/login` from [Fast Start](index.md#run-two-worktrees).

## Read a branch runtime {#best-commands-for-agents}

Run these commands from the project root. For MCP, start with
[the project brief](#mcp-tool-order).

<div class="steps inspection" markdown>
<section markdown>

### Brief

```sh
switchyard brief feature/login --json
```

Match the branch in `services`. A name in `configured_services` alone
does not mean it started. In its registered worktree,
`switchyard brief --json` selects the branch automatically.

</section>
<section markdown>

### Where

```sh
switchyard where web feature/login --json
```

Use the returned URL and port. Report a missing or stale service before
considering a restart.

</section>
<section markdown>

### Logs

```sh
switchyard logs web --branch feature/login -n 120 --json
```

Each entry in `logs` contains `service`, `branch`, `log_file` and the tail
`lines`. For a canonical port issue, use the [forwarder log](API.md#brief-json).

</section>
</div>

### Example brief

```json
{
  "project": "atlas",
  "branch": "feature/login",
  "configured_services": ["web"],
  "services": [
    {
      "service": "web",
      "branch": "feature/login",
      "status": "running",
      "url": "http://web.feature-login.atlas.localhost:7331",
      "port": 41000
    }
  ],
  "env_warnings": [],
  "recent_errors": []
}
```

## Changes that need approval

!!! warning "Confirm the branch and action"
    Change a runtime only on request. Pick only the approved action, then
    check the returned `messages` and the branch brief.

### Start web

```sh
switchyard up feature/login web --json
```

### Stop web on Login

```sh
switchyard down --branch feature/login web --json
```

### Map Search to a fixed port

In the [Atlas example](ARCHITECTURE.md#canonical-checkout),
Login already owns 41000 and Search runs on 41001. Checking out Login adds
no mapping. Search cannot claim 41000 while Login holds it.

If Login has stopped, 41000 is free and Search still runs on 41001,
request approval to forward 41000 to Search. Once approved, run this command.

```sh
switchyard checkout feature/search web --json
```

Check the messages, then verify that `checkout.listen_port` is 41000 and
`checkout.target_port` is 41001. A missing `checkout` means the mapping
is unverified.

```sh
switchyard where web feature/search --json
```

With separate approval, remove only the mapping. Run the same `where`
command again to confirm Search still runs on 41001 without `checkout`.

```sh
switchyard uncheckout --branch feature/search web --json
```

For `down` and `uncheckout`, omitting the branch at the project root targets
all matching branches. In a registered worktree it targets that branch.
Check [failed stops](API.md#failed-stops) before retrying.

## Check a new project

**Check setup.** In a new repository, preview the proposed config before
writing files.

```sh
switchyard init --dry-run --json
```

With `switchyard.toml` in place, check for missing env sources in
`env_warnings` and get the exact registered branch names.

```sh
switchyard doctor --json
switchyard list --json
```

## MCP Server

Follow the [MCP guide](MCP.md#codex) to connect Codex. For an existing
connection, start with `switchyard://project/brief` or call
`switchyard_brief` with `{}`. Check the project and branch before acting.
A registered worktree uses the parent project config and defaults to its own branch.

- Read `switchyard://project/doctor` for setup or `switchyard://agent/guide` for workflow guidance.
- If prompts are available, use `switchyard_runtime_handoff` to start an investigation or `switchyard_branch_runtime` to plan a branch setup.
- Reading a resource does not initialize Switchyard state. Prompts are read-only templates.

**Diagnose a setup error**

Run `switchyard mcp smoke --json` to test a temporary installation.
For an existing connection, compare `home` and `state_path` from
`switchyard mcp projects --json` with the client's `SWITCHYARD_HOME`
in the generated `[mcp_servers.name.env]` table for that alias.

Use `switchyard mcp install --dry-run --json` to inspect the launch command.
It can fall back to the current Python interpreter. Avoid adding an
absolute project path or `--cwd`. For manual setup, `switchyard mcp config --json`
registers the default alias and returns the TOML. See the [tool list](API.md#mcp-tools)
for actions that require approval.

## Codex Skill

The optional skill gives Codex workflow instructions. Review them first.

```sh
switchyard skill show
```

To install them under `~/.codex/skills/switchyard`, run the following.

```sh
switchyard skill install
```

## Token-Saving Workflow

Read the brief once. Use `changed_files` to locate edits and `recent_errors`
to choose a log. The brief includes up to 50 changed files and 20 recent
errors. Check Git or the service log directly if you need more history.

## Stable Env Vars

Each service receives:

```txt
SWITCHYARD=1
SWITCHYARD_PROJECT
SWITCHYARD_PROJECT_SLUG
SWITCHYARD_BRANCH
SWITCHYARD_BRANCH_SLUG
SWITCHYARD_SERVICE
SWITCHYARD_PORT
SWITCHYARD_URL
```

For example, when both `web` and `api` are allocated or running on the branch,
Switchyard supplies these values at launch.

```txt
SWITCHYARD_WEB_URL
SWITCHYARD_WEB_PORT
SWITCHYARD_API_URL
SWITCHYARD_API_PORT
```

Service commands can also use peer placeholders such as `{web_url}`,
`{web_port}`, `{api_url}`, and `{api_port}`. For hyphenated service names, use
underscores in placeholders, such as `{db_main_port}`.

## MCP Tool Order

1. Read `switchyard://project/brief` or call `switchyard_brief` with `{}`.
2. For a running service, call `switchyard_where` with the exact branch and service.
3. If you need logs, call `switchyard_logs` for the same target.

Use these arguments for `switchyard_where` in the Atlas example.

```json
{"service": "web", "branch": "feature/login"}
```

For `switchyard_logs`, add a line count between 1 and 300.

```json
{"service": "web", "branch": "feature/login", "lines": 120}
```

Keep approval enabled for `switchyard_create`, `switchyard_up`,
`switchyard_checkout`, `switchyard_uncheckout` and `switchyard_down`.
Create a missing worktree only on request. The same [branch scope and safety
rules](MCP.md#safety) apply to MCP stop actions.
