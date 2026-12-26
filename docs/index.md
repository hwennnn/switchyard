<section class="hero" markdown>
# Switchyard Docs

Give each AI agent worktree its own local HTTP runtime: ports, URLs, logs, and
agent-readable status without a cloud control plane.

[Run two branches](#fast-start) or [connect an MCP client](MCP.md).
</section>

<div class="doc-grid" markdown>
<a class="doc-card" href="API/" markdown>
**API Reference**
<span>CLI commands, JSON envelopes, MCP resources/tools, config, env vars, and state.</span>
</a>

<a class="doc-card" href="MCP/" markdown>
**MCP Guide**
<span>Path-free setup, local project aliases, resources, prompts, tools, and approval boundaries.</span>
</a>

<a class="doc-card" href="AGENT_INTERFACE/" markdown>
**Agent Interface**
<span>The expected agent workflow: brief first, focused logs, explicit local mutations.</span>
</a>

<a class="doc-card" href="ARCHITECTURE/" markdown>
**Architecture**
<span>The small pieces: CLI, config, registry, process runner, proxy, and adapter boundaries.</span>
</a>
</div>

## Why It Helps

Switchyard is for the awkward middle layer between git worktrees and local
servers. It gives each branch a discoverable runtime: stable local URLs,
allocated ports, logs, JSON state, and MCP resources that agents can inspect
without guessing which terminal started what.

## Fast Start

Use Git, Python 3.11+ and pipx. On macOS you can install pipx with
`brew install pipx`, run `pipx ensurepath`, then restart your terminal.

```sh
pipx install switchyard-dev
switchyard --version
```

From a trusted Git repo with a commit, preview and create the configuration.
Skip these two commands if you already have `switchyard.toml`.

```sh
switchyard init --dry-run
switchyard init
```

Check the env links and service command. The app must bind to loopback and
use the assigned port. The [README walkthrough](https://github.com/hwennnn/switchyard#quick-start)
includes a Python example. For a service named `web`, create two new branches.

```sh
switchyard doctor --json
switchyard create feature/login
switchyard create feature/search
switchyard list --json
```

Install app dependencies in each worktree as needed. Back in the original
checkout, compare the URLs, ports, PIDs and log paths.

```sh
switchyard up feature/login web
switchyard up feature/search web
switchyard where web feature/login --json
switchyard where web feature/search --json
switchyard logs web --branch feature/search --json
```

Open both URLs, then stop each branch separately. Worktrees remain on disk.

```sh
switchyard down --branch feature/login web
switchyard brief feature/search --json
switchyard down --branch feature/search web
```

Only run `switchyard proxy stop` when no other runtime needs the shared proxy.
For agent setup, preview `switchyard mcp install --dry-run --json` before
writing Codex configuration. See the [MCP guide](MCP.md).
