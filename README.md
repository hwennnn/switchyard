# <img src="https://raw.githubusercontent.com/hwennnn/switchyard/main/docs/assets/logo.svg" alt="" width="32" height="32" align="absmiddle">&emsp13;Switchyard

Run the same HTTP app on two Git branches at once. Switchyard gives each
worktree its own service ports, local URLs and logs. Coding agents can inspect
a branch through CLI JSON or MCP.

## Install

Use Python 3.11+, Git and [pipx](https://pipx.pypa.io/stable/how-to/install-pipx.html).

```sh
pipx install switchyard-dev
switchyard --version
```

The [PyPI package](https://pypi.org/project/switchyard-dev/) installs both
`switchyard` and its short alias `sy`.

## Preview your project

From the root of a trusted Git repository, preview the proposed
`switchyard.toml` without writing it or starting a service.

```sh
switchyard init --dry-run --json
```

Look for the proposed server command in `detected_service.command`.
Follow the [Quickstart](https://switchyard.hwendev.com/docs/quickstart/)
to [run two worktrees](https://switchyard.hwendev.com/docs/quickstart/#run-two-worktrees).
The server demo requires 0.1.2 or later. With 0.1.1, stop after the preview.

## Working with agents

In a configured project, `switchyard brief --json` shows configured services,
runtime state and recent errors. Agents that support local MCP over stdio
can launch `switchyard mcp` in the project and read `switchyard://project/brief`.

Treat service commands as trusted project code. They inherit your environment,
and linked files can be shared across worktrees. Keep approval enabled for
creating worktrees, starting or stopping processes and changing port mappings.
Keep local state and logs private.

[Documentation](https://switchyard.hwendev.com/docs/) ·
[Connect with MCP](https://switchyard.hwendev.com/MCP/) ·
[Agent interface](https://switchyard.hwendev.com/AGENT_INTERFACE/) ·
[CLI and configuration](https://switchyard.hwendev.com/API/) ·
[How it works](https://switchyard.hwendev.com/ARCHITECTURE/)
