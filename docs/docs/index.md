---
search:
  exclude: true
---

# Switchyard *Docs*

<span id="why-it-helps">Two branches</span> can request the same port. Switchyard gives each worktree
its own local URL and records which process and log file belong to it.

<div class="doc-grid" markdown>
<section markdown>

## Get running

- [Quickstart](quickstart.md)

    Install Switchyard and preview a project.

- [Connect with MCP](../MCP.md)

    Let your agent read the project brief over stdio.

- [Inspect a branch](../AGENT_INTERFACE.md#best-commands-for-agents)

    Find a service, its URL and its logs.

</section>
<section markdown>

## Look it up

- [Commands and JSON](../API.md)

    Check CLI flags, response fields and MCP tools.

- [Configure services](../API.md#switchyardtoml)

    Set preferred ports, profiles and environment files.

- [How it works](../ARCHITECTURE.md)

    Swap the startup order and see how each URL finds the right branch.

</section>
</div>
