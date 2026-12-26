# Changelog

## 0.1.2 - 2026-12-27

- The generated Python server binds to the configured host. Existing projects
  should check that their command includes `--bind {host}` and uses loopback.
- Switchyard recognizes managed Python processes on macOS even when the
  process name differs from the interpreter command. Failed stops are reported.
- CLI and MCP lookups reject stale service records and ambiguous branch names.
- The [manual](https://switchyard.hwendev.com/docs/) has a dedicated
  [Quickstart](https://switchyard.hwendev.com/docs/quickstart/) with a PyPI
  install, configuration preview and two local worktrees.

## 0.1.1 - 2026-06-23

- Runtime commands execute as parsed argv without a shell, with quoted placeholders preserved.
- Service and checkout logs are truncated on each managed start so `recent_errors` does not report stale failures.
- Proxy reuse now verifies the active proxy belongs to the same local Switchyard registry.
- CLI and MCP log readers refuse registry records that point outside Switchyard's private log directory.
- Runtime profiles can select service groups and shared environment values for CLI and MCP startup.

## 0.1.0 - 2026-06-23

- Initial CLI for worktree-scoped local runtimes.
- Dynamic port allocation and stable `.localhost` service URLs.
- Env file link/copy support for worktrees.
- Service registry, logs, status, `where`, and compact `brief` output.
- `status --json` returns a `services` object envelope for agent parsers.
- Compact `brief` output lists configured service names even before services are running.
- Checkout mappings in compact `brief` output.
- Compact `brief` output reports missing configured env sources.
- Machine-readable `init --dry-run --json` for first-run setup previews.
- Machine-readable `doctor --json` for setup and release harnesses.
- `doctor --json` and `switchyard_doctor` report missing configured env sources.
- Machine-readable action output and error envelopes for `create`, `list`, `up`, `down`, `checkout`, and `uncheckout`.
- Machine-readable `logs --json` with structured log tail lines.
- Built-in local HTTP reverse proxy and canonical checkout forwarder.
- Stdio MCP server for agent-readable runtime state.
- MCP tool annotations for read-only discovery and local mutation safety hints.
- MCP output schemas for structured agent tool results.
- MCP resources expose project brief, doctor, and agent guide context without initializing state.
- MCP prompts expose read-only runtime handoff and branch runtime workflows.
- MCP input schemas describe registered-worktree branch defaults for safer agent calls.
- MCP tools reject non-string cwd, branch, and service arguments instead of coercing them.
- MCP tools reject unknown arguments so typos cannot silently broaden actions.
- MCP JSON-RPC validation rejects malformed params, protocol versions, tool names, and argument objects.
- One-command Codex MCP setup with `switchyard mcp install`.
- Generated MCP config uses local project aliases so users do not hand-maintain project paths.
- MCP help hides the `--cwd` compatibility escape hatch from normal setup.
- MCP help shows setup subcommands as optional so bare `switchyard mcp` is clearly valid.
- MCP aliases require an exact registered `switchyard.toml` instead of climbing to parent configs.
- MCP tool calls stay pinned to the server project even when `cwd` points at a nested checkout with its own config.
- MCP setup preserves explicit `SWITCHYARD_HOME` in generated Codex config.
- MCP setup refuses silent alias repoints across projects unless `--force` is used.
- MCP setup preserves existing per-tool Codex approval settings on reinstall.
- MCP dry-run output explains that aliases are not registered during dry runs.
- MCP setup chooses a launchable server command while keeping project lookup on local aliases.
- MCP setup commands expose machine-readable JSON for agents and scripts.
- MCP setup JSON returns `ok: false` error envelopes for setup failures.
- MCP alias inspection JSON reports the local registry `home` and `state_path`.
- `switchyard mcp smoke` verifies path-free MCP setup with temporary local state.
- Pathless MCP server startup auto-pins to the nearest `switchyard.toml`.
- MCP startup from registered worktrees now uses the parent project and branch-scoped defaults.
- MCP install writes the full Codex config block directly instead of shelling out to `codex mcp add`.
- MCP setup help describes the generated Codex config path instead of obsolete shell commands.
- MCP worktree create/list tools for agent-managed branch runtimes.
- MCP checkout/uncheckout tools for canonical local port mappings.
- MCP tool calls can target registered worktree paths for current-branch context.
- MCP stop actions default to the registered worktree branch when called from one.
- `switchyard mcp projects --json` lists registered local MCP project aliases.
- CLI state commands resolve registered worktree parent project and branch context.
- CLI stop actions default to the registered worktree branch when run inside one.
- Service commands can reference peer `{service_url}` and `{service_port}` placeholders.
- Generated JS first-run configs pass `{port}` to dev scripts instead of assuming a default port.
- Config validation rejects non-string or empty `[project].worktree_root` values.
- Config validation rejects non-loopback proxy and service bind hosts.
- Internal proxy/forward serve commands reject non-loopback hosts.
- Bundled Codex skill with `switchyard skill show/install`.
- Hardened release readiness, benchmark, and PyPI publish harnesses.
- PyPI metadata advertises the tested Python versions and source/documentation links.
- Release gates smoke installed-wheel MCP setup and stdio server behavior.
- Agent and contributor docs align with the shipped MCP server and release smoke gate.
- Agent docs clarify explicit env replacement safety with `--force-env`.
- Minimal sdist allowlist with package-content checks.
- Pinned CI actions and multi-run benchmark release gate.
- Validated example configs, including a full-stack peer-placeholder example.
