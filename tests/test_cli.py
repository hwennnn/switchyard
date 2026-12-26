from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from switchyard.cli import (
    install_mcp_config,
    main,
    mcp_launch_config,
    mcp_config_text,
    resolve_mcp_project_root,
    resolve_mcp_config_root,
    resolve_mcp_server_root,
    skill_text,
)
from switchyard.config import load_config
from switchyard.registry import Registry


@contextmanager
def chdir(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class CliTests(unittest.TestCase):
    def write_config(self, root: Path) -> None:
        (root / "switchyard.toml").write_text(
            """
[project]
name = "demo"

[services.web]
command = "python -m http.server {port}"
port = 8000

[profiles.shared]
services = ["web"]
[profiles.shared.env]
POSTGRES_PORT = "5432"
"""
        )

    def test_init_dry_run_json_does_not_write_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            stdout = StringIO()
            with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["init", "--dry-run", "--json"])

            data = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertTrue(data["ok"])
            self.assertEqual(data["action"], "init")
            self.assertTrue(data["dry_run"])
            self.assertFalse(data["written"])
            self.assertFalse(data["created_config"])
            self.assertFalse(data["overwrote_config"])
            self.assertFalse(data["created_local_state"])
            self.assertFalse(data["would_fail"])
            self.assertEqual(data["root"], str(root))
            self.assertEqual(data["detected_service"]["name"], "web")
            self.assertIn("[services.web]", data["config_text"])
            self.assertFalse((root / "switchyard.toml").exists())
            self.assertFalse((root / ".switchyard").exists())

    def test_init_json_writes_repo_root_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            app = root / "packages" / "web"
            app.mkdir(parents=True)
            subprocess.run(["git", "init"], cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            stdout = StringIO()
            with chdir(app), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["init", "--json"])

            data = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertFalse(data["dry_run"])
            self.assertTrue(data["written"])
            self.assertTrue(data["created_config"])
            self.assertFalse(data["overwrote_config"])
            self.assertTrue(data["created_local_state"])
            self.assertEqual(data["root"], str(root))
            self.assertEqual(data["config"], str(root / "switchyard.toml"))
            self.assertTrue((root / "switchyard.toml").exists())
            self.assertTrue((root / ".switchyard" / ".gitignore").exists())

    def test_init_json_existing_config_failure_stays_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "switchyard.toml").write_text("already here\n")

            stdout = StringIO()
            with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["init", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("already exists", data["error"])

    def test_init_dry_run_json_reports_existing_config_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "switchyard.toml").write_text("already here\n")

            stdout = StringIO()
            with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["init", "--dry-run", "--json"])

            data = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertTrue(data["ok"])
            self.assertTrue(data["would_fail"])
            self.assertIn("already exists", data["failure_reason"])
            self.assertFalse(data["would_write_config"])
            self.assertFalse(data["would_create_local_state"])
            self.assertFalse((root / ".switchyard").exists())

    def test_init_force_json_reports_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "switchyard.toml").write_text("already here\n")

            stdout = StringIO()
            with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["init", "--force", "--json"])

            data = json.loads(stdout.getvalue())
            self.assertEqual(code, 0)
            self.assertTrue(data["written"])
            self.assertFalse(data["created_config"])
            self.assertTrue(data["overwrote_config"])
            self.assertIn("[services.web]", (root / "switchyard.toml").read_text())

    def test_doctor_json_success(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["doctor", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["project"]["name"], "demo")
        self.assertEqual(data["services"], ["web"])
        self.assertEqual(data["proxy"]["url"], "http://127.0.0.1:7331")
        self.assertEqual(data["env_warnings"], [])

    def test_doctor_json_reports_missing_env_sources(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "switchyard.toml").write_text(
                """
[env]
link = [".env.local"]
copy = ["secrets/dev.env"]

[services.web]
command = "python -m http.server {port}"
"""
            )

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["doctor", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(
            data["env_warnings"],
            ["missing link source .env.local", "missing copy source secrets/dev.env"],
        )

    def test_doctor_json_failure_stays_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["doctor", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("switchyard.toml", data["error"])

    def test_proxy_stop_retains_unverified_group_and_allows_verified_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            port = load_config(root / "switchyard.toml").proxy.port
            with (
                patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}),
                patch("switchyard.runtime.process_matches", side_effect=lambda row: row.get("process_identity") == "proxy-42"),
                patch("switchyard.runtime.group_running", return_value=True),
                patch("switchyard.runtime.stop_process_group", return_value=True) as stop,
            ):
                registry = Registry()
                record = {"pid": 42, "port": port}
                registry.set_proxy(port, record)
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(["proxy", "stop"]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn("error: cannot verify ownership", stderr.getvalue())
                self.assertNotIn("Traceback", stderr.getvalue())
                self.assertEqual(registry.get_proxy(port), record)
                stop.assert_not_called()

                registry.set_proxy(port, dict(record, process_identity="proxy-42"))
                stdout, stderr = StringIO(), StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(main(["proxy", "stop"]), 0)
                self.assertEqual(stdout.getvalue(), "proxy stopped\n")
                self.assertEqual(stderr.getvalue(), "")
                stop.assert_called_once_with(record["pid"], identity="proxy-42")
                self.assertIsNone(registry.get_proxy(port))

    def test_proxy_serve_rejects_non_loopback_host(self) -> None:
        stderr = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(stderr):
            code = main(["proxy", "serve", "--host", "0.0.0.0"])

        self.assertEqual(code, 1)
        self.assertIn("--host must be a loopback host", stderr.getvalue())

    def test_proxy_serve_validates_host_before_starting(self) -> None:
        with patch("switchyard.cli.serve") as serve_proxy:
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                code = main(["proxy", "serve", "--host", "localhost", "--port", "7332"])

        self.assertEqual(code, 0)
        serve_proxy.assert_called_once()
        self.assertEqual(serve_proxy.call_args.args[:2], ("localhost", 7332))

    def test_forward_serve_rejects_non_loopback_hosts(self) -> None:
        cases = [
            ["--host", "0.0.0.0"],
            ["--target-host", "192.168.1.20"],
        ]
        for extra in cases:
            stderr = StringIO()
            with self.subTest(extra=extra), redirect_stdout(StringIO()), redirect_stderr(stderr):
                code = main(["forward", "serve", "--port", "7332", "--target-port", "41000", *extra])

            self.assertEqual(code, 1)
            self.assertIn("must be a loopback host", stderr.getvalue())

    def test_mcp_config_text_uses_project_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            text = mcp_config_text("switchyard", root)

        self.assertIn('"--project", "switchyard"', text)
        self.assertNotIn("cwd =", text)
        self.assertNotIn(str(root), text)
        self.assertNotIn("/path/to/project", text)

    def test_mcp_launch_config_prefers_invoked_console_script(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "switchyard"
            script.write_text("#!/bin/sh\n")

            with patch.object(sys, "argv", [str(script)]), patch("switchyard.cli.shutil.which", return_value=None):
                command, args, comments = mcp_launch_config("switchyard")

        self.assertEqual(command, str(script.resolve()))
        self.assertEqual(args, ["mcp", "--project", "switchyard"])
        self.assertEqual(comments, [])

    def test_mcp_launch_config_falls_back_to_current_python(self) -> None:
        with patch.object(sys, "argv", ["python"]), patch("switchyard.cli.shutil.which", return_value=None):
            command, args, comments = mcp_launch_config("switchyard")

        self.assertEqual(command, sys.executable)
        self.assertEqual(args, ["-m", "switchyard", "mcp", "--project", "switchyard"])
        self.assertTrue(comments)

    def test_mcp_launch_config_avoids_project_local_executables(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            bin_dir = root / ".venv" / "bin"
            bin_dir.mkdir(parents=True)
            local_switchyard = bin_dir / "switchyard"
            local_python = bin_dir / "python"
            local_switchyard.write_text("#!/bin/sh\n")
            local_python.write_text("#!/bin/sh\n")

            with (
                patch.object(sys, "argv", [str(local_switchyard)]),
                patch.object(sys, "executable", str(local_python)),
                patch("switchyard.cli.shutil.which", return_value=str(local_switchyard)),
            ):
                command, args, comments = mcp_launch_config("switchyard", root=root)
                text = mcp_config_text("switchyard", root)

        self.assertEqual(command, "switchyard")
        self.assertEqual(args, ["mcp", "--project", "switchyard"])
        self.assertTrue(comments)
        self.assertNotIn(str(root), text)

    def test_mcp_config_root_discovers_project_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subdir = root / "app" / "web"
            subdir.mkdir(parents=True)
            self.write_config(root)

            resolved, found_config = resolve_mcp_config_root(str(subdir))

        self.assertTrue(found_config)
        self.assertEqual(resolved, root)

    def test_mcp_server_root_discovers_project_from_subdir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subdir = root / "app" / "web"
            subdir.mkdir(parents=True)
            self.write_config(root)

            with chdir(subdir):
                resolved = resolve_mcp_server_root(None)

        self.assertEqual(resolved, root)

    def test_mcp_server_root_resolves_registered_project_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            outside = root / "outside"
            outside.mkdir()
            self.write_config(root)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    code = main(["mcp", "config", "--name", "switchyard-demo"])
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(outside):
                resolved = resolve_mcp_project_root("switchyard-demo")

        self.assertEqual(code, 0)
        self.assertEqual(resolved, root)

    def test_mcp_project_alias_requires_exact_registered_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            child = root / "nested"
            child.mkdir()
            self.write_config(root)
            home = root / "home"
            Registry(home).register_project_alias("switchyard-demo", child)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}):
                with self.assertRaisesRegex(FileNotFoundError, "no longer has switchyard.toml"):
                    resolve_mcp_project_root("switchyard-demo")

    def test_mcp_projects_json_lists_registered_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            outside = root / "outside"
            outside.mkdir()
            self.write_config(root)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    config_code = main(["mcp", "config", "--name", "switchyard-demo"])

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(outside):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    projects_code = main(["mcp", "projects", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(config_code, 0)
        self.assertEqual(projects_code, 0)
        self.assertEqual(data["home"], str(root / "home"))
        self.assertEqual(data["state_path"], str(root / "home" / "state.json"))
        self.assertEqual(
            data["projects"],
            [
                {
                    "name": "switchyard-demo",
                    "root": str(root),
                    "config": str(root / "switchyard.toml"),
                    "status": "ok",
                }
            ],
        )

    def test_mcp_projects_json_reports_stale_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            home = root / "home"
            self.write_config(root)
            Registry(home).register_project_alias("stale", root / "missing")

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "projects", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(data["projects"][0]["name"], "stale")
        self.assertEqual(data["projects"][0]["status"], "missing")
        self.assertIsNone(data["projects"][0]["config"])

    def test_mcp_projects_empty_does_not_create_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            home = root / "home"

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "projects", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(data["home"], str(home))
        self.assertEqual(data["state_path"], str(home / "state.json"))
        self.assertEqual(data["projects"], [])
        self.assertFalse(home.exists())

    def test_mcp_config_refuses_alias_collision_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            first = workspace / "first"
            second = workspace / "second"
            first.mkdir()
            second.mkdir()
            self.write_config(first)
            self.write_config(second)
            home = workspace / "home"

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(first):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    first_code = main(["mcp", "config"])

            stderr = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(second):
                with redirect_stdout(StringIO()), redirect_stderr(stderr):
                    second_code = main(["mcp", "config"])

            state = Registry(home, create=False).read()

        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 1)
        self.assertIn("already points", stderr.getvalue())
        self.assertEqual(state["project_aliases"]["switchyard"], str(first))

    def test_mcp_config_force_replaces_alias_collision(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            first = workspace / "first"
            second = workspace / "second"
            first.mkdir()
            second.mkdir()
            self.write_config(first)
            self.write_config(second)
            home = workspace / "home"

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(first):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    first_code = main(["mcp", "config"])
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(second):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    second_code = main(["mcp", "config", "--force"])

            state = Registry(home, create=False).read()

        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 0)
        self.assertEqual(state["project_aliases"]["switchyard"], str(second))

    def test_mcp_command_launches_from_detected_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subdir = root / "app" / "web"
            subdir.mkdir(parents=True)
            self.write_config(root)

            with chdir(subdir), patch("switchyard.cli.serve_mcp", return_value=0) as serve:
                code = main(["mcp"])

        self.assertEqual(code, 0)
        self.assertEqual(serve.call_args.args[0], root)

    def test_mcp_command_launches_from_registered_worktree_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worktree = root / ".worktrees" / "feature-demo"
            worktree.mkdir(parents=True)
            self.write_config(root)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                with chdir(worktree), patch("switchyard.cli.serve_mcp", return_value=0) as serve:
                    code = main(["mcp"])

        self.assertEqual(code, 0)
        self.assertEqual(serve.call_args.args[0], worktree)

    def test_mcp_config_from_registered_worktree_registers_parent_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worktree = root / ".worktrees" / "feature-demo"
            worktree.mkdir(parents=True)
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                with chdir(worktree), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "config", "--name", "switchyard-demo"])
                state = Registry(root / "home", create=False).read()

        self.assertEqual(code, 0)
        self.assertEqual(state["project_aliases"]["switchyard-demo"], str(root))
        self.assertNotIn(str(worktree), stdout.getvalue())

    def test_mcp_registered_worktree_refuses_stale_parent_config_under_another_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            outer = Path(temp).resolve()
            stale_root = outer / "stale"
            worktree = stale_root / ".worktrees" / "feature-demo"
            stale_root.mkdir()
            worktree.mkdir(parents=True)
            self.write_config(outer)
            self.write_config(stale_root)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(outer / "home")}):
                config = load_config(stale_root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                (stale_root / "switchyard.toml").unlink()
                with self.assertRaises(FileNotFoundError) as raised:
                    resolve_mcp_config_root(str(worktree))

        self.assertIn("parent project no longer has switchyard.toml", str(raised.exception))

    def test_mcp_config_name_must_be_toml_safe(self) -> None:
        with self.assertRaises(ValueError):
            mcp_config_text("bad name", Path.cwd())

    def test_mcp_config_json_registers_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "project"
            home = workspace / "home"
            root.mkdir()
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "config", "--json", "--name", "switchyard-demo"])
                state = Registry(home, create=False).read()

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertTrue(data["registered"])
        self.assertEqual(data["name"], "switchyard-demo")
        self.assertEqual(data["args"][-2:], ["--project", "switchyard-demo"])
        self.assertIn('"--project", "switchyard-demo"', data["config_text"])
        self.assertEqual(data["env"], {"SWITCHYARD_HOME": str(home)})
        self.assertIn("[mcp_servers.switchyard-demo.env]", data["config_text"])
        self.assertNotIn("cwd =", data["config_text"])
        self.assertNotIn(str(root), stdout.getvalue())
        self.assertEqual(state["project_aliases"]["switchyard-demo"], str(root))

    def test_mcp_config_text_uses_codex_home_in_human_message(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "project"
            home = workspace / "home"
            codex_home = workspace / "codex-home"
            root.mkdir()
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "SWITCHYARD_HOME": str(home)}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "config", "--name", "switchyard-demo"])

        self.assertEqual(code, 0)
        self.assertIn(str(codex_home / "config.toml"), stdout.getvalue())
        self.assertNotIn("~/.codex/config.toml", stdout.getvalue())
        self.assertIn("[mcp_servers.switchyard-demo.env]", stdout.getvalue())
        self.assertIn(str(home), stdout.getvalue())

    def test_mcp_config_json_failure_stays_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            stdout = StringIO()
            stderr = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(["mcp", "config", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("switchyard.toml", data["error"])
        self.assertEqual(stderr.getvalue(), "")

    def test_mcp_install_dry_run_detects_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            subdir = root / "app"
            subdir.mkdir()
            self.write_config(root)

            stdout = StringIO()
            with chdir(subdir), redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["mcp", "install", "--dry-run", "--name", "switchyard-demo"])

        self.assertEqual(code, 0)
        self.assertIn("# Would update:", stdout.getvalue())
        self.assertIn("# Would register local MCP project: switchyard-demo", stdout.getvalue())
        self.assertIn("Dry run only: the alias is not registered", stdout.getvalue())
        self.assertIn('"--project", "switchyard-demo"', stdout.getvalue())
        self.assertNotIn("cwd =", stdout.getvalue())
        self.assertNotIn(str(root), stdout.getvalue())
        self.assertNotIn("/path/to/project", stdout.getvalue())

    def test_mcp_install_dry_run_json_does_not_register_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            home = root / "home"
            codex_home = root / "codex-home"
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "SWITCHYARD_HOME": str(home)}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "install", "--dry-run", "--json", "--name", "switchyard-demo"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["registered"])
        self.assertEqual(data["would_register"], "switchyard-demo")
        self.assertEqual(data["would_update"], str(codex_home / "config.toml"))
        self.assertEqual(data["args"][-2:], ["--project", "switchyard-demo"])
        self.assertEqual(data["env"], {"SWITCHYARD_HOME": str(home)})
        self.assertIn("[mcp_servers.switchyard-demo.env]", data["config_text"])
        self.assertFalse(home.exists())
        self.assertFalse((codex_home / "config.toml").exists())

    def test_mcp_install_help_describes_toml_update(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as raised:
            main(["mcp", "install", "--help"])

        self.assertEqual(raised.exception.code, 0)
        self.assertIn("Print the Codex config update without writing it", stdout.getvalue())
        self.assertNotIn("codex mcp add", stdout.getvalue())

    def test_mcp_help_keeps_cwd_out_of_normal_setup(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as raised:
            main(["mcp", "--help"])

        self.assertEqual(raised.exception.code, 0)
        self.assertIn("[config|install|projects|smoke]", stdout.getvalue())
        self.assertIn("commands:", stdout.getvalue())
        self.assertNotIn("positional arguments:", stdout.getvalue())
        self.assertIn("Run inside a project", stdout.getvalue())
        self.assertIn("--project", stdout.getvalue())
        self.assertIn("switchyard mcp install", stdout.getvalue())
        self.assertNotIn("Escape hatch", stdout.getvalue())
        self.assertNotIn("--cwd", stdout.getvalue())
        self.assertNotIn("/path/to/project", stdout.getvalue())

    def test_mcp_setup_subcommand_help_hides_cwd_escape_hatch(self) -> None:
        for command in ["config", "install"]:
            stdout = StringIO()
            with redirect_stdout(stdout), self.assertRaises(SystemExit) as raised:
                main(["mcp", command, "--help"])

            self.assertEqual(raised.exception.code, 0)
            self.assertIn(f"usage: switchyard mcp {command}", stdout.getvalue())
            self.assertNotIn("[config|install|projects|smoke]", stdout.getvalue())
            self.assertNotIn("--cwd", stdout.getvalue())
            self.assertNotIn("/path/to/project", stdout.getvalue())

    def test_mcp_parent_cwd_applies_to_setup_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "project"
            other = workspace / "other"
            root.mkdir()
            other.mkdir()
            self.write_config(root)

            install_stdout = StringIO()
            config_stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(workspace / "home")}):
                with chdir(other), redirect_stderr(StringIO()):
                    with redirect_stdout(install_stdout):
                        install_code = main(["mcp", "--cwd", str(root), "install", "--dry-run"])
                    with redirect_stdout(config_stdout):
                        config_code = main(["mcp", "--cwd", str(root), "config"])

        self.assertEqual(install_code, 0)
        self.assertEqual(config_code, 0)
        self.assertIn('"--project", "switchyard"', install_stdout.getvalue())
        self.assertIn("# Registered local MCP project: switchyard", config_stdout.getvalue())
        self.assertNotIn(str(other), install_stdout.getvalue())
        self.assertNotIn(str(other), config_stdout.getvalue())

    def test_mcp_install_writes_codex_config_with_detected_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            codex_home = root / "codex-home"
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "SWITCHYARD_HOME": str(root / "home")}):
                with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "install", "--name", "switchyard-demo"])
            config_text = (codex_home / "config.toml").read_text()
            state = Registry(root / "home", create=False).read()

        self.assertEqual(code, 0)
        self.assertIn("[mcp_servers.switchyard-demo]", config_text)
        self.assertIn('"--project", "switchyard-demo"', config_text)
        self.assertIn("[mcp_servers.switchyard-demo.env]", config_text)
        self.assertIn(f'"SWITCHYARD_HOME" = {json.dumps(str(root / "home"))}', config_text)
        self.assertNotIn("cwd =", config_text)
        self.assertEqual(state["project_aliases"]["switchyard-demo"], str(root))
        self.assertIn("Codex MCP server", stdout.getvalue())
        self.assertIn("server project: switchyard-demo", stdout.getvalue())

    def test_mcp_install_uses_existing_codex_switchyard_home_for_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            root = workspace / "project"
            root.mkdir()
            codex_home = workspace / "codex-home"
            codex_home.mkdir()
            custom_home = workspace / "custom-switchyard-home"
            default_home = workspace / "user-home" / ".switchyard"
            self.write_config(root)
            (codex_home / "config.toml").write_text(
                f"""
[mcp_servers.switchyard-demo.env]
SWITCHYARD_HOME = {json.dumps(str(custom_home))}
"""
            )

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "HOME": str(workspace / "user-home")}):
                os.environ.pop("SWITCHYARD_HOME", None)
                with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "install", "--json", "--name", "switchyard-demo"])
            data = json.loads(stdout.getvalue())
            custom_state = Registry(custom_home, create=False).read()

        self.assertEqual(code, 0)
        self.assertEqual(data["env"], {"SWITCHYARD_HOME": str(custom_home)})
        self.assertEqual(custom_state["project_aliases"]["switchyard-demo"], str(root))
        self.assertFalse(default_home.exists())

    def test_mcp_install_invalid_codex_config_does_not_register_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            codex_home = root / "codex-home"
            codex_home.mkdir()
            home = root / "home"
            self.write_config(root)
            (codex_home / "config.toml").write_text("[mcp_servers.switchyard-demo]\ncommand = [")

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "SWITCHYARD_HOME": str(home)}):
                with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "install", "--json", "--name", "switchyard-demo"])
            data = json.loads(stdout.getvalue())
            state = Registry(home, create=False).read()

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(state["project_aliases"], {})

    def test_mcp_install_json_writes_codex_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            codex_home = root / "codex-home"
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"CODEX_HOME": str(codex_home), "SWITCHYARD_HOME": str(root / "home")}):
                with chdir(root), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["mcp", "install", "--json", "--name", "switchyard-demo"])

            data = json.loads(stdout.getvalue())
            config_text = (codex_home / "config.toml").read_text()

        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertFalse(data["dry_run"])
        self.assertTrue(data["registered"])
        self.assertIn(data["action"], {"added", "updated", "unchanged"})
        self.assertEqual(data["codex_config_path"], str(codex_home / "config.toml"))
        self.assertEqual(data["server_project"], "switchyard-demo")
        self.assertIn('"--project", "switchyard-demo"', config_text)
        self.assertEqual(data["env"], {"SWITCHYARD_HOME": str(root / "home")})
        self.assertIn("[mcp_servers.switchyard-demo.env]", config_text)

    def test_mcp_install_json_alias_collision_stays_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            first = workspace / "first"
            second = workspace / "second"
            first.mkdir()
            second.mkdir()
            self.write_config(first)
            self.write_config(second)
            home = workspace / "home"

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(first):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    self.assertEqual(main(["mcp", "config", "--name", "switchyard-demo"]), 0)

            stdout = StringIO()
            stderr = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(home)}), chdir(second):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(["mcp", "install", "--json", "--name", "switchyard-demo"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("already points", data["error"])
        self.assertEqual(stderr.getvalue(), "")

    def test_mcp_install_updates_existing_server_block(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            config_path = root / "config.toml"
            config_path.write_text(
                """
model = "gpt-5.5"

[mcp_servers.switchyard]
command = "old"
args = ["mcp", "--cwd", "/old"]

[mcp_servers.switchyard.env]
EXTRA = "kept"
SWITCHYARD_HOME = "/old-home"

[mcp_servers.switchyard.tools.switchyard_up]
approval_mode = "approve"

[mcp_servers.other]
command = "other"
"""
            )

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                _, action = install_mcp_config("switchyard", root, config_path)
            text = config_path.read_text()

        self.assertEqual(action, "updated")
        self.assertIn('model = "gpt-5.5"', text)
        self.assertIn("[mcp_servers.other]", text)
        self.assertIn('"--project", "switchyard"', text)
        self.assertEqual(text.count("[mcp_servers.switchyard.env]"), 1)
        self.assertIn('"EXTRA" = "kept"', text)
        self.assertIn(f'"SWITCHYARD_HOME" = {json.dumps(str(root / "home"))}', text)
        self.assertNotIn("/old-home", text)
        self.assertNotIn("cwd =", text)
        self.assertNotIn("--cwd", text)
        self.assertIn("[mcp_servers.switchyard.tools.switchyard_up]", text)
        self.assertIn('approval_mode = "approve"', text)

    def test_mcp_smoke_json_reports_success_from_nested_project(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            nested = root / "app"
            nested.mkdir()
            self.write_config(root)

            stdout = StringIO()
            with redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["mcp", "smoke", str(root), "--nested", "app", "--name", "switchyard-smoke", "--json"])
            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(data["ok"])
        self.assertEqual(data["cwd"], str(nested))
        self.assertEqual(data["alias"]["name"], "switchyard-smoke")
        self.assertEqual(data["config_alias"]["name"], "switchyard-smoke-config")

    def test_mcp_smoke_json_failure_is_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            stdout = StringIO()
            with redirect_stdout(stdout), redirect_stderr(StringIO()):
                code = main(["mcp", "smoke", str(root), "--json"])
            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("could not find", data["error"])

    def test_list_json_returns_registered_worktrees(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)
            worktree = root / "worktrees" / "feature-demo"
            worktree.mkdir(parents=True)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["list", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(data["worktrees"][0]["branch"], "feature/demo")
        self.assertEqual(data["worktrees"][0]["path"], str(worktree))

    def test_brief_uses_registered_worktree_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worktree = root / ".worktrees" / "feature-demo"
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
            worktree.mkdir(parents=True)
            (worktree / "switchyard.toml").write_text((root / "switchyard.toml").read_text())

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                with chdir(worktree), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["brief", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(data["branch"], "feature/demo")
        self.assertEqual(Path(data["project_root"]).resolve(), root)
        self.assertEqual(data["configured_services"], ["web"])
        self.assertEqual(data["changed_files"], [])
        self.assertEqual(data["env_warnings"], ["missing link source .env.local"])

    def test_brief_text_prints_configured_services_and_env_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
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

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["brief"])

        self.assertEqual(code, 0)
        self.assertIn("configured services:", stdout.getvalue())
        self.assertIn("- web", stdout.getvalue())
        self.assertIn("env warnings:", stdout.getvalue())
        self.assertIn("missing link source .env.local", stdout.getvalue())

    def test_status_rejects_aliases_and_accepts_exact_branches(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.upsert_service(config, {"branch": "feature/a", "service": "web"})
                for alias in ("feature_a", "feature-a"):
                    with self.subTest(alias=alias):
                        error = self.run_json("status", "--branch", alias, code=1)
                        self.assertFalse(error["ok"])
                        self.assertIn("feature/a", error["error"])
                result = self.run_json("status", "--branch", "feature/a")
                self.assertEqual([row["branch"] for row in result["services"]], ["feature/a"])
                self.assertEqual(self.run_json("status", "--branch", "missing")["services"], [])

    def test_cli_and_mcp_scope_nested_and_root_queries_identically(self) -> None:
        from switchyard import mcp

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            nested = root / "app"
            nested.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "feature/a"], cwd=root, check=True)
            self.write_config(root)
            with (
                patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}),
                patch.object(mcp, "SERVER_ROOT", root),
                patch.object(mcp, "SERVER_CWD", nested),
                patch("switchyard.runtime.process_matches", return_value=True),
            ):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                branches = {"feature/a", "feature/b"}
                for pid, branch in enumerate(sorted(branches), 201):
                    registry.upsert_service(config, {
                        "branch": branch, "service": "web", "pid": pid, "process_identity": f"service-{pid}",
                    })
                cases = [
                    (nested, None, {"feature/a"}),
                    (root, None, branches),
                    (nested, "feature/b", {"feature/b"}),
                    (root, "feature/a", {"feature/a"}),
                ]
                for cwd, branch, expected in cases:
                    for action, tool in (("brief", mcp.tool_brief), ("status", mcp.tool_status)):
                        with self.subTest(cwd=cwd.name, branch=branch, action=action), chdir(cwd):
                            # MCP launches from nested, but callers can request the root explicitly.
                            args = {} if cwd == nested else {"cwd": str(root)}
                            selectors = []
                            if branch:
                                args["branch"] = branch
                                selectors = [branch] if action == "brief" else ["--branch", branch]
                            cli_data = self.run_json(action, *selectors)
                            mcp_data = tool(args)["structuredContent"]
                            for data in (cli_data, mcp_data):
                                self.assertEqual({row["branch"] for row in data["services"]}, expected)
                                self.assertTrue(all(row["status"] == "running" for row in data["services"]))
                                if action == "brief":
                                    self.assertEqual(data["branch"], branch or ("feature/a" if cwd == nested else None))

                # The root has no implicit branch filter, even if HEAD collides with a registered slug.
                subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/feature-a"], cwd=root, check=True)
                with chdir(root):
                    for action, tool in (("brief", mcp.tool_brief), ("status", mcp.tool_status)):
                        data = self.run_json(action)
                        self.assertEqual({row["branch"] for row in data["services"]}, branches)
                        self.assertEqual(data["services"], tool({"cwd": str(root)})["structuredContent"]["services"])

    def test_generic_stop_error_remains_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            self.write_config(Path.cwd())
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(Path.cwd() / "state")}):
                for action, function in (("down", "stop_services"), ("uncheckout", "stop_checkouts")):
                    with patch(f"switchyard.cli.{function}", side_effect=RuntimeError("lock unavailable")):
                        self.assertEqual(self.run_json(action, code=1), {"ok": False, "error": "lock unavailable"})

    def test_mixed_stop_failures_retain_only_retry_targets(self) -> None:
        for command, blocked in (("down", False), ("uncheckout", False), ("down", True)):
            with self.subTest(command=command, blocked=blocked), tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
                root = Path.cwd()
                self.write_config(root)
                with (
                    patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "state")}),
                    patch("switchyard.runtime.process_matches", return_value=True),
                    patch("switchyard.runtime.stop_process_group") as stop,
                ):
                    config = load_config(root / "switchyard.toml")
                    registry = Registry()
                    checkout = command == "uncheckout"
                    put = registry.upsert_checkout if checkout else registry.upsert_service
                    rows = registry.checkouts if checkout else registry.services
                    for name, pid in (("api", 101), ("web", 102)):
                        row = {"branch": "alpha", "service": name, "pid": pid, "process_identity": f"owner-{pid}"}
                        row["listen_port" if checkout else "port"] = 8000 + pid
                        put(config, row)
                    if blocked:
                        registry.upsert_checkout(
                            config, {"branch": "alpha", "service": "api", "pid": 103,
                                     "listen_port": 8000, "process_identity": "owner-103"},
                        )

                    def attempt(pid, *, identity):
                        self.assertEqual(identity, f"owner-{pid}")
                        return pid == 102

                    stop.side_effect = attempt
                    failure = self.run_json(command, "--branch", "alpha", code=1)
                    self.assertFalse(failure["ok"])
                    failed, succeeded = failure["messages"]
                    self.assertIn("alpha/api:", failed)
                    self.assertIn("; registry entry retained", failed)
                    self.assertIn("alpha/web:", succeeded)
                    self.assertEqual(failure["error"], "\n".join(failure["messages"]))
                    self.assertEqual([row["service"] for row in rows(root)], ["api"])
                    if blocked:
                        self.assertIsNotNone(registry.find_checkout(root, "api", "alpha"))
                        self.assertNotIn(101, [call.args[0] for call in stop.call_args_list])
                    # An unsuccessful retry still reports failure and leaves the target in place.
                    stdout, stderr = StringIO(), StringIO()
                    with redirect_stdout(stdout), redirect_stderr(stderr):
                        self.assertEqual(main([command, "--branch", "alpha"]), 1)
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn("api", stderr.getvalue())
                    self.assertNotIn("Traceback", stderr.getvalue())
                    self.assertEqual([row["service"] for row in rows(root)], ["api"])
                    stop.reset_mock()
                    stop.side_effect = None
                    stop.return_value = True
                    retry = self.run_json(command, "--branch", "alpha")
                    self.assertTrue(retry["ok"])
                    self.assertEqual([call.args[0] for call in stop.call_args_list], [103, 101] if blocked else [101])
                    for call in stop.call_args_list:
                        self.assertEqual(call.kwargs, {"identity": f"owner-{call.args[0]}"})
                    self.assertEqual(rows(root), [])
                    self.assertEqual(registry.checkouts(root), [])

    def test_status_uses_registered_worktree_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worktree = root / ".worktrees" / "feature-demo"
            self.write_config(root)
            worktree.mkdir(parents=True)
            (worktree / "switchyard.toml").write_text((root / "switchyard.toml").read_text())

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                log_file = registry.log_path(config, "feature/demo", "web")
                log_file.write_text("ok\n")
                registry.upsert_worktree(config, "feature/demo", worktree)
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
                registry.upsert_service(
                    config,
                    {
                        "project": config.name,
                        "branch": "other/branch",
                        "service": "web",
                        "pid": 456,
                        "command": "python -m http.server",
                        "port": 41001,
                        "url": "http://web.other-branch.demo.localhost:7331",
                        "log_file": str(log_file),
                    },
                )
                with chdir(worktree), redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["status", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual([record["branch"] for record in data["services"]], ["feature/demo"])

    def test_runtime_action_commands_can_return_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with patch("switchyard.cli.start_services", return_value=["started web"]) as start:
                    stdout = StringIO()
                    with redirect_stdout(stdout), redirect_stderr(StringIO()):
                        code = main(["up", "--profile", "shared", "--json"])
                    up_data = json.loads(stdout.getvalue())

                with patch("switchyard.cli.stop_services", return_value=["stopped web"]) as stop:
                    stdout = StringIO()
                    with redirect_stdout(stdout), redirect_stderr(StringIO()):
                        code_down = main(["down", "--branch", "feature/demo", "web", "--json"])
                    down_data = json.loads(stdout.getvalue())

                with patch("switchyard.cli.start_checkouts", return_value=["checked out web"]) as checkout:
                    stdout = StringIO()
                    with redirect_stdout(stdout), redirect_stderr(StringIO()):
                        code_checkout = main(["checkout", "feature/demo", "web", "--json"])
                    checkout_data = json.loads(stdout.getvalue())

                with patch("switchyard.cli.stop_checkouts", return_value=["unchecked web"]) as uncheckout:
                    stdout = StringIO()
                    with redirect_stdout(stdout), redirect_stderr(StringIO()):
                        code_uncheckout = main(["uncheckout", "--branch", "feature/demo", "web", "--json"])
                    uncheckout_data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(up_data["ok"])
        self.assertEqual(up_data["action"], "up")
        self.assertEqual(up_data["branch"], "current")
        self.assertEqual(up_data["worktree"], str(root))
        self.assertEqual(up_data["profile"], "shared")
        self.assertEqual(up_data["services"], ["web"])
        self.assertEqual(up_data["messages"], ["started web"])
        start.assert_called_once()
        self.assertEqual(start.call_args.args[4], ["web"])
        self.assertEqual(start.call_args.args[5], {"POSTGRES_PORT": "5432"})

        self.assertEqual(code_down, 0)
        self.assertEqual(
            down_data,
            {
                "ok": True,
                "action": "down",
                "branch": "feature/demo",
                "scope": "branch",
                "services": ["web"],
                "messages": ["stopped web"],
            },
        )
        self.assertEqual(stop.call_args.args[3], ["web"])

        self.assertEqual(code_checkout, 0)
        self.assertEqual(
            checkout_data,
            {
                "ok": True,
                "action": "checkout",
                "branch": "feature/demo",
                "scope": "branch",
                "services": ["web"],
                "messages": ["checked out web"],
            },
        )
        self.assertEqual(checkout.call_args.args[3], ["web"])

        self.assertEqual(code_uncheckout, 0)
        self.assertEqual(
            uncheckout_data,
            {
                "ok": True,
                "action": "uncheckout",
                "branch": "feature/demo",
                "scope": "branch",
                "services": ["web"],
                "messages": ["unchecked web"],
            },
        )
        self.assertEqual(uncheckout.call_args.args[3], ["web"])

    def test_stop_actions_use_registered_worktree_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            worktree = root / ".worktrees" / "feature-demo"
            self.write_config(root)
            worktree.mkdir(parents=True)
            (worktree / "switchyard.toml").write_text((root / "switchyard.toml").read_text())

            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                registry.upsert_worktree(config, "feature/demo", worktree)
                with chdir(worktree):
                    with patch("switchyard.cli.stop_services", return_value=["stopped web"]) as stop:
                        stdout = StringIO()
                        with redirect_stdout(stdout), redirect_stderr(StringIO()):
                            code_down = main(["down", "web", "--json"])
                        down_data = json.loads(stdout.getvalue())
                    with patch("switchyard.cli.stop_checkouts", return_value=["unchecked web"]) as uncheckout:
                        stdout = StringIO()
                        with redirect_stdout(stdout), redirect_stderr(StringIO()):
                            code_uncheckout = main(["uncheckout", "web", "--json"])
                        uncheckout_data = json.loads(stdout.getvalue())

        self.assertEqual(code_down, 0)
        self.assertEqual(down_data["branch"], "feature/demo")
        self.assertEqual(down_data["scope"], "branch")
        self.assertEqual(stop.call_args.args[2], "feature/demo")
        self.assertEqual(stop.call_args.args[3], ["web"])
        self.assertEqual(code_uncheckout, 0)
        self.assertEqual(uncheckout_data["branch"], "feature/demo")
        self.assertEqual(uncheckout_data["scope"], "branch")
        self.assertEqual(uncheckout.call_args.args[2], "feature/demo")
        self.assertEqual(uncheckout.call_args.args[3], ["web"])

    def test_action_json_failure_stays_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with patch("switchyard.cli.stop_services", side_effect=RuntimeError("boom")):
                    with redirect_stdout(stdout), redirect_stderr(StringIO()):
                        code = main(["down", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertEqual(data, {"ok": False, "error": "boom"})

    def test_logs_json_returns_structured_tail(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                registry.ensure_project(config)
                log_file = registry.log_path(config, "feature/demo", "web")
                log_file.write_text("one\ntwo\nthree\n")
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
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["logs", "web", "--branch", "feature/demo", "-n", "2", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(data["lines"], 2)
        self.assertEqual(data["logs"][0]["service"], "web")
        self.assertEqual(data["logs"][0]["branch"], "feature/demo")
        self.assertEqual(data["logs"][0]["lines"], ["two", "three"])

    def test_logs_json_rejects_tampered_log_path_outside_registry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)
            outside_log = root / "web.log"
            outside_log.write_text("secret\n")

            stdout = StringIO()
            stderr = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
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
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(["logs", "web", "--branch", "feature/demo", "-n", "2", "--json"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertIn("refusing to read log outside Switchyard log directory", data["error"])

    def test_logs_json_rejects_follow(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)

            stdout = StringIO()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(root):
                with redirect_stdout(stdout), redirect_stderr(StringIO()):
                    code = main(["logs", "--json", "--follow"])

            data = json.loads(stdout.getvalue())

        self.assertEqual(code, 1)
        self.assertFalse(data["ok"])
        self.assertIn("--follow", data["error"])

    def test_skill_text_is_bundled(self) -> None:
        text = skill_text()

        self.assertIn("name: switchyard", text)
        self.assertIn("switchyard_brief", text)

    def test_skill_install_refuses_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            existing = target / "switchyard"
            existing.mkdir()
            (existing / "SKILL.md").write_text("user copy")

            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                code = main(["skill", "install", "--target", str(target)])

            self.assertEqual(code, 1)
            self.assertEqual((existing / "SKILL.md").read_text(), "user copy")

    def test_skill_install_writes_skill_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)

            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                code = main(["skill", "install", "--target", str(target)])

            self.assertEqual(code, 0)
            self.assertIn("switchyard_brief", (target / "switchyard" / "SKILL.md").read_text())
            self.assertTrue((target / "switchyard" / "agents" / "openai.yaml").exists())

    def test_skill_install_force_replaces_existing_skill(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            existing = target / "switchyard"
            existing.mkdir()
            (existing / "SKILL.md").write_text("stale copy")

            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                code = main(["skill", "install", "--target", str(target), "--force"])

            self.assertEqual(code, 0)
            self.assertIn("switchyard_brief", (existing / "SKILL.md").read_text())

    def test_skill_install_force_keeps_existing_skill_if_copy_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            existing = target / "switchyard"
            existing.mkdir()
            (existing / "SKILL.md").write_text("user copy")

            with patch("switchyard.cli.copy_resource_tree", side_effect=RuntimeError("boom")):
                with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                    code = main(["skill", "install", "--target", str(target), "--force"])

            self.assertEqual(code, 1)
            self.assertEqual((existing / "SKILL.md").read_text(), "user copy")

    def run_json(self, *args: str, code: int = 0) -> dict:
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = main([*args, "--json"])
        self.assertEqual(result, code, stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        return json.loads(stdout.getvalue())

    def test_init_preserves_ignore_and_previews_unsafe_destinations(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            state = root / ".switchyard"
            state.write_text("edited")
            self.assertTrue(self.run_json("init", "--dry-run")["would_fail"])
            self.assertIn("local state directory", self.run_json("init", code=1)["error"])
            config = root / "switchyard.toml"
            self.assertFalse(config.exists())
            state.unlink()
            self.run_json("init")
            ignore = state / ".gitignore"
            ignore.write_text("custom")
            self.run_json("init", "--force")
            config.unlink()
            config.symlink_to(ignore)
            self.assertIn("regular config", self.run_json("init", "--force", code=1)["error"])
            self.assertEqual(ignore.read_text(), "custom")

    def test_nested_up_uses_root_or_requested_worktree_and_preserves_profile_env(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            self.write_config(root)
            nested = root / "app"
            nested.mkdir()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}), chdir(nested):
                with patch("switchyard.cli.start_services", return_value=[]) as start:
                    error = self.run_json("up", "missing", code=1)
                    self.assertIn("switchyard create missing", error["error"])
                    start.assert_not_called()
                    self.run_json("up", "--profile", "shared")
                    self.assertEqual(start.call_args.args[3], root)
                    worktree = root / "worktree"
                    worktree.mkdir()
                    config = load_config(root / "switchyard.toml")
                    fallback = Registry().default_worktree_path(config, "plain")
                    fallback.mkdir(parents=True)
                    self.assertEqual(self.run_json("up", "plain")["worktree"], str(fallback))
                    Registry().upsert_worktree(config, "feature/demo", worktree)
                    self.run_json("up", "feature/demo", "api", "--profile", "shared")
                    self.assertEqual(start.call_args.args[3:], (worktree, ["api"], {"POSTGRES_PORT": "5432"}))
                    child = worktree / "app"
                    child.mkdir()
                    with chdir(child):
                        start.reset_mock()
                        self.assertIn("switchyard create missing", self.run_json("up", "missing", code=1)["error"])
                        start.assert_not_called()
                        self.run_json("up")
                        self.assertEqual(start.call_args.args[2:4], ("feature/demo", worktree))
                        self.write_config(worktree)
                        config.path.unlink()
                        self.assertIn("parent project", self.run_json("doctor", code=1)["error"])

    def test_create_refuses_occupied_paths_without_modifying_them(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                self.run_json("init")
                folder = root / "occupied"
                folder.mkdir()
                note = folder / "notes"
                note.write_text("edited")
                for path in (note, folder):
                    error = self.run_json("create", "demo", "--path", str(path), code=1)
                    self.assertIn("empty directory", error["error"])
                    self.assertEqual(note.read_text(), "edited")

    def test_create_preflights_sources_and_branch_collisions_before_git(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                self.run_json("init")
                (root / ".env").symlink_to(root.parent / "missing")
                with patch("switchyard.gittools.create_worktree") as create:
                    self.assertIn("source escapes", self.run_json("doctor", code=1)["error"])
                    self.assertIn("source escapes", self.run_json("create", "feature/demo", code=1)["error"])
                    create.assert_not_called()
                    (root / ".env").unlink()
                    (root / ".env").write_text("local")
                    tree = root / "worktree"
                    self.run_json("create", "feature/demo", "--path", str(tree))
                    self.assertEqual((tree / ".env").read_text(), "local")
                    self.assertIn("collide", self.run_json("create", "feature-demo", code=1)["error"])
                    create.assert_called_once()

    def test_implicit_launch_tracks_containing_checkout(self):
        from switchyard import mcp

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            repo = base / "repo"
            app = repo / "app"
            app.mkdir(parents=True)
            self.write_config(app)
            self.write_config(repo)
            self.enterContext(patch.dict(os.environ, {"SWITCHYARD_HOME": str(base / "state")}))

            def git(*args):
                return subprocess.run(
                    ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.com", *args],
                    cwd=repo, capture_output=True, text=True, check=True,
                ).stdout.strip()

            def reached(argv, log, env, cwd):
                log.close()
                raise RuntimeError("reached service spawn")

            def check(root, change=None, *, registered=False):
                for interface in ("cli", "mcp"):
                    with self.subTest(root=root.name, interface=interface, change=change), chdir(root):
                        if change:
                            git("-C", str(root), "switch", *change[0])

                        def wait(config, registry):
                            if change:
                                git("-C", str(root), "switch", *change[1])
                            return "ok"

                        with (
                            patch("switchyard.runtime.ensure_proxy", side_effect=wait) as proxy,
                            patch("switchyard.runtime._launch", side_effect=reached) as launch,
                        ):
                            if interface == "cli":
                                error = self.run_json("up", code=1)["error"]
                            else:
                                with self.assertRaises(RuntimeError) as raised:
                                    mcp.tool_up({})
                                error = str(raised.exception)
                            proxy.assert_called_once()
                            if change:
                                launch.assert_not_called()
                                self.assertIn("not on branch" if registered else "changed", error)
                            else:
                                self.assertEqual(error, "reached service spawn")
                                self.assertEqual(launch.call_args.args[3], root)

            check(app)  # No Git metadata.
            git("init", "-b", "main")
            git("commit", "--allow-empty", "-m", "one")
            first = git("rev-parse", "HEAD")
            git("branch", "other")
            git("commit", "--allow-empty", "-m", "two")
            second = git("rev-parse", "HEAD")
            check(app)
            check(app, (["main"], ["other"]))
            git("switch", "--detach", first)
            check(repo)
            check(app)
            check(repo, (["--detach", first], ["--detach", second]))
            check(repo, (["--detach", first], ["other"]))

            tree = base / "registered"
            git("worktree", "add", "-b", "registered", str(tree))
            self.write_config(tree)
            Registry().upsert_worktree(load_config(repo / "switchyard.toml"), "registered", tree)
            with patch.object(mcp, "SERVER_ROOT", repo), patch.object(mcp, "SERVER_CWD", tree):
                check(tree)
                check(tree, (["registered"], ["--detach", first]), registered=True)

    def test_git_starts_verify_checkout_root_repository_and_branch(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd() / "repo"
            root.mkdir()
            with chdir(root), patch.dict(os.environ, {"SWITCHYARD_HOME": str(root.parent / "state")}):
                subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
                self.write_config(root)
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                nested = root / "app"
                nested.mkdir()
                foreign = registry.default_worktree_path(config, "foreign")
                foreign.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", "-b", "foreign"], cwd=foreign, check=True)
                plain = registry.default_worktree_path(config, "plain")
                plain.mkdir()
                valid = registry.default_worktree_path(config, "alpha")
                subprocess.run(
                    ["git", "worktree", "add", "--orphan", "-b", "alpha", str(valid)], capture_output=True, check=True,
                )
                with patch("switchyard.cli.start_services", return_value=[]) as start, chdir(nested):
                    for branch in ("missing", "foreign", "plain"):
                        with self.subTest(branch=branch):
                            self.assertIn("worktree", self.run_json("up", branch, code=1)["error"])
                    registry.upsert_worktree(config, "main", nested)
                    self.assertIn("not a worktree", self.run_json("up", "main", code=1)["error"])
                    start.assert_not_called()
                    self.assertEqual(self.run_json("up", "alpha")["worktree"], str(valid))
                    (plain / ".git").write_bytes((valid / ".git").read_bytes())
                    registry.upsert_worktree(config, "alpha", plain)
                    self.assertIn("Git does not list", self.run_json("up", "alpha", code=1)["error"])
                    start.assert_called_once()
                    registry.upsert_worktree(config, "alpha", valid)
                    self.assertEqual(self.run_json("up", "alpha")["branch"], "alpha")
                    subprocess.run(["git", "switch", "--orphan", "beta"], cwd=valid, check=True, capture_output=True)
                    start.reset_mock()
                    self.assertIn("not on branch alpha", self.run_json("up", "alpha", code=1)["error"])
                    with chdir(valid):
                        self.assertIn("not on branch alpha", self.run_json("up", code=1)["error"])
                    start.assert_not_called()

    def test_collision_never_dispatches_or_creates_a_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                tree = root / "tree"
                tree.mkdir()
                Registry().upsert_worktree(config, "feature/a", tree)
                for alias in ("feature_a", "feature-a"):
                    for command, target, args in (
                        ("up", "cli.start_services", [alias]),
                        ("create", "gittools.create_worktree", [alias]),
                        ("down", "cli.stop_services", ["--branch", alias]),
                        ("checkout", "cli.start_checkouts", [alias]),
                        ("uncheckout", "cli.stop_checkouts", ["--branch", alias]),
                    ):
                        with self.subTest(command=command, alias=alias), patch(f"switchyard.{target}") as dispatch:
                            self.assertIn("feature/a", self.run_json(command, *args, code=1)["error"])
                            dispatch.assert_not_called()
                with patch("switchyard.cli.stop_services", return_value=[]) as stop:
                    self.run_json("down", "--branch", "feature/a")
                    self.assertEqual(stop.call_args.args[2], "feature/a")

    def test_real_create_retries_after_preflight_and_registers_on_sync_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd() / "repo"
            root.mkdir()
            with chdir(root), patch.dict(os.environ, {"SWITCHYARD_HOME": str(root.parent / "state")}):
                subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
                self.run_json("init")
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                path = registry.default_worktree_path(config, "alpha")
                source = root / ".env"
                source.symlink_to(root.parent / "outside")
                self.assertIn("source escapes", self.run_json("create", "alpha", code=1)["error"])
                self.assertFalse(path.exists())
                source.unlink()
                source.write_text("fixture")
                self.assertEqual(self.run_json("create", "alpha")["worktree"], str(path))
                self.assertEqual((path / ".env").read_text(), "fixture")
                with patch("switchyard.gittools.sync_env_files", side_effect=OSError("copy unavailable")):
                    failure = self.run_json("create", "beta", code=1)
                created = Path(registry.get_worktree(root, "beta")["path"])
                self.assertTrue((created / ".git").is_file())
                self.assertIn(str(created), failure["error"])
                self.assertIn("env sync failed", failure["error"])
                self.assertEqual(len(self.run_json("list")["worktrees"]), 2)

    def test_blank_service_does_not_dispatch(self):
        with patch("switchyard.cli.load_project_config", side_effect=AssertionError("dispatched")) as load:
            for command in ("up", "down", "checkout", "uncheckout", "where", "open", "logs"):
                for blank in ("", "  "):
                    with self.subTest(command=command, blank=blank), redirect_stderr(StringIO()) as stderr:
                        args = [command, "one"] if command in ("up", "checkout") else [command]
                        self.assertEqual(main([*args, blank]), 2)
                        self.assertIn("service must not be blank", stderr.getvalue())
            load.assert_not_called()

    def test_blank_targets_never_broaden_scope_but_omission_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                self.run_json("init")
                for action, function in (("down", "stop_services"), ("uncheckout", "stop_checkouts")):
                    with patch(f"switchyard.cli.{function}", return_value=[]) as stop:
                        for blank in ("", "  "):
                            data = self.run_json(action, "--branch", blank, code=2)
                            self.assertIn("branch must not be blank", data["error"])
                        stop.assert_not_called()
                        self.assertEqual(self.run_json(action)["scope"], "all")
                        self.assertIsNone(stop.call_args.args[2])
                with patch("switchyard.cli.serve_mcp") as serve:
                    with redirect_stderr(StringIO()):
                        self.assertEqual(main(["mcp", "--project", ""]), 2)
                    serve.assert_not_called()
                    self.assertIn("project must not be blank", self.run_json("mcp", "--project", " ", "config", code=2)["error"])
                with patch("switchyard.cli.start_services") as start:
                    self.run_json("up", "", code=2)
                    self.run_json("up", "--profile", " ", code=2)
                    self.assertIn("omit --profile", self.run_json("up", "--profile", "shared", code=1)["error"])
                    start.assert_not_called()

    def test_where_and_open_verify_owner_each_time_and_retain_legacy_rows(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                config = load_config(root / "switchyard.toml")
                registry = Registry()
                row = dict(branch="alpha", service="web", pid=42, command="demo", port=41000,
                           url="http://web.alpha.demo.localhost:7331", log_file="web.log")
                with (
                    patch("switchyard.utils.pid_running", return_value=True),
                    patch("switchyard.utils.process_identity", return_value="current") as identity,
                    patch("switchyard.cli.webbrowser.open") as browser,
                    redirect_stderr(StringIO()),
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(main(["open", "web", "alpha"]), 1)
                    for fields in ({}, {"process_identity": "previous"}):
                        record = {**row, **fields}
                        registry.upsert_service(config, record)
                        self.assertIn("cannot verify", self.run_json("where", "web", "alpha", code=1)["error"])
                        self.assertEqual(main(["open", "web", "alpha"]), 1)
                        self.assertEqual(registry.find_service(root, "web", "alpha"), record)
                    browser.assert_not_called()
                    verified = dict(row, process_identity="current")
                    registry.upsert_service(config, verified)
                    self.assertEqual(self.run_json("where", "web", "alpha"), verified)
                    self.assertEqual(main(["open", "web", "alpha"]), 0)
                    browser.assert_called_once_with(row["url"])
                    identity.return_value = "reused"
                    self.assertEqual(main(["open", "web", "alpha"]), 1)
                    browser.assert_called_once()

    def test_where_exposes_only_verified_checkout_addresses(self) -> None:
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                registry = Registry()
                config = load_config(root / "switchyard.toml")
                keys = {"branch": "feature/demo", "service": "web"}
                service = dict(
                    keys, pid=10, process_identity="service-10", port=41000, desired_port=8000, backend_host="127.0.0.1",
                    url="http://web.demo.localhost:7331", log_file="web.log",
                )
                mapping = dict(listen_host="127.0.0.1", listen_port=8000, target_host="127.0.0.1", target_port=41000)
                checkout = dict(keys, pid=20, process_identity="checkout-20", **mapping)
                registry.upsert_service(config, dict(service, checkout={"stale": True}))
                args = ("where", "web", "feature/demo")
                with patch("switchyard.runtime.process_matches", return_value=True):
                    self.assertEqual(self.run_json(*args), service)
                cases = [(10, {}), (20, {}), (0, {"target_port": 41001}), (0, {"target_host": "localhost"}), (0, {})]
                for invalid_pid, changes in cases:
                    with self.subTest(invalid_pid=invalid_pid, changes=changes):
                        registry.upsert_checkout(config, {**checkout, **changes})
                        with patch("switchyard.runtime.process_matches", side_effect=lambda row: row["pid"] != invalid_pid) as matches:
                            result = self.run_json(*args, code=1 if invalid_pid == 10 else 0)
                        self.assertLessEqual(matches.call_count, 2)
                        if invalid_pid == 10:
                            self.assertIn("cannot verify", result["error"])
                            matches.assert_called_once()
                        else:
                            expected = service if invalid_pid or changes else dict(service, checkout=mapping)
                            self.assertEqual(result, expected)
                stdout = StringIO()
                with patch("switchyard.runtime.process_matches", return_value=True), redirect_stdout(stdout):
                    self.assertEqual(main(list(args)), 0)
                self.assertIn("checkout: 127.0.0.1:8000 -> 127.0.0.1:41000", stdout.getvalue())

    def test_log_parse_and_read_failures_are_json(self) -> None:
        self.assertIn("--lines", self.run_json("logs", "-n", "bad", code=2)["error"])
        with tempfile.TemporaryDirectory() as temp, chdir(Path(temp)):
            root = Path.cwd()
            self.write_config(root)
            with patch.dict(os.environ, {"SWITCHYARD_HOME": str(root / "home")}):
                registry = Registry()
                config = load_config(root / "switchyard.toml")
                path = registry.log_path(config, "feature/demo", "web")
                registry.upsert_service(config, {
                    "branch": "feature/demo", "service": "web", "log_file": str(path),
                })
                path.mkdir()
                self.assertFalse(self.run_json("logs", "web", "--branch", "feature/demo", code=1)["ok"])


if __name__ == "__main__":
    unittest.main()
