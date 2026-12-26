# Contributing

Switchyard is intentionally small. Before adding a dependency or large abstraction, prefer:

1. A stdlib implementation.
2. An adapter boundary.
3. A documented limitation.

## Install from source

For regular use, follow the [Quickstart](https://switchyard.hwendev.com/docs/quickstart/).
To work on Switchyard, use Git and Python 3.11+ in a POSIX shell. Start
with a fresh checkout or skip the first two commands in an existing one.

```sh
git clone https://github.com/hwennnn/switchyard.git
cd switchyard
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
python3 -m switchyard --version
git rev-parse HEAD
```

Record the commit when reporting a source issue. An unreleased checkout
can report the same version as the package on PyPI.

## Verify a change

Run these commands at the repository root in the activated environment.
The source checkout has no root `switchyard.toml`. The release check runs
the unit suite, local service and MCP smoke tests, and benchmarks. Use a
machine that permits loopback listeners and Git worktrees.

```sh
python3 scripts/release_check.py --skip-package
```

To repeat just the benchmarks, run `python3 scripts/benchmark.py --runs 3`.
The gate requires median MCP initialization and doctor time below 2.5 seconds,
median service startup below 5 seconds, and a brief under 12,000 bytes and
3,000 estimated tokens. Source size must stay below 250,000 bytes.

The full gate also downloads build tools, checks the distributions and
tests an installed wheel. The wheel must be smaller than 350,000 bytes.
This command does not publish anything.

```sh
python3 scripts/release_check.py
```

## Design Principles

- Local-first.
- Headless first, UI later.
- Agent-readable by default.
- Works with existing tools.
- Owns only the processes it starts.
- Small config, explicit escape hatches.

## Pull Requests

Good first areas:

- WebSocket support in the built-in proxy.
- Caddy backend adapter.
- Portless backend adapter.
- Worktrunk worktree adapter.
- Docker Compose adapter.
- Better health checks.

MCP protocol changes should update the compatibility fixtures in
`tests/fixtures/mcp_*.jsonl` and keep `scripts/release_check.py` consuming them.
