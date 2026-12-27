# How it *works* {#architecture}

Two branches of Atlas run the same web app. Both URLs use port **7331**.
How does a request for `/` reach the right copy? One local HTTP proxy
listens on 7331 and uses the hostname to choose a server.

<figure class="routing" aria-label="Atlas HTTP routing example">
<figcaption>Atlas <em>routes</em> <span>HTTP simulation</span></figcaption>
<div class="route-request" hidden>
<div class="route-buttons" role="group" aria-label="Request a branch">
<button type="button" data-branch="login" aria-pressed="true">Login</button>
<button type="button" data-branch="search" aria-pressed="false">Search</button>
</div>
<samp>GET / HTTP/1.1<br>Host: <b></b>:7331</samp>
</div>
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
<div class="route-result" hidden>
<div role="status" aria-atomic="true"><strong></strong> <span></span></div>
<div class="route-buttons">
<button type="button" data-reverse>Reverse start order</button>
<button type="button" data-stop>Stop Login</button>
</div>
</div>
</figure>

In this example each server returns its branch label for `GET /`.
The first server gets **41000** and the second gets **41001**.
Reversing the start order swaps the ports, but each hostname still
returns the same page. The simulation runs entirely in this page.

To try it with real processes, follow [Quickstart](docs/quickstart.md#run-two-worktrees).
That demo uses separate files at `/login` and `/search` so you can also
tell the requests apart in the logs. Your ports may differ.

## Create a worktree {#cli}

A Git worktree is a directory with its own checked-out files and a shared
repository history. Two worktrees can hold different versions of the same
file. Both still use your computer’s network ports.

```sh
switchyard create feature/login --path ../login
switchyard create feature/search --path ../search
```

The CLI calls [`git worktree add`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/gittools.py).
It records the branch and directory, then links or copies the environment
files you configured. A linked file is shared, so editing it in one worktree
can change what the other reads.

## Describe the service {#project-config}

A registered worktree uses the parent project’s
[`switchyard.toml`](API.md#switchyardtoml). Here’s the web service from Atlas.

```toml
[services.web]
host = "127.0.0.1"
command = "python3 -m http.server {port} --bind {host} --directory public"
port = 41000
```

`41000` is a preference. The `{port}` placeholder is what lets the same
command use another port. Switchyard fills in the values, splits the
command into arguments and runs it without a shell. Put pipes, redirects
or `&&` in a script if your service needs them.

## Start two servers {#process-runner}

```sh
switchyard up feature/login web
switchyard up feature/search web
```

Switchyard uses Python’s standard library throughout. Both `switchyard` and
`sy` enter [`cli.py`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/cli.py),
where `argparse` sends `up` to `cmd_up`. Follow that function into
[`start_services`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/runtime.py).

1. **Start or reuse the proxy.** Projects that share a registry can use
   the same proxy. Its port is fixed. If another program owns 7331,
   choose a free proxy port in the config.
2. **Choose the app port.** [`find_free_port`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/utils.py)
   tries the preferred port, then scans the configured range (41000–49999
   by default). It skips reserved ports and tests whether a socket can bind.
   A lock keeps two Switchyard launches from claiming the same port.
3. **Launch the process.** Python’s `subprocess.Popen` runs the command in
   that worktree with `PORT`, `HOST` and branch information in the environment.
   Each start gets its own process session and a fresh log for stdout and stderr.

## Look up a running branch {#registry}

```sh
switchyard where web feature/login --json
```

Compare these fields from the [service record](API.md#where-json) when Login starts first.

```json
{
  "branch": "feature/login",
  "service": "web",
  "url": "http://web.feature-login.atlas.localhost:7331",
  "port": 41000
}
```

The browser uses `url`. The proxy connects to `port`. Look at
`service_hostname` in `runtime.py`. It turns `feature/login` into
`feature-login` and joins the service, branch, project and domain.
The backend port never enters the name, so changing it leaves the URL intact.

The [registry](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/registry.py)
stores the worktree, log path, process ID and process identity. It lives
in `~/.switchyard/state.json` or under `SWITCHYARD_HOME` if you set it.

Operating systems reuse process IDs. Switchyard checks the process group
and start time before trusting a record. That tells you whether the
recorded process is still running. [Status](API.md#status-json) flags stale
records. An HTTP request tells you whether the app is ready to serve traffic.

## Follow an HTTP request {#local-proxy}

With Login running on 41000, the browser sends this request to the proxy on 7331.

```http
GET / HTTP/1.1
Host: web.feature-login.atlas.localhost:7331
```

Open [`proxy.py`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/proxy.py)
and start at `SwitchyardProxyHandler._handle`. The key line is

```python
route = registry.find_route(host, self.server.server_port)
```

1. **Find the destination.** `Host` supplies the hostname. The receiving
   socket supplies the proxy port. [`find_route`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/registry.py)
   needs exactly one matching live record. If two running services share
   the same hostname and proxy port, the proxy returns **502**. Compare
   their `where` results and choose distinct project or branch names.
2. **Open a second connection.** `_Forwarder._forward` connects to
   `127.0.0.1:41000` and rechecks the recorded process before sending the
   request. It keeps the method and path, sets `Host` to the backend address
   and carries the original host in `X-Forwarded-Host`.
3. **Return the response.** The proxy reads the server’s status and headers,
   then streams the body back to the browser. The browser stays on the
   original URL.

When Login stops, the proxy still listens on 7331, but the Login
hostname has no route. The proxy returns **502** for Login
while Search continues to serve requests. In the real demo, [`down`](docs/quickstart.md#stop-the-demo)
removes any associated checkout and stops the managed process group.
If a stop fails, check the [outcome for each target](API.md#failed-stops).
Only the proxy’s owner should stop it once everyone is finished.

The built-in proxy supports HTTP without TLS or full WebSocket support.
Uploads with `Transfer-Encoding` receive **501**. For a known-size body,
send `Content-Length` instead.

## When a client needs a fixed port {#canonical-checkout}

Suppose Search is running on 41001, but a client always connects to
41000. Once Login has stopped and 41000 is free, an approved
`switchyard checkout feature/search web` can start a forwarder.

```txt
127.0.0.1:41000 → 127.0.0.1:41001
```

Look for `FixedTargetProxyHandler` in [`proxy.py`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/proxy.py).
It uses the destination chosen at checkout and shares the same HTTP
forwarding code. If the port is occupied, Switchyard skips the mapping.
Check the [`checkout` field](API.md#where-json) before using it.

Managed forwarders check the recorded process before and after connecting.
A failed check returns **502**. A live process can still release its socket
and another program can take that port. If that happens, stop using the
mapping and verify the listener before sending more traffic.

## How agents find a branch

An agent can [read a project brief](AGENT_INTERFACE.md#best-commands-for-agents)
and call `switchyard_where`. The [MCP server](MCP.md) receives
JSON-RPC messages over standard input and output. Compare `tool_where`
in [`mcp.py`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/mcp.py)
with `cmd_where` in [`cli.py`](https://github.com/hwennnn/switchyard/blob/main/src/switchyard/cli.py).
Both look up the same service and check the same process identity.

### MCP Compatibility

`scripts/release_check.py` replays the JSON-RPC streams in
`tests/fixtures/mcp_*.jsonl` against the stdio server to check tools,
resources, prompts and read-only behavior.

## Adapter Roadmap

These are proposed integrations. The built-in proxy handles HTTP today.

- Worktrunk adapter for worktree creation.
- Portless, Caddy, Traefik or Nginx adapter for production-grade local URL/TLS/WebSocket routing.
- Docker Compose adapter for container stacks.
- process-compose or Overmind adapter for advanced process supervision.
- `socat` adapter for raw TCP canonical port checkout.
