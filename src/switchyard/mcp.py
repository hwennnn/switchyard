from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .config import CONFIG_NAME, discover_config, load_config
from .envsync import env_source_warnings
from .gittools import create_project_worktree, resolve_branch_and_worktree, resolve_start_target, status_short
from .registry import Registry
from .runtime import (
    StopError,
    brief_for,
    hydrate_status,
    service_and_checkout_status,
    start_checkouts,
    start_services,
    stop_checkouts,
    stop_services,
)
from .utils import slugify, tail_lines


PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = {PROTOCOL_VERSION}
SERVER_ROOT: Path | None = None
SERVER_CWD: Path | None = None
INSTRUCTIONS = (
    "Switchyard exposes local runtime state for parallel agent worktrees. "
    "Prefer the switchyard://project/brief resource first when available; otherwise call switchyard_brief. "
    "Use configured_services and configured_profiles from the brief before choosing runtime shape, and check env_warnings before creating worktrees. "
    "Use switchyard_runtime_handoff for a read-only starter prompt. "
    "Then use switchyard_where or switchyard_logs for focused context. "
    "Use switchyard_create when a requested branch runtime does not exist yet. "
    "switchyard_create, switchyard_up, switchyard_checkout, switchyard_uncheckout, and switchyard_down "
    "change local state and should be treated as user-visible actions."
)
AGENT_RESOURCE_GUIDE = """# Switchyard Agent Guide

Use Switchyard as the local runtime source of truth before guessing ports,
processes, or log paths.

Recommended flow:

1. Read `switchyard://project/brief` or call `switchyard_brief`.
2. Use `configured_services` and `configured_profiles` to choose a runtime shape before starting or querying runtime state.
3. Check `env_warnings`; call `switchyard_doctor` only when setup details need deeper inspection.
4. Call `switchyard_where` for one service when you need a URL, port, PID, or log path.
5. Call `switchyard_logs` only for focused debugging.
6. Call `switchyard_create` only when the user wants a missing branch runtime.
7. Call `switchyard_up`, `switchyard_checkout`, `switchyard_uncheckout`, or `switchyard_down` only for requested local runtime changes.

Mutation tools create git worktrees, start project commands, start local port
forwarders, or stop Switchyard-managed local state. Keep client approval enabled
for those tools.
"""
RESOURCES: list[dict[str, str]] = [
    {
        "uri": "switchyard://project/brief",
        "name": "project-brief",
        "title": "Switchyard Project Brief",
        "description": "Read-only configured services, compact runtime state, env warnings, and recent errors for the current Switchyard project.",
        "mimeType": "application/json",
    },
    {
        "uri": "switchyard://project/doctor",
        "name": "project-doctor",
        "title": "Switchyard Project Doctor",
        "description": "Read-only project setup, proxy, services, and env source warnings.",
        "mimeType": "application/json",
    },
    {
        "uri": "switchyard://agent/guide",
        "name": "agent-guide",
        "title": "Switchyard Agent Guide",
        "description": "Read-only guide for agent-safe Switchyard tool usage.",
        "mimeType": "text/markdown",
    },
]
PROMPTS: list[dict[str, Any]] = [
    {
        "name": "switchyard_runtime_handoff",
        "title": "Switchyard Runtime Handoff",
        "description": "Start an agent session by reading Switchyard runtime state before shell exploration.",
    },
    {
        "name": "switchyard_branch_runtime",
        "title": "Switchyard Branch Runtime",
        "description": "Guide an agent through creating or starting a branch runtime with user-visible actions.",
        "arguments": [
            {
                "name": "branch",
                "title": "Branch",
                "description": "Branch name for the worktree/runtime.",
                "required": True,
            },
            {
                "name": "services",
                "title": "Services",
                "description": "Optional space-separated service names. Leave empty for all configured services.",
                "required": False,
            },
        ],
    },
]


class McpError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def object_schema(
    properties: dict[str, Any],
    required: list[str] | None = None,
    additional_properties: bool = False,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": additional_properties,
    }
    if required:
        schema["required"] = required
    return schema


def array_schema(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


def string_array_schema() -> dict[str, Any]:
    return array_schema({"type": "string"})


COMMON_CWD = {
    "cwd": {
        "type": "string",
        "description": (
            "Optional path under the MCP server project root, or a registered worktree path. "
            "Defaults to the server launch cwd; when launched from a registered worktree, "
            f"this is that worktree, otherwise it is the detected project root containing {CONFIG_NAME}."
        ),
    }
}

READ_ONLY_TOOL = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
SERVICE_START_TOOL = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": True,
    "openWorldHint": True,
}
LOCAL_FORWARDER_TOOL = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
DESTRUCTIVE_LOCAL_TOOL = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

NULLABLE_STRING = {"type": ["string", "null"]}
NULLABLE_INTEGER = {"type": ["integer", "null"]}
STRING_ARRAY = string_array_schema()
BRANCH_FILTER_DESCRIPTION = (
    "Optional exact branch name. Defaults to the registered worktree branch when cwd is inside one; "
    "from the project root, omit to include all branches."
)
STOP_BRANCH_DESCRIPTION = (
    "Optional branch name. Defaults to the registered worktree branch when cwd is inside one; "
    "from the project root, omit to stop all matching Switchyard-managed state."
)

PROXY_OUTPUT_SCHEMA = object_schema(
    {
        "host": {"type": "string"},
        "port": {"type": "integer"},
        "tld": {"type": "string"},
    },
    ["host", "port", "tld"],
)
WORKTREE_RECORD_SCHEMA = object_schema(
    {
        "branch": {"type": "string"},
        "slug": {"type": "string"},
        "path": {"type": "string"},
        "updated_at": {"type": "string"},
    },
    additional_properties=True,
)
SERVICE_RECORD_SCHEMA = object_schema(
    {
        "service": {"type": "string"},
        "branch": {"type": "string"},
        "status": {"type": "string"},
        "url": {"type": "string"},
        "port": NULLABLE_INTEGER,
        "pid": {"type": "integer"},
        "log_file": {"type": "string"},
        "recent_errors": STRING_ARRAY,
    },
    additional_properties=True,
)
CHECKOUT_RECORD_SCHEMA = object_schema(
    {
        "service": {"type": "string"},
        "branch": {"type": "string"},
        "status": {"type": "string"},
        "listen_host": {"type": "string"},
        "listen_port": NULLABLE_INTEGER,
        "target_host": {"type": "string"},
        "target_port": NULLABLE_INTEGER,
        "log_file": {"type": "string"},
    },
    additional_properties=True,
)
RECENT_ERROR_SCHEMA = object_schema(
    {
        "service": NULLABLE_STRING,
        "line": {"type": "string"},
    },
    ["service", "line"],
)
LOG_ENTRY_SCHEMA = object_schema(
    {
        "service": {"type": "string"},
        "branch": {"type": "string"},
        "log_file": {"type": "string"},
        "lines": STRING_ARRAY,
    },
    ["service", "branch", "log_file", "lines"],
)
DOCTOR_OUTPUT_SCHEMA = object_schema(
    {
        "switchyard": {"type": "string"},
        "home": {"type": "string"},
        "project": {"type": "string"},
        "project_root": {"type": "string"},
        "config": {"type": "string"},
        "proxy": PROXY_OUTPUT_SCHEMA,
        "services": STRING_ARRAY,
        "profiles": STRING_ARRAY,
        "env_warnings": STRING_ARRAY,
    },
    ["switchyard", "home", "project", "project_root", "config", "proxy", "services", "profiles", "env_warnings"],
)
CREATE_OUTPUT_SCHEMA = object_schema(
    {
        "created": {"type": "boolean"},
        "branch": {"type": "string"},
        "worktree": {"type": "string"},
        "env": STRING_ARRAY,
        "message": {"type": "string"},
    },
    ["created", "branch", "worktree", "env"],
)
LIST_OUTPUT_SCHEMA = object_schema({"worktrees": array_schema(WORKTREE_RECORD_SCHEMA)}, ["worktrees"])
STATUS_OUTPUT_SCHEMA = object_schema({"services": array_schema(SERVICE_RECORD_SCHEMA)}, ["services"])
BRIEF_OUTPUT_SCHEMA = object_schema(
    {
        "project": {"type": "string"},
        "project_root": {"type": "string"},
        "branch": NULLABLE_STRING,
        "configured_services": STRING_ARRAY,
        "configured_profiles": STRING_ARRAY,
        "services": array_schema(SERVICE_RECORD_SCHEMA),
        "checkouts": array_schema(CHECKOUT_RECORD_SCHEMA),
        "changed_files": STRING_ARRAY,
        "env_warnings": STRING_ARRAY,
        "recent_errors": array_schema(RECENT_ERROR_SCHEMA),
    },
    [
        "project",
        "project_root",
        "branch",
        "configured_services",
        "configured_profiles",
        "services",
        "checkouts",
        "changed_files",
        "env_warnings",
        "recent_errors",
    ],
)
LOGS_OUTPUT_SCHEMA = object_schema({"logs": array_schema(LOG_ENTRY_SCHEMA)}, ["logs"])
RUNTIME_ACTION_OUTPUT_SCHEMA = object_schema(
    {
        "branch": NULLABLE_STRING,
        "worktree": {"type": "string"},
        "profile": NULLABLE_STRING,
        "services": {"type": ["array", "null"], "items": {"type": "string"}},
        "messages": STRING_ARRAY,
    },
    ["messages"],
)
WHERE_OUTPUT_SCHEMA = SERVICE_RECORD_SCHEMA


TOOLS: dict[str, dict[str, Any]] = {
    "switchyard_doctor": {
        "title": "Inspect Switchyard project configuration",
        "description": "Return Switchyard version, project root, config path, proxy, and configured services.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(COMMON_CWD),
        "outputSchema": DOCTOR_OUTPUT_SCHEMA,
    },
    "switchyard_status": {
        "title": "List Switchyard services",
        "description": "Return registered services with running/stale status, URLs, ports, logs, and recent errors.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": BRANCH_FILTER_DESCRIPTION},
            }
        ),
        "outputSchema": STATUS_OUTPUT_SCHEMA,
    },
    "switchyard_create": {
        "title": "Create a worktree runtime",
        "description": "Create a managed git worktree for a branch and sync configured env files.",
        "annotations": DESTRUCTIVE_LOCAL_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": "Branch name for the new worktree."},
                "base": {"type": "string", "description": "Optional git base revision when creating a new branch."},
                "force_env": {
                    "type": "boolean",
                    "description": "Replace existing env targets when syncing configured env files. Defaults to false.",
                },
            },
            ["branch"],
        ),
        "outputSchema": CREATE_OUTPUT_SCHEMA,
    },
    "switchyard_list": {
        "title": "List Switchyard worktrees",
        "description": "Return Switchyard-registered worktrees for this project.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(COMMON_CWD),
        "outputSchema": LIST_OUTPUT_SCHEMA,
    },
    "switchyard_brief": {
        "title": "Get compact agent runtime brief",
        "description": "Return a bounded project summary with services, changed files, and recent error lines.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": "Optional branch name. Defaults to the current worktree."},
            }
        ),
        "outputSchema": BRIEF_OUTPUT_SCHEMA,
    },
    "switchyard_where": {
        "title": "Find one service",
        "description": "Return the URL, port, PID, worktree, and log path for one running service.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "service": {"type": "string", "description": "Service name from switchyard.toml."},
                "branch": {"type": "string", "description": "Optional branch name. Defaults to the current worktree."},
            },
            ["service"],
        ),
        "outputSchema": WHERE_OUTPUT_SCHEMA,
    },
    "switchyard_logs": {
        "title": "Read service logs",
        "description": "Return the recent tail of one service log, or all logs for the selected branch.",
        "annotations": READ_ONLY_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "service": {"type": "string", "description": "Optional service name."},
                "branch": {"type": "string", "description": "Optional branch name. Defaults to the current worktree."},
                "lines": {
                    "type": "integer",
                    "description": "Number of log lines to return. Defaults to 80, maximum 300.",
                    "minimum": 1,
                    "maximum": 300,
                },
            }
        ),
        "outputSchema": LOGS_OUTPUT_SCHEMA,
    },
    "switchyard_up": {
        "title": "Start services",
        "description": "Start configured local services for a branch or the current worktree.",
        "annotations": SERVICE_START_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": "Optional branch name. Defaults to the current worktree."},
                "services": {
                    "type": "array",
                    "description": "Optional service names. Empty starts every configured service.",
                    "items": {"type": "string"},
                },
                "profile": {"type": "string", "description": "Optional configured profile name for service/env selection."},
            }
        ),
        "outputSchema": RUNTIME_ACTION_OUTPUT_SCHEMA,
    },
    "switchyard_checkout": {
        "title": "Map services to canonical ports",
        "description": "Forward a running branch runtime back to configured canonical service ports.",
        "annotations": LOCAL_FORWARDER_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": "Branch name for the running service runtime."},
                "services": {
                    "type": "array",
                    "description": "Optional service names. Empty checks out every running service for the branch.",
                    "items": {"type": "string"},
                },
            },
            ["branch"],
        ),
        "outputSchema": RUNTIME_ACTION_OUTPUT_SCHEMA,
    },
    "switchyard_uncheckout": {
        "title": "Stop canonical port mappings",
        "description": "Stop Switchyard-managed canonical port forwarders.",
        "annotations": DESTRUCTIVE_LOCAL_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": STOP_BRANCH_DESCRIPTION},
                "services": {
                    "type": "array",
                    "description": "Optional service names. Empty stops every matching checkout.",
                    "items": {"type": "string"},
                },
            }
        ),
        "outputSchema": RUNTIME_ACTION_OUTPUT_SCHEMA,
    },
    "switchyard_down": {
        "title": "Stop services",
        "description": "Stop Switchyard-managed services for a branch or selected service names.",
        "annotations": DESTRUCTIVE_LOCAL_TOOL,
        "inputSchema": object_schema(
            {
                **COMMON_CWD,
                "branch": {"type": "string", "description": STOP_BRANCH_DESCRIPTION},
                "services": {
                    "type": "array",
                    "description": "Optional service names. Empty stops every matching service.",
                    "items": {"type": "string"},
                },
            }
        ),
        "outputSchema": RUNTIME_ACTION_OUTPUT_SCHEMA,
    },
}


def cwd_from(arguments: dict[str, Any]) -> Path:
    root = SERVER_ROOT or Path.cwd().resolve()
    cwd = string_argument(arguments, "cwd")
    resolved = Path(cwd).expanduser().resolve() if cwd else (SERVER_CWD or root)
    if resolved != root and not resolved.is_relative_to(root) and not registered_worktree_cwd(root, resolved):
        raise McpError(-32602, f"cwd must stay under MCP server root or a registered worktree: {root}")
    return resolved


def set_server_root(root: Path | None) -> None:
    global SERVER_ROOT, SERVER_CWD
    if not root:
        SERVER_ROOT = None
        SERVER_CWD = None
        return
    resolved = root.resolve()
    SERVER_ROOT = resolved
    SERVER_CWD = resolved
    registered = Registry(create=False).find_worktree_containing(resolved)
    if registered:
        project, _ = registered
        parent_root = project.get("root")
        if parent_root:
            SERVER_ROOT = Path(str(parent_root)).expanduser().resolve()


def registered_worktree_cwd(root: Path, cwd: Path) -> bool:
    config_path = root / CONFIG_NAME
    if not config_path.exists():
        return False
    config = load_config(config_path)
    registry = Registry(create=False)
    registered = registry.find_worktree_containing(cwd)
    if not registered:
        return False
    project, _ = registered
    return Path(str(project.get("root", ""))).resolve() == config.root.resolve()


def load_project(cwd: Path):
    config_path = SERVER_ROOT / CONFIG_NAME if SERVER_ROOT else discover_config(cwd)
    if not config_path or not config_path.exists():
        raise McpError(-32004, f"could not find {CONFIG_NAME} from {SERVER_ROOT or cwd}")
    return load_config(config_path), Registry(create=False)


def action_registry(config, registry: Registry) -> Registry:
    # Only initialize mutable state after resolving the exact branch.
    writable = Registry(registry.home)
    writable.ensure_project(config)
    return writable


def action_scope(config, registry: Registry, requested: str | None, cwd: Path) -> tuple[str | None, Path]:
    if requested is None and cwd.resolve() == config.root.resolve():
        return None, config.root
    return resolve_branch_and_worktree(config, registry, requested, cwd)


def json_text(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True)


def tool_result(data: Any, text: str | None = None, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text if text is not None else json_text(data)}],
        "structuredContent": data,
        "isError": is_error,
    }


def resource_result(uri: str, mime_type: str, text: str) -> dict[str, Any]:
    return {"contents": [{"uri": uri, "mimeType": mime_type, "text": text}]}


def list_resources() -> list[dict[str, str]]:
    return [dict(resource) for resource in RESOURCES]


def read_resource(uri: str) -> dict[str, Any]:
    if uri == "switchyard://agent/guide":
        return resource_result(uri, "text/markdown", AGENT_RESOURCE_GUIDE)
    if uri == "switchyard://project/doctor":
        data = tool_doctor({})["structuredContent"]
        return resource_result(uri, "application/json", json_text(data))
    if uri == "switchyard://project/brief":
        data = tool_brief({})["structuredContent"]
        return resource_result(uri, "application/json", json_text(data))
    raise McpError(-32004, f"unknown resource: {uri}")


def list_prompts() -> list[dict[str, Any]]:
    return [dict(prompt) for prompt in PROMPTS]


def prompt_text(name: str, arguments: dict[str, str]) -> str:
    if name == "switchyard_runtime_handoff":
        return (
            "Use Switchyard as the local runtime source of truth for this project.\n\n"
            "1. Read `switchyard://project/brief` if MCP resources are available; otherwise call `switchyard_brief`.\n"
            "2. Use `configured_services` and `configured_profiles` to pick a valid service/profile before starting runtime state.\n"
            "3. Check `env_warnings`; read `switchyard://project/doctor` or call `switchyard_doctor` only when setup details need deeper inspection.\n"
            "4. Use `switchyard_where` for a specific service URL/port/log path.\n"
            "5. Use `switchyard_logs` only for focused debugging.\n"
            "6. Ask for approval before `switchyard_create`, `switchyard_up`, `switchyard_checkout`, `switchyard_uncheckout`, or `switchyard_down`."
        )
    if name == "switchyard_branch_runtime":
        branch = arguments.get("branch", "").strip()
        if not branch:
            raise McpError(-32602, "branch is required")
        services = arguments.get("services", "").strip()
        service_text = services or "all configured services"
        return (
            f"Prepare the Switchyard runtime for branch `{branch}` and services: {service_text}.\n\n"
            "1. Read `switchyard://project/brief` or call `switchyard_brief` to see current runtime state.\n"
            "2. If the branch worktree is missing and the user wants it, call `switchyard_create` with that branch.\n"
            "3. Before starting services, check `configured_services`, `configured_profiles`, and `env_warnings`; use `switchyard_doctor` only when setup details need deeper inspection.\n"
            "4. If the user approved runtime changes, call `switchyard_up` with the branch and selected services.\n"
            "5. Report URLs from `switchyard_where` or the resulting brief, and read logs only for services that need debugging."
        )
    raise McpError(-32602, f"unknown prompt: {name}")


def get_prompt(name: str, arguments: dict[str, str]) -> dict[str, Any]:
    prompt = next((item for item in PROMPTS if item["name"] == name), None)
    if not prompt:
        raise McpError(-32602, f"unknown prompt: {name}")
    text = prompt_text(name, arguments)
    return {
        "description": prompt.get("description"),
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def normalize_services(value: Any) -> list[str] | None:
    if value in (None, []):
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise McpError(-32602, "services must be an array of strings")
    return value


def string_argument(arguments: dict[str, Any], key: str, required: bool = False) -> str | None:
    value = arguments.get(key)
    if value in (None, ""):
        if required:
            raise McpError(-32602, f"{key} is required")
        return None
    if not isinstance(value, str):
        raise McpError(-32602, f"{key} must be a string")
    return value


def bool_argument(arguments: dict[str, Any], key: str, default: bool = False) -> bool:
    value = arguments.get(key, default)
    if not isinstance(value, bool):
        raise McpError(-32602, f"{key} must be a boolean")
    return value


def validate_tool_arguments(tool_name: str, arguments: dict[str, Any]) -> None:
    schema = TOOLS[tool_name]["inputSchema"]
    if schema.get("additionalProperties", True):
        return
    allowed = set(schema.get("properties", {}))
    unexpected = sorted(set(arguments) - allowed)
    if unexpected:
        names = ", ".join(unexpected)
        raise McpError(-32602, f"unexpected argument(s): {names}")
    if TOOLS[tool_name]["annotations"]["readOnlyHint"]:
        return
    # Validate before load_project creates registry state. An explicitly
    # invalid selector must never turn into an omitted (all) selector.
    for key, field in schema["properties"].items():
        if key not in arguments and key not in schema.get("required", []):
            continue
        if field["type"] == "string":
            value = string_argument(arguments, key, required=True)
            if not value or not value.strip():
                raise McpError(-32602, f"{key} must not be blank")
        elif key == "services":
            services = normalize_services(arguments[key])
            if arguments[key] is None or any(not item.strip() for item in services or []):
                raise McpError(-32602, "services must be an array of non-empty strings")
        elif field["type"] == "boolean":
            bool_argument(arguments, key)


def tool_doctor(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    data = {
        "switchyard": __version__,
        "home": str(registry.home),
        "project": config.name,
        "project_root": str(config.root),
        "config": str(config.path),
        "proxy": {"host": config.proxy.host, "port": config.proxy.port, "tld": config.proxy.tld},
        "services": sorted(config.services),
        "profiles": sorted(config.profiles),
        "env_warnings": env_source_warnings(config.root, config.env),
    }
    return tool_result(data)


def tool_create(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch = string_argument(arguments, "branch", required=True)
    base = string_argument(arguments, "base")
    force_env = bool_argument(arguments, "force_env")
    assert branch is not None
    existing = registry.get_worktree(config.root, branch)
    if existing and existing.get("branch") != branch:
        raise McpError(-32602, f"branch names collide after slugging: {existing.get('branch')} and {branch}")
    if existing and Path(str(existing["path"])).exists():
        resolve_start_target(config, registry, branch, cwd)
        data = {
            "created": False,
            "branch": existing["branch"],
            "worktree": existing["path"],
            "env": [],
            "message": "worktree already registered",
        }
        return tool_result(data)
    path = registry.default_worktree_path(config, branch)
    actions = create_project_worktree(config, action_registry(config, registry), branch, path, base, force_env)
    data = {"created": True, "branch": branch, "worktree": str(path), "env": actions}
    return tool_result(data)


def tool_list(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    return tool_result({"worktrees": registry.list_worktrees(config.root)})


def tool_status(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch_arg = string_argument(arguments, "branch")
    branch_filter, _ = action_scope(config, registry, branch_arg, cwd)
    data = hydrate_status(registry.services(config.root, branch_filter), registry)
    return tool_result({"services": data})


def tool_brief(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch_arg = string_argument(arguments, "branch")
    branch_filter, worktree = action_scope(config, registry, branch_arg, cwd)
    changed = status_short(worktree) if worktree.exists() else []
    data = brief_for(config, registry, branch_filter, changed)
    return tool_result(data)


def tool_where(arguments: dict[str, Any]) -> dict[str, Any]:
    service = string_argument(arguments, "service", required=True)
    assert service is not None
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch_arg = string_argument(arguments, "branch")
    branch, _ = resolve_branch_and_worktree(config, registry, branch_arg, cwd)
    record = registry.find_service(config.root, slugify(service), branch)
    if not record:
        raise McpError(-32004, f"{service} is not running for {branch}")
    # A checkout is derived from current process identities and destinations,
    # never from cached service metadata or an HTTP readiness assumption.
    data = dict(record)
    data.pop("checkout", None)
    checkout = registry.find_checkout(config.root, slugify(service), branch)
    service_verified, checkout_verified = service_and_checkout_status(record, checkout)
    if not service_verified:
        raise McpError(-32004, f"{service} is not verified as running for {branch}")
    if checkout and checkout_verified:
        data["checkout"] = {
            key: checkout[key] for key in ("listen_host", "listen_port", "target_host", "target_port")
        }
    return tool_result(data)


def tool_logs(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch_arg = string_argument(arguments, "branch")
    branch, _ = resolve_branch_and_worktree(config, registry, branch_arg, cwd)
    lines_value = arguments.get("lines", 80)
    if type(lines_value) is not int:
        raise McpError(-32602, "lines must be an integer")
    lines = lines_value
    if lines < 1 or lines > 300:
        raise McpError(-32602, "lines must be between 1 and 300")
    service = string_argument(arguments, "service")
    if service:
        record = registry.find_service(config.root, slugify(service), branch)
        records = [record] if record else []
    else:
        records = registry.services(config.root, branch)
    if not records:
        raise McpError(-32004, "no matching logs")
    logs = []
    text_blocks = []
    for record in records:
        path = Path(str(record["log_file"]))
        if not registry.is_log_path(path):
            raise McpError(-32004, f"refusing to read log outside Switchyard log directory: {path}")
        tail = tail_lines(path, lines)
        item = {"service": record["service"], "branch": record["branch"], "log_file": str(path), "lines": tail}
        logs.append(item)
        text_blocks.append(f"==> {record['service']} ({record['branch']}) <==\n" + "\n".join(tail))
    return tool_result({"logs": logs}, "\n\n".join(text_blocks))


def tool_up(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch_arg = string_argument(arguments, "branch")
    branch, worktree, implicit = resolve_start_target(config, registry, branch_arg, cwd)
    services = normalize_services(arguments.get("services"))
    profile_name = string_argument(arguments, "profile")
    extra_env: dict[str, str] = {}
    if profile_name:
        profile = config.profiles.get(slugify(profile_name))
        if not profile:
            raise McpError(-32602, f"unknown profile: {profile_name}")
        services = services or list(profile.services)
        extra_env = dict(profile.env)
    messages = start_services(config, action_registry(config, registry), branch, worktree, services, extra_env, implicit=implicit)
    return tool_result({"branch": branch, "worktree": str(worktree), "profile": profile_name, "services": services, "messages": messages})


def tool_checkout(arguments: dict[str, Any]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch = string_argument(arguments, "branch", required=True)
    services = normalize_services(arguments.get("services"))
    assert branch is not None
    resolve_branch_and_worktree(config, registry, branch, cwd)
    messages = start_checkouts(config, action_registry(config, registry), branch, services)
    return tool_result({"branch": branch, "messages": messages})


def _stop_action(arguments: dict[str, Any], stop: Callable[..., list[str]]) -> dict[str, Any]:
    cwd = cwd_from(arguments)
    config, registry = load_project(cwd)
    branch, _ = action_scope(config, registry, string_argument(arguments, "branch"), cwd)
    services = normalize_services(arguments.get("services"))
    try:
        messages = stop(config, action_registry(config, registry), branch, services)
    except StopError as exc:
        return tool_result({"branch": branch, "messages": exc.messages}, str(exc), is_error=True)
    return tool_result({"branch": branch, "messages": messages})


def tool_uncheckout(arguments: dict[str, Any]) -> dict[str, Any]:
    return _stop_action(arguments, stop_checkouts)


def tool_down(arguments: dict[str, Any]) -> dict[str, Any]:
    return _stop_action(arguments, stop_services)


TOOL_HANDLERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "switchyard_doctor": tool_doctor,
    "switchyard_create": tool_create,
    "switchyard_list": tool_list,
    "switchyard_status": tool_status,
    "switchyard_brief": tool_brief,
    "switchyard_where": tool_where,
    "switchyard_logs": tool_logs,
    "switchyard_up": tool_up,
    "switchyard_checkout": tool_checkout,
    "switchyard_uncheckout": tool_uncheckout,
    "switchyard_down": tool_down,
}


def response(message_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def error_response(message_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def optional_object(value: Any, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise McpError(-32602, f"{label} must be an object")
    return value


def optional_string(value: Any, label: str, default: str) -> str:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        raise McpError(-32602, f"{label} must be a string")
    return value


def optional_string_map(value: Any, label: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise McpError(-32602, f"{label} must be an object")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise McpError(-32602, f"{label} must be an object of strings")
        result[key] = item
    return result


def handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    message_id = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method:
        return error_response(None, -32600, "invalid request")
    # Stdio dispatch is serial. A cancellation can only arrive here after
    # its request completed. Never dispatch request methods without an ID.
    if "id" not in message:
        return None
    if type(message_id) not in (str, int):
        return error_response(None, -32600, "invalid request id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        try:
            params = optional_object(message.get("params"), "params")
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        try:
            requested = optional_string(params.get("protocolVersion"), "protocolVersion", PROTOCOL_VERSION)
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return response(
            message_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "switchyard", "title": "Switchyard", "version": __version__},
                "instructions": INSTRUCTIONS,
            },
        )
    if method == "ping":
        return response(message_id, {})
    if method == "resources/list":
        return response(message_id, {"resources": list_resources()})
    if method == "resources/read":
        try:
            params = optional_object(message.get("params"), "params")
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                raise McpError(-32602, "uri must be a string")
            return response(message_id, read_resource(uri))
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        except Exception as exc:
            return error_response(message_id, -32000, str(exc))
    if method == "prompts/list":
        return response(message_id, {"prompts": list_prompts()})
    if method == "prompts/get":
        try:
            params = optional_object(message.get("params"), "params")
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise McpError(-32602, "name must be a string")
            arguments = optional_string_map(params.get("arguments"), "arguments")
            return response(message_id, get_prompt(name, arguments))
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        except Exception as exc:
            return error_response(message_id, -32603, str(exc))
    if method == "tools/list":
        return response(message_id, {"tools": [{"name": name, **definition} for name, definition in TOOLS.items()]})
    if method == "tools/call":
        try:
            params = optional_object(message.get("params"), "params")
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return error_response(message_id, -32602, "name must be a string")
        try:
            if "arguments" in params and params["arguments"] is None:
                raise McpError(-32602, "arguments must be an object")
            arguments = optional_object(params.get("arguments"), "arguments")
        except McpError as exc:
            return error_response(message_id, exc.code, exc.message)
        handler = TOOL_HANDLERS.get(name)
        if not handler:
            return error_response(message_id, -32602, f"unknown tool: {name}")
        try:
            validate_tool_arguments(name, arguments)
            return response(message_id, handler(arguments))
        except Exception as exc:
            return response(message_id, tool_result({"error": str(exc)}, str(exc), is_error=True))
    return error_response(message_id, -32601, f"method not found: {method}")


def serve_mcp(root: Path | None = None) -> int:
    set_server_root(root or Path.cwd())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                result = error_response(None, -32600, "message must be an object")
            else:
                result = handle_request(message)
        except json.JSONDecodeError as exc:
            result = error_response(None, -32700, f"parse error: {exc}")
        except Exception as exc:
            result = error_response(None, -32603, str(exc))
        if result is not None:
            print(json.dumps(result, separators=(",", ":")), flush=True)
    return 0
