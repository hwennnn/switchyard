from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from switchyard.config import load_config
from switchyard.mcp import handle_request, set_server_root
from switchyard.registry import Registry


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class McpTests(unittest.TestCase):
    def test_stdio_recovers_and_only_replies_to_requests(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text('[services.web]\ncommand="dev"\n')
            home = root / "state"
            env = dict(os.environ, HOME=temp, SWITCHYARD_HOME=str(home),
                       PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}},
                {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "switchyard_list"}},
                [],
                {"jsonrpc": "2.0", "id": "ok", "method": "ping"},
            ]
            process = subprocess.run(
                [sys.executable, "-m", "switchyard", "mcp"], cwd=root, env=env,
                input="{\n" + "".join(json.dumps(item) + "\n" for item in messages),
                capture_output=True, text=True, check=True, timeout=10,
            )
            replies = [json.loads(line) for line in process.stdout.splitlines()]
            self.assertEqual([reply["id"] for reply in replies], [None, 1, None, "ok"])
            self.assertEqual(replies[0]["error"]["code"], -32700)
            self.assertEqual(replies[1]["result"]["protocolVersion"], "2025-06-18")
            self.assertEqual(replies[2]["error"]["code"], -32600)
            self.assertEqual(replies[3]["result"], {})
            self.assertFalse(home.exists())

    def test_invalid_requests_and_notifications_never_dispatch_actions(self) -> None:
        params = {"name": "switchyard_down"}
        with patch("switchyard.mcp.load_project") as load:
            message = {"jsonrpc": "2.0", "method": "tools/call", "params": params}
            self.assertIsNone(handle_request(message))
            for invalid in ({"id": None}, {"id": True}, {"id": []}, {"id": 1, "jsonrpc": "1.0"}):
                self.assertEqual(handle_request({**message, **invalid})["error"]["code"], -32600)
            params["arguments"] = None
            self.assertEqual(handle_request({**message, "id": 2})["error"]["code"], -32602)
            load.assert_not_called()

    def test_invalid_action_selectors_do_not_expand_scope_or_write_state(self) -> None:
        with patch("switchyard.mcp.load_project") as load:
            for name in ("switchyard_down", "switchyard_uncheckout", "switchyard_up"):
                for args in ({"branch": ""}, {"branch": None}, {"services": None},
                             {"services": [" "]}, {"cwd": None}, {"branch": 3}):
                    with self.subTest(name=name, args=args):
                        reply = handle_request({
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": name, "arguments": args},
                        })
                        self.assertTrue(reply["result"]["isError"])
            load.assert_not_called()

    def test_missing_branch_never_borrows_another_registered_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            alpha = root / "alpha"
            alpha.mkdir()
            path = root / "switchyard.toml"
            path.write_text('[services.web]\ncommand="dev"\n')
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}):
                Registry().upsert_worktree(load_config(path), "alpha", alpha)
                set_server_root(root)
                try:
                    with patch("switchyard.mcp.start_services", return_value=[]) as start:
                        reply = handle_request({
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "switchyard_up", "arguments": {
                                "cwd": str(alpha), "branch": "beta",
                            }},
                        })
                        self.assertTrue(reply["result"]["isError"])
                        start.assert_not_called()
                finally:
                    set_server_root(None)

    def test_actions_reject_missing_switched_and_colliding_branches(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            git(root, "init", "-b", "main")
            nested = root / "nested"
            nested.mkdir()
            path = root / "switchyard.toml"
            path.write_text('[services.web]\ncommand="dev"\n')
            self.enterContext(patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}))
            set_server_root(root)
            self.addCleanup(set_server_root, None)
            config = load_config(path)
            registry = Registry()
            tree = registry.default_worktree_path(config, "feature/a")
            git(root, "worktree", "add", "-b", "feature/a", str(tree))
            registry.upsert_worktree(config, "feature/a", tree)
            start = self.enterContext(patch("switchyard.mcp.start_services", return_value=[]))
            stop = self.enterContext(patch("switchyard.mcp.stop_services", return_value=[]))

            def action(name, branch):
                return handle_request({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "switchyard_" + name, "arguments": {
                        "cwd": str(nested), "branch": branch, **({"service": "web"} if name == "where" else {}),
                    }},
                })["result"]

            self.assertFalse(action("up", "feature/a")["isError"])
            self.assertEqual(start.call_args.args[3], tree)
            start.reset_mock()
            self.assertTrue(action("up", "missing")["isError"])
            unrelated = registry.default_worktree_path(config, "unrelated")
            unrelated.mkdir()
            git(unrelated, "init", "-b", "unrelated")
            self.assertTrue(action("up", "unrelated")["isError"])
            before = registry.path.read_bytes()
            for branch in ("feature_a", "feature-a"):
                for name in ("create", "up", "down", "checkout", "uncheckout", "status", "brief", "logs", "where"):
                    with self.subTest(name=name, branch=branch):
                        failure = action(name, branch)
                        self.assertTrue(failure["isError"])
                        self.assertIn("collide", failure["content"][0]["text"])
                        self.assertEqual(registry.path.read_bytes(), before)
            git(tree, "symbolic-ref", "HEAD", "refs/heads/other")
            for name in ("create", "up"):
                self.assertTrue(action(name, "feature/a")["isError"])
            start.assert_not_called()
            stop.assert_not_called()

    def test_create_preflight_allows_retry_after_source_is_corrected(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "project"
            root.mkdir()
            git(root, "init", "-b", "main")
            path = root / "switchyard.toml"
            path.write_text('[env]\ncopy=["settings"]\n[services.web]\ncommand="dev"\n')
            source = root / "settings"
            source.symlink_to(workspace / "outside")
            self.enterContext(patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}))
            set_server_root(root)
            self.addCleanup(set_server_root, None)
            request = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "switchyard_create", "arguments": {"branch": "retry"}},
            }
            target = Registry().default_worktree_path(load_config(path), "retry")
            failure = handle_request(request)["result"]
            self.assertTrue(failure["isError"])
            self.assertIn("env source escapes", failure["content"][0]["text"])
            self.assertFalse(target.exists())
            source.unlink()
            source.write_text("fixture")
            result = handle_request(request)["result"]
            self.assertFalse(result["isError"], result)
            self.assertTrue(result["structuredContent"]["created"])
            self.assertEqual((target / "settings").read_text(), "fixture")
            self.assertFalse(handle_request(request)["result"]["structuredContent"]["created"])

    def test_initialize_returns_tools_capability(self) -> None:
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )

        self.assertEqual(response["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", response["result"]["capabilities"])
        self.assertIn("resources", response["result"]["capabilities"])
        self.assertIn("prompts", response["result"]["capabilities"])
        self.assertIn("instructions", response["result"])
        self.assertIn("switchyard_checkout", response["result"]["instructions"])
        self.assertIn("switchyard_uncheckout", response["result"]["instructions"])
        self.assertIn("switchyard://project/brief", response["result"]["instructions"])
        self.assertIn("configured_services", response["result"]["instructions"])
        self.assertIn("env_warnings", response["result"]["instructions"])
        self.assertIn("switchyard_runtime_handoff", response["result"]["instructions"])
        self.assertNotIn("Prefer switchyard_brief first", response["result"]["instructions"])

    def test_initialize_falls_back_to_supported_protocol(self) -> None:
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2099-01-01"},
            }
        )

        self.assertEqual(response["result"]["protocolVersion"], "2025-06-18")

    def test_initialize_rejects_non_string_protocol_version(self) -> None:
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": 20250618},
            }
        )

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("protocolVersion must be a string", response["error"]["message"])

    def test_initialize_rejects_non_object_params(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": []})

        self.assertEqual(response["error"]["code"], -32602)
        self.assertIn("params must be an object", response["error"]["message"])

    def test_tools_call_rejects_malformed_envelope(self) -> None:
        cases = [
            ({"params": []}, "params must be an object"),
            ({"params": {"name": 123, "arguments": {}}}, "name must be a string"),
            ({"params": {"name": "switchyard_doctor", "arguments": []}}, "arguments must be an object"),
            ({"params": {"name": "switchyard_doctor", "arguments": False}}, "arguments must be an object"),
        ]

        for payload, expected in cases:
            with self.subTest(expected=expected):
                response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call", **payload})

                self.assertEqual(response["error"]["code"], -32602)
                self.assertIn(expected, response["error"]["message"])

    def test_tools_list_includes_brief_and_up(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

        names = {tool["name"] for tool in response["result"]["tools"]}
        self.assertIn("switchyard_brief", names)
        self.assertIn("switchyard_create", names)
        self.assertIn("switchyard_list", names)
        self.assertIn("switchyard_up", names)
        self.assertIn("switchyard_checkout", names)
        self.assertIn("switchyard_uncheckout", names)
        self.assertIn("switchyard_down", names)

    def test_resources_list_includes_project_context_and_agent_guide(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})

        resources = {resource["uri"]: resource for resource in response["result"]["resources"]}
        self.assertEqual(resources["switchyard://project/brief"]["mimeType"], "application/json")
        self.assertEqual(resources["switchyard://project/doctor"]["mimeType"], "application/json")
        self.assertEqual(resources["switchyard://agent/guide"]["mimeType"], "text/markdown")

    def test_resources_read_project_context_without_initializing_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            home = Path(temp) / "home"
            root.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[env]
link = [".env.local"]

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}):
                set_server_root(root)
                try:
                    doctor_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "resources/read",
                            "params": {"uri": "switchyard://project/doctor"},
                        }
                    )
                    brief_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 4,
                            "method": "resources/read",
                            "params": {"uri": "switchyard://project/brief"},
                        }
                    )
                    guide_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 5,
                            "method": "resources/read",
                            "params": {"uri": "switchyard://agent/guide"},
                        }
                    )
                finally:
                    set_server_root(None)

        doctor = json.loads(doctor_response["result"]["contents"][0]["text"])
        brief = json.loads(brief_response["result"]["contents"][0]["text"])
        guide = guide_response["result"]["contents"][0]["text"]
        self.assertEqual(doctor["project"], "demo")
        self.assertEqual(doctor["env_warnings"], ["missing link source .env.local"])
        self.assertEqual(brief["project"], "demo")
        self.assertEqual(brief["configured_services"], ["web"])
        self.assertEqual(brief["services"], [])
        self.assertEqual(brief["env_warnings"], ["missing link source .env.local"])
        self.assertIn("switchyard_brief", guide)
        self.assertFalse(home.exists())

    def test_resources_read_rejects_unknown_or_malformed_uri(self) -> None:
        cases = [
            ({}, "uri must be a string"),
            ({"uri": 123}, "uri must be a string"),
            ({"uri": "switchyard://missing"}, "unknown resource"),
        ]

        for params, expected in cases:
            with self.subTest(expected=expected):
                response = handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "resources/read",
                        "params": params,
                    }
                )

                self.assertIn("error", response)
                self.assertIn(expected, response["error"]["message"])

    def test_prompts_list_and_get_agent_workflows(self) -> None:
        list_response = handle_request({"jsonrpc": "2.0", "id": 7, "method": "prompts/list"})
        prompts = {prompt["name"]: prompt for prompt in list_response["result"]["prompts"]}

        self.assertIn("switchyard_runtime_handoff", prompts)
        self.assertIn("switchyard_branch_runtime", prompts)
        self.assertEqual(prompts["switchyard_branch_runtime"]["arguments"][0]["name"], "branch")
        self.assertTrue(prompts["switchyard_branch_runtime"]["arguments"][0]["required"])

        handoff_response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "prompts/get",
                "params": {"name": "switchyard_runtime_handoff"},
            }
        )
        branch_response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "prompts/get",
                "params": {
                    "name": "switchyard_branch_runtime",
                    "arguments": {"branch": "feature/demo", "services": "web api"},
                },
            }
        )

        handoff_text = handoff_response["result"]["messages"][0]["content"]["text"]
        branch_text = branch_response["result"]["messages"][0]["content"]["text"]
        self.assertIn("switchyard://project/brief", handoff_text)
        self.assertIn("switchyard_create", handoff_text)
        self.assertIn("feature/demo", branch_text)
        self.assertIn("web api", branch_text)
        self.assertIn("switchyard_up", branch_text)

    def test_prompts_get_rejects_missing_branch_and_bad_arguments(self) -> None:
        cases = [
            ({"name": "switchyard_branch_runtime"}, "branch is required"),
            ({"name": "switchyard_branch_runtime", "arguments": {"branch": 123}}, "arguments must be an object of strings"),
            ({"name": "switchyard_runtime_handoff", "arguments": []}, "arguments must be an object"),
            ({"name": "missing"}, "unknown prompt"),
            ({}, "name must be a string"),
        ]

        for params, expected in cases:
            with self.subTest(expected=expected):
                response = handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "prompts/get",
                        "params": params,
                    }
                )

                self.assertIn("error", response)
                self.assertIn(expected, response["error"]["message"])

    def test_tools_list_includes_safety_annotations(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        for name in [
            "switchyard_doctor",
            "switchyard_status",
            "switchyard_list",
            "switchyard_brief",
            "switchyard_where",
            "switchyard_logs",
        ]:
            with self.subTest(name=name):
                self.assertTrue(tools[name]["annotations"]["readOnlyHint"])
                self.assertFalse(tools[name]["annotations"]["openWorldHint"])

        self.assertFalse(tools["switchyard_up"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["switchyard_up"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["switchyard_up"]["annotations"]["idempotentHint"])
        self.assertTrue(tools["switchyard_up"]["annotations"]["openWorldHint"])
        self.assertFalse(tools["switchyard_checkout"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["switchyard_checkout"]["annotations"]["idempotentHint"])
        self.assertFalse(tools["switchyard_checkout"]["annotations"]["openWorldHint"])

        self.assertFalse(tools["switchyard_create"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["switchyard_create"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["switchyard_down"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["switchyard_uncheckout"]["annotations"]["destructiveHint"])

    def test_tools_list_includes_output_schemas(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        for name, tool in tools.items():
            with self.subTest(name=name):
                self.assertIn("outputSchema", tool)
                self.assertEqual(tool["outputSchema"]["type"], "object")
        self.assertIn("services", tools["switchyard_status"]["outputSchema"]["properties"])
        self.assertIn("logs", tools["switchyard_logs"]["outputSchema"]["properties"])

    def test_tools_list_describes_worktree_scoped_branch_defaults(self) -> None:
        response = handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})

        tools = {tool["name"]: tool for tool in response["result"]["tools"]}
        for name in ["switchyard_status", "switchyard_uncheckout", "switchyard_down"]:
            with self.subTest(name=name):
                description = tools[name]["inputSchema"]["properties"]["branch"]["description"]
                self.assertIn("registered worktree branch", description)
                self.assertIn("project root", description)

    def test_doctor_tool_returns_structured_content(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[env]
link = [".env.local"]

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                config = load_config(root / "switchyard.toml")
                worktree = Registry().default_worktree_path(config, "feature/demo")
                worktree.mkdir(parents=True)
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "switchyard_doctor", "arguments": {"cwd": str(root)}},
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["project"], "demo")
        self.assertEqual(result["structuredContent"]["services"], ["web"])
        self.assertEqual(result["structuredContent"]["env_warnings"], ["missing link source .env.local"])

    def test_tool_cwd_under_server_root_cannot_switch_to_nested_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            nested = root / "nested"
            nested.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "parent"

[services.web]
command = "python -m http.server {port}"
"""
            )
            (nested / "switchyard.toml").write_text(
                """
[project]
name = "nested"

[services.api]
command = "python -m http.server {port}"
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                config = load_config(root / "switchyard.toml")
                worktree = Registry().default_worktree_path(config, "feature/demo")
                worktree.mkdir(parents=True)
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "switchyard_doctor", "arguments": {"cwd": str(nested)}},
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["project"], "parent")
        self.assertEqual(Path(result["structuredContent"]["project_root"]).resolve(), root.resolve())
        self.assertEqual(result["structuredContent"]["services"], ["web"])

    def test_read_only_tools_do_not_initialize_switchyard_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            home = Path(temp) / "home"
            root.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}):
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "switchyard_doctor", "arguments": {}},
                        }
                    )
                finally:
                    set_server_root(None)

        self.assertFalse(response["result"]["isError"])
        self.assertFalse(home.exists())

    def test_status_tool_returns_object_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / ".switchyard-home"
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}):
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 4,
                            "method": "tools/call",
                            "params": {"name": "switchyard_status", "arguments": {}},
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"], {"services": []})

    def test_nested_brief_and_status_share_exact_branch_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            nested = root / "src"
            nested.mkdir()
            git(root, "init", "-b", "feature/a")
            path = root / "switchyard.toml"
            path.write_text('[services.web]\ncommand="dev"\n')
            config = load_config(path)
            self.enterContext(patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}))
            self.enterContext(patch("switchyard.runtime.process_matches", return_value=True))
            registry = Registry()
            for branch in ("feature/a", "other"):
                registry.upsert_service(config, {"service": "web", "branch": branch, "pid": 123})
            set_server_root(root)
            self.addCleanup(set_server_root, None)

            for tool in ("switchyard_status", "switchyard_brief"):
                for arguments, expected in (
                    ({}, {"feature/a", "other"}),
                    ({"cwd": str(nested)}, {"feature/a"}),
                    ({"cwd": str(nested), "branch": "other"}, {"other"}),
                    ({"branch": "feature_a"}, None),
                ):
                    with self.subTest(tool=tool, arguments=arguments):
                        result = handle_request({
                            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": tool, "arguments": arguments},
                        })["result"]
                        if expected is None:
                            self.assertTrue(result["isError"])
                            self.assertIn("collide", result["content"][0]["text"])
                            continue
                        self.assertFalse(result["isError"])
                        rows = result["structuredContent"]["services"]
                        self.assertEqual({row["branch"] for row in rows}, expected)
                        self.assertTrue(all(row["status"] == "running" for row in rows))

    def test_stop_tools_report_mixed_results_and_retain_failed_targets(self):
        for tool, blocked in (("switchyard_down", False), ("switchyard_uncheckout", False), ("switchyard_down", True)):
            with self.subTest(tool=tool, blocked=blocked), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                path = root / "switchyard.toml"
                path.write_text('[services.web]\ncommand="dev"\n[services.api]\ncommand="dev"\n')
                config = load_config(path)
                with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}):
                    registry = Registry()
                    set_server_root(root)
                    self.addCleanup(set_server_root, None)
                    is_down = tool == "switchyard_down"
                    save = registry.upsert_service if is_down else registry.upsert_checkout
                    list_records = registry.services if is_down else registry.checkouts
                    for service, pid in (("api", 101), ("web", 102)):
                        save(config, {"branch": "alpha", "service": service, "pid": pid,
                                      "process_identity": f"fixture-{pid}", "listen_port": 8000})
                    if blocked:
                        registry.upsert_checkout(config, {
                            "branch": "alpha", "service": "api", "pid": 103,
                            "process_identity": "fixture-103", "listen_port": 8001,
                        })
                    request = {
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": tool, "arguments": {"branch": "alpha"}},
                    }
                    with patch("switchyard.runtime.process_matches", return_value=True), patch(
                        "switchyard.runtime.stop_process_group", side_effect=lambda pid, **kwargs: pid == 102
                    ) as stop:
                        result = handle_request(request)["result"]
                        expected_pids = [103 if blocked else 101, 102]
                        self.assertEqual(stop.call_args_list, [
                            call(pid, identity=f"fixture-{pid}") for pid in expected_pids
                        ])
                        self.assertEqual([row["service"] for row in list_records(root)], ["api"])
                        self.assertTrue(result["isError"], result)
                        messages = result["structuredContent"]["messages"]
                        self.assertEqual(len(messages), 2)
                        self.assertIn("alpha/api: could not stop", messages[0])
                        self.assertIn("registry entry retained", messages[0])
                        self.assertIn("alpha/web: stopped" if is_down else "alpha/web: unchecked", messages[1])
                        if blocked:
                            self.assertIsNotNone(registry.find_checkout(root, "api", "alpha"))
                        for message in messages:
                            self.assertIn(message, result["content"][0]["text"])
                        stop.reset_mock()
                        stop.side_effect = None
                        stop.return_value = True
                        retry = handle_request(request)["result"]
                        self.assertFalse(retry["isError"])
                        self.assertEqual(stop.call_args_list, [
                            call(pid, identity=f"fixture-{pid}") for pid in ([103, 101] if blocked else [101])
                        ])
                        self.assertEqual(list_records(root), [])
                        self.assertEqual(registry.checkouts(root), [])

    def test_stop_runtime_error_keeps_the_standard_tool_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text('[services.web]\ncommand="dev"\n')
            self.enterContext(patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}))
            set_server_root(root)
            self.addCleanup(set_server_root, None)
            with patch("switchyard.mcp.stop_services", side_effect=RuntimeError("registry unavailable")):
                result = handle_request({
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "switchyard_down"},
                })["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(result["structuredContent"], {"error": "registry unavailable"})

    def test_status_tool_scopes_to_registered_worktree_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            root = workspace / "project"
            worktree = workspace / "feature-demo"
            root.mkdir()
            worktree.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                for branch, port in [("feature/demo", 41000), ("feature/other", 41001)]:
                    branch_slug = branch.replace("/", "-")
                    registry.upsert_service(
                        config,
                        {
                            "project": config.name,
                            "branch": branch,
                            "service": "web",
                            "pid": 0,
                            "command": "python -m http.server",
                            "port": port,
                            "url": f"http://web.{branch_slug}.demo.localhost:7331",
                            "log_file": str(workspace / f"{branch_slug}.log"),
                        },
                    )
                set_server_root(root)
                try:
                    root_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 15,
                            "method": "tools/call",
                            "params": {"name": "switchyard_status", "arguments": {}},
                        }
                    )
                    worktree_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 16,
                            "method": "tools/call",
                            "params": {"name": "switchyard_status", "arguments": {"cwd": str(worktree)}},
                        }
                    )
                finally:
                    set_server_root(None)

        self.assertFalse(root_response["result"]["isError"])
        self.assertFalse(worktree_response["result"]["isError"])
        root_branches = {item["branch"] for item in root_response["result"]["structuredContent"]["services"]}
        worktree_services = worktree_response["result"]["structuredContent"]["services"]
        self.assertEqual(root_branches, {"feature/demo", "feature/other"})
        self.assertEqual([item["branch"] for item in worktree_services], ["feature/demo"])

    def test_create_tool_creates_worktree_and_list_reports_it(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            git(root, "init")
            git(root, "config", "user.email", "test@example.com")
            git(root, "config", "user.name", "Test User")
            (root / "README.md").write_text("demo\n")
            (root / ".env.local").write_text("secret=local\n")
            git(root, "add", "README.md", ".env.local")
            git(root, "commit", "-m", "init")
            (root / "switchyard.toml").write_text(
                """
[env]
copy = [".env.local"]

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                set_server_root(root)
                try:
                    create_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 5,
                            "method": "tools/call",
                            "params": {"name": "switchyard_create", "arguments": {"branch": "feature/demo"}},
                        }
                    )
                    list_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 6,
                            "method": "tools/call",
                            "params": {"name": "switchyard_list", "arguments": {}},
                        }
                    )
                    collision_response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 7,
                            "method": "tools/call",
                            "params": {"name": "switchyard_create", "arguments": {"branch": "feature-demo"}},
                        }
                    )
                finally:
                    set_server_root(None)

            create_result = create_response["result"]["structuredContent"]
            worktree = Path(create_result["worktree"])
            self.assertTrue(create_result["created"])
            self.assertEqual(create_result["branch"], "feature/demo")
            self.assertEqual((worktree / ".env.local").read_text(), "secret=local\n")
            self.assertEqual(list_response["result"]["structuredContent"]["worktrees"][0]["branch"], "feature/demo")
            self.assertTrue(collision_response["result"]["isError"])
            self.assertIn("branch names collide", collision_response["result"]["content"][0]["text"])

    def test_where_only_exposes_a_verified_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "switchyard.toml"
            path.write_text('[services.web]\ncommand="dev"\n')
            config = load_config(path)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                registry = Registry()
                set_server_root(root)
                self.addCleanup(set_server_root, None)
                common = {"branch": "alpha", "service": "web"}
                service = {
                    **common, "backend_host": "127.0.0.1", "port": 41001,
                    "desired_port": 8000, "pid": 1, "process_identity": "service",
                    "url": "http://web.alpha.demo.localhost:7331",
                }
                mapping = {
                    "listen_host": "127.0.0.1", "listen_port": 8000,
                    "target_host": "127.0.0.1", "target_port": 41001,
                }
                checkout = {**common, **mapping, "pid": 2, "process_identity": "forwarder"}
                cases = [
                    ({"checkout": {"listen_port": 9999}}, None, False),
                    ({}, {}, True),
                    ({"process_identity": "stale"}, {}, False),
                    ({"process_identity": "", "command": "dev"}, {}, False),
                    ({}, {"process_identity": "stale"}, False),
                    ({}, {"target_host": "localhost"}, False),
                    ({}, {"target_port": 41002}, False),
                    ({}, {"listen_port": 8001}, False),
                ]
                for service_change, checkout_change, valid in cases:
                    with self.subTest(service=service_change, checkout=checkout_change):
                        record = {**service, **service_change}
                        registry.upsert_service(config, record)
                        if checkout_change is not None:
                            registry.upsert_checkout(config, {**checkout, **checkout_change})
                        with patch("switchyard.runtime.process_matches",
                                   side_effect=lambda row: row["process_identity"] in ("service", "forwarder")) as matches:
                            reply = handle_request({
                                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "switchyard_where", "arguments": common},
                            })
                        self.assertEqual(registry.find_service(root, "web", "alpha"), record)
                        self.assertEqual(matches.call_args_list[0].args[0], record)
                        self.assertEqual(sum(c.args[0] == record for c in matches.call_args_list), 1)
                        if record["process_identity"] != "service":
                            self.assertTrue(reply["result"]["isError"])
                            self.assertNotIn("url", reply["result"]["structuredContent"])
                            continue
                        expected = dict(record)
                        expected.pop("checkout", None)
                        if valid:
                            expected["checkout"] = mapping
                        self.assertEqual(reply["result"]["structuredContent"], expected)
                        self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), expected)

    def test_checkout_tool_maps_and_unmaps_canonical_port(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                set_server_root(root)
                try:
                    with patch("switchyard.mcp.start_checkouts", return_value=["checked out web"]) as start:
                        with patch("switchyard.mcp.stop_checkouts", return_value=["unchecked web"]) as stop:
                            checkout_response = handle_request(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 8,
                                    "method": "tools/call",
                                    "params": {
                                        "name": "switchyard_checkout",
                                        "arguments": {"branch": "feature/demo", "services": ["web"]},
                                    },
                                }
                            )
                            uncheckout_response = handle_request(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 9,
                                    "method": "tools/call",
                                    "params": {
                                        "name": "switchyard_uncheckout",
                                        "arguments": {"branch": "feature/demo", "services": ["web"]},
                                    },
                                }
                            )
                finally:
                    set_server_root(None)

        checkout_result = checkout_response["result"]["structuredContent"]
        self.assertEqual(checkout_result["messages"], ["checked out web"])
        self.assertEqual(start.call_args.args[2:], ("feature/demo", ["web"]))
        self.assertEqual(uncheckout_response["result"]["structuredContent"]["messages"], ["unchecked web"])
        self.assertEqual(stop.call_args.args[2:], ("feature/demo", ["web"]))

    def test_up_tool_accepts_profile_for_service_and_env_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.mkdir(exist_ok=True)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.api]
command = "api --db {postgres_port}"

[services.web]
command = "python -m http.server {port}"
port = 8000

[profiles.shared]
services = ["api", "web"]
[profiles.shared.env]
POSTGRES_PORT = "5432"
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                config = load_config(root / "switchyard.toml")
                worktree = Registry().default_worktree_path(config, "feature/demo")
                worktree.mkdir(parents=True)
                set_server_root(root)
                try:
                    with patch("switchyard.mcp.start_services", return_value=["started api", "started web"]) as start:
                        response = handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 18,
                                "method": "tools/call",
                                "params": {
                                    "name": "switchyard_up",
                                    "arguments": {"branch": "feature/demo", "profile": "shared"},
                                },
                            }
                        )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["profile"], "shared")
        self.assertEqual(result["structuredContent"]["services"], ["api", "web"])
        self.assertEqual(start.call_args.args[4], ["api", "web"])
        self.assertEqual(start.call_args.args[5], {"POSTGRES_PORT": "5432"})

    def test_logs_tool_returns_line_arrays_and_text_tail(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                log_file = registry.log_path(config, "feature/demo", "web")
                log_file.write_text("alpha\nbeta\ngamma\n")
                registry.upsert_service(
                    config,
                    {
                        "project": config.name,
                        "branch": "feature/demo",
                        "service": "web",
                        "pid": 123,
                        "command": "python -m http.server",
                        "port": 41000,
                        "url": "http://web.feature-demo.demo.localhost:7331",
                        "log_file": str(log_file),
                    },
                )
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 10,
                            "method": "tools/call",
                            "params": {
                                "name": "switchyard_logs",
                                "arguments": {"branch": "feature/demo", "service": "web", "lines": 2},
                            },
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["logs"][0]["lines"], ["beta", "gamma"])
        self.assertIn("beta\ngamma", result["content"][0]["text"])
        self.assertNotIn("b\ne\nt\na", result["content"][0]["text"])

    def test_logs_tool_rejects_tampered_log_path_outside_registry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            outside_log = root / "outside.log"
            outside_log.write_text("secret\n")
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_service(
                    config,
                    {
                        "project": config.name,
                        "branch": "feature/demo",
                        "service": "web",
                        "pid": 123,
                        "command": "python -m http.server",
                        "port": 41000,
                        "url": "http://web.feature-demo.demo.localhost:7331",
                        "log_file": str(outside_log),
                    },
                )
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 10,
                            "method": "tools/call",
                            "params": {
                                "name": "switchyard_logs",
                                "arguments": {"branch": "feature/demo", "service": "web", "lines": 2},
                            },
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("refusing to read log outside Switchyard log directory", result["content"][0]["text"])

    def test_logs_tool_rejects_non_integer_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 11,
                            "method": "tools/call",
                            "params": {
                                "name": "switchyard_logs",
                                "arguments": {"branch": "feature/demo", "service": "web", "lines": "2"},
                            },
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("lines must be an integer", result["content"][0]["text"])

    def test_tools_reject_non_string_branch_and_service_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )
            cases = [
                ("switchyard_status", {"branch": 123}, "branch must be a string"),
                ("switchyard_brief", {"branch": 123}, "branch must be a string"),
                ("switchyard_where", {"service": 123}, "service must be a string"),
                ("switchyard_where", {"service": "web", "branch": 123}, "branch must be a string"),
                ("switchyard_logs", {"service": 123}, "service must be a string"),
                ("switchyard_logs", {"branch": 123}, "branch must be a string"),
                ("switchyard_up", {"branch": 123}, "branch must be a string"),
            ]

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / ".switchyard-home")}):
                set_server_root(root)
                try:
                    responses = [
                        (
                            name,
                            expected,
                            handle_request(
                                {
                                    "jsonrpc": "2.0",
                                    "id": index,
                                    "method": "tools/call",
                                    "params": {"name": name, "arguments": arguments},
                                }
                            ),
                        )
                        for index, (name, arguments, expected) in enumerate(cases, start=20)
                    ]
                finally:
                    set_server_root(None)

        for name, expected, response in responses:
            with self.subTest(name=name, expected=expected):
                result = response["result"]
                self.assertTrue(result["isError"])
                self.assertIn(expected, result["content"][0]["text"])

    def test_tools_reject_unknown_arguments_before_side_effects(self) -> None:
        for name, arguments in [
            ("switchyard_doctor", {"typo": True}),
            ("switchyard_up", {"branch": "feature/demo", "servies": ["web"]}),
        ]:
            with self.subTest(name=name):
                response = handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 30,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )

                result = response["result"]
                self.assertTrue(result["isError"])
                self.assertIn("unexpected argument(s)", result["content"][0]["text"])

    def test_tools_reject_non_string_cwd_before_project_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            set_server_root(root)
            try:
                response = handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 31,
                        "method": "tools/call",
                        "params": {"name": "switchyard_doctor", "arguments": {"cwd": 123}},
                    }
                )
            finally:
                set_server_root(None)

        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("cwd must be a string", result["content"][0]["text"])

    def test_tool_cwd_must_stay_under_server_root(self) -> None:
        with tempfile.TemporaryDirectory() as allowed, tempfile.TemporaryDirectory() as other:
            allowed_root = Path(allowed)
            other_root = Path(other)
            (allowed_root / "switchyard.toml").write_text(
                """
[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )
            (other_root / "switchyard.toml").write_text(
                """
[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            set_server_root(allowed_root)
            try:
                response = handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "switchyard_doctor", "arguments": {"cwd": str(other_root)}},
                    }
                )
            finally:
                set_server_root(None)

        result = response["result"]
        self.assertTrue(result["isError"])
        self.assertIn("cwd must stay under MCP server root or a registered worktree", result["content"][0]["text"])

    def test_tool_cwd_may_use_registered_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            root = workspace / "project"
            worktree = workspace / "feature-demo"
            root.mkdir()
            git(root, "init")
            git(root, "config", "user.email", "test@example.com")
            git(root, "config", "user.name", "Test User")
            (root / "README.md").write_text("demo\n")
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )
            git(root, "add", "README.md", "switchyard.toml")
            git(root, "commit", "-m", "init")
            git(root, "worktree", "add", "-b", "feature/demo", str(worktree))

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                set_server_root(root)
                try:
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 12,
                            "method": "tools/call",
                            "params": {
                                "name": "switchyard_brief",
                                "arguments": {"cwd": str(worktree)},
                            },
                        }
                    )
                finally:
                    set_server_root(None)

        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["branch"], "feature/demo")
        self.assertEqual(Path(result["structuredContent"]["project_root"]).resolve(), root.resolve())

    def test_server_launched_from_registered_worktree_uses_parent_project_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            root = workspace / "project"
            worktree = workspace / "feature-demo"
            root.mkdir()
            worktree.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )
            (worktree / "switchyard.toml").write_text((root / "switchyard.toml").read_text())

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                set_server_root(worktree)
                try:
                    tools_response = handle_request({"jsonrpc": "2.0", "id": 32, "method": "tools/list"})
                    response = handle_request(
                        {
                            "jsonrpc": "2.0",
                            "id": 33,
                            "method": "resources/read",
                            "params": {"uri": "switchyard://project/brief"},
                        }
                    )
                finally:
                    set_server_root(None)

        tools = {tool["name"]: tool for tool in tools_response["result"]["tools"]}
        cwd_description = tools["switchyard_brief"]["inputSchema"]["properties"]["cwd"]["description"]
        self.assertIn("Defaults to the server launch cwd", cwd_description)
        self.assertIn("registered worktree", cwd_description)
        brief = json.loads(response["result"]["contents"][0]["text"])
        self.assertEqual(brief["branch"], "feature/demo")
        self.assertEqual(Path(brief["project_root"]).resolve(), root.resolve())
        self.assertEqual(brief["configured_services"], ["web"])

    def test_stop_tools_scope_to_registered_worktree_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            root = workspace / "project"
            worktree = workspace / "feature-demo"
            root.mkdir()
            worktree.mkdir()
            (root / "switchyard.toml").write_text(
                """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                set_server_root(root)
                try:
                    with patch("switchyard.mcp.stop_checkouts", return_value=["unchecked web"]) as stop_checkouts:
                        uncheckout_response = handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 13,
                                "method": "tools/call",
                                "params": {
                                    "name": "switchyard_uncheckout",
                                    "arguments": {"cwd": str(worktree), "services": ["web"]},
                                },
                            }
                        )
                    with patch("switchyard.mcp.stop_services", return_value=["stopped web"]) as stop_services:
                        down_response = handle_request(
                            {
                                "jsonrpc": "2.0",
                                "id": 14,
                                "method": "tools/call",
                                "params": {
                                    "name": "switchyard_down",
                                    "arguments": {"cwd": str(worktree), "services": ["web"]},
                                },
                            }
                        )
                finally:
                    set_server_root(None)

        uncheckout_result = uncheckout_response["result"]["structuredContent"]
        down_result = down_response["result"]["structuredContent"]
        self.assertEqual(uncheckout_result["branch"], "feature/demo")
        self.assertEqual(uncheckout_result["messages"], ["unchecked web"])
        self.assertEqual(down_result["branch"], "feature/demo")
        self.assertEqual(down_result["messages"], ["stopped web"])
        self.assertEqual(stop_checkouts.call_args.args[2:], ("feature/demo", ["web"]))
        self.assertEqual(stop_services.call_args.args[2:], ("feature/demo", ["web"]))


if __name__ == "__main__":
    unittest.main()
