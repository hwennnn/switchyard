# Architecture

One HTTP proxy serves both Atlas worktrees. The request’s Host header tells
Switchyard which `web` process should receive it.

<figure class="routing" aria-label="Atlas HTTP routing example">
<figcaption>Atlas <em>routes</em> <span>Example · HTTP</span></figcaption>
<div class="junction">
<div class="dispatcher">
<svg viewBox="0 0 112 92" width="112" aria-hidden="true" fill="var(--paper)" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round">
<path d="M9 59 56 36 103 59 56 83Z" fill="var(--line)" stroke="none"/>
<path d="M14 51 56 30 98 51V62L56 83 14 62Z"/><path d="M14 51 56 72 98 51M56 72V83"/>
<path d="M21 33 56 15 91 33V53L56 71 21 53Z" fill="var(--accent)"/>
<path d="M21 33 56 51 91 33 56 15Z" fill="var(--paper)"/>
<path d="M56 51V71M28 40V50M33 43V53M38 45V55M43 48V58M64 54 84 44M64 60 84 50"/>
<path d="M13 25 56 4 99 25V30L56 52 13 30Z"/>
<path d="M13 25 56 47 99 25M56 47V52"/>
<path d="M34 24 47 30Q56 34 63 26L72 19M45 17 74 31" stroke="var(--orange)" stroke-width="3" fill="none"/>
<circle cx="34" cy="24" r="2.5"/><circle cx="72" cy="19" r="2.5"/><circle cx="45" cy="17" r="2.5"/><circle cx="74" cy="31" r="2.5"/>
</svg>
<strong>Local proxy</strong><code>127.0.0.1:7331</code>
</div>
<svg class="tracks-map" viewBox="0 0 140 200" preserveAspectRatio="none" aria-hidden="true" fill="none">
<path class="to-login" d="M0 100H27C72 100 63 50 113 50H140"/>
<path class="to-search" d="M0 100H27C72 100 63 150 113 150H140"/>
<path class="sleepers" d="M0 100H27C72 100 63 50 113 50H140M27 100C72 100 63 150 113 150H140"/>
</svg>
<div class="destinations">
<div class="to-login"><strong>Login</strong> <code>127.0.0.1:41000</code><samp>web.feature-login.atlas.localhost</samp></div>
<div class="to-search"><strong>Search</strong> <code>127.0.0.1:41001</code><samp>web.feature-search.atlas.localhost</samp></div>
</div>
</div>
</figure>

In the [Atlas demo](docs/quickstart.md#run-two-worktrees), both URLs use port **7331**.
The [proxy](#local-proxy) looks up the host and receiving port in the
[registry](#registry). It sends `web.feature-login.atlas.localhost` to
Login on **41000** and `web.feature-search.atlas.localhost` to Search on
**41001**. Your assigned ports may differ.

## CLI

```sh
switchyard where web feature/login --json
```

For a running service, compare `url` and `port` in the
[service record](API.md#where-json). The URL uses the proxy port.
The service listens on the assigned backend port.

Both `switchyard` and `sy` use Python's standard library `argparse`.
The runtime has no mandatory third-party dependencies.

## Project Config

The [project config](API.md#switchyardtoml) supplies the inputs to startup.
A registered worktree uses the parent project's `switchyard.toml`.

- Project name.
- Env files to link or copy.
- Proxy host/port/TLD.
- Port allocation range.
- Services, commands and optional profiles.

Service commands are parsed with shell-like quoting and executed without a
shell. Put pipes, redirects, `&&`, or other shell behavior in a script and call
that script from `command`.

## Registry

By default Switchyard stores its registry here.

```txt
~/.switchyard/state.json
```

The registry tracks the following state.

- Project roots and MCP aliases.
- Worktree paths.
- Service PIDs and process identities.
- Dynamic ports.
- Stable hostnames.
- Log paths.
- Proxy PIDs.
- Canonical checkout forwarders.

With `SWITCHYARD_HOME` set, look for `state.json` there. A recorded PID
alone cannot establish ownership. Use [status](API.md#status-json) to
distinguish running and stale records.

## Process Runner

When both Atlas worktrees request 41000, the first can take it if free.
The second gets another available port. `switchyard up` launches each
service in its worktree with the following settings.

- `start_new_session=True`, so each service starts in a separate session.
- stdout and stderr written to a fresh service log on each managed start.
- Dynamic `PORT` and Switchyard metadata env vars.

`down` checks recorded process identity and stops the managed
process group. It removes an associated checkout first. It leaves the
shared proxy running. Only its owner should [stop the proxy](docs/quickstart.md#stop-the-demo)
once all users are done.
If a stop fails, inspect the [target outcomes](API.md#failed-stops).

## Local Proxy

The built-in proxy listens on one local port, usually `127.0.0.1:7331`.

Unlike a service’s preferred port, this port is fixed. If another listener
owns it, choose a free proxy port before starting. A healthy managed proxy
can serve several projects sharing the same registry.

The proxy uses the receiving proxy port and the Host header to select a runtime.
For example, on port 7331 an incoming request might route as follows.

```txt
web.feature-login.atlas.localhost:7331 -> 127.0.0.1:41000
```

Use the returned URL and check these limits when diagnosing a request.

- The proxy serves HTTP without TLS or full WebSocket support.
- Ambiguous routes fail closed. If multiple runtimes match the same host
  on the same proxy port, the proxy returns HTTP 502. Compare their `where` results and choose
  distinct project or branch slugs.
- Uploads with a `Transfer-Encoding` header currently receive HTTP 501.
  For a known-size body, send a `Content-Length` instead.

## Canonical Checkout

Some clients require a fixed port. Suppose `web` on `feature/search`
received 41001 because `feature/login` owned 41000. Once 41000 is free,
an approved `switchyard checkout feature/search web` can forward HTTP
to the running search service.

```txt
127.0.0.1:41000 -> 127.0.0.1:41001
```

If the port is still occupied, Switchyard skips the mapping. Check the
command messages and the [`checkout` field](API.md#where-json) before use.

Managed checkout forwarders check the recorded backend process identity
before and after connecting. A failed identity check returns HTTP 502.
These checks cannot prove which process owns the listening socket. If the
original process stays alive but releases its port, another listener can
receive requests. Stop using the mapping and verify the listener before
sending more traffic.

## Adapter Roadmap

These are proposed integrations. The built-in proxy handles HTTP today.

- Worktrunk adapter for worktree creation.
- Portless, Caddy, Traefik or Nginx adapter for production-grade local URL/TLS/WebSocket routing.
- Docker Compose adapter for container stacks.
- process-compose or Overmind adapter for advanced process supervision.
- `socat` adapter for raw TCP canonical port checkout.

## MCP Compatibility

The [MCP server](MCP.md#codex) exposes the same local runtime over stdio.
MCP client compatibility fixtures live in `tests/fixtures/mcp_*.jsonl`.
`scripts/release_check.py` replays those JSON-RPC request streams against the
stdio server so tools, resources, prompts, validation errors, and read-only
state behavior stay compatible as the server evolves.
