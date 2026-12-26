from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import stat

from switchyard.config import EnvConfig, PortsConfig, ProjectConfig, ProxyConfig, ServiceConfig
from switchyard.registry import Registry
from switchyard.utils import private_append_binary


def project_config(root: Path) -> ProjectConfig:
    return ProjectConfig(
        name="Demo",
        root=root,
        path=root / "switchyard.toml",
        worktree_root=None,
        env=EnvConfig(),
        proxy=ProxyConfig(),
        ports=PortsConfig(),
        services={"web": ServiceConfig(name="web", command="python -m http.server {port}", port=8000)},
    )


class RegistryTests(unittest.TestCase):
    def test_records_worktrees_and_routes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            root = Path(temp) / "repo"
            root.mkdir()
            registry = Registry(home)
            config = project_config(root)

            registry.ensure_project(config)
            registry.upsert_worktree(config, "feature/login", Path(temp) / "wt")
            registry.upsert_service(
                config,
                {
                    "branch": "feature/login",
                    "service": "web",
                    "hostname": "web.feature-login.demo.localhost",
                    "url": "http://web.feature-login.demo.localhost:7331",
                    "port": 42123,
                    "pid": 123,
                    "process_identity": "synthetic start",
                },
            )

            self.assertEqual(registry.get_worktree(root, "feature/login")["branch"], "feature/login")
            with patch("switchyard.registry.process_matches", return_value=True):
                route = registry.find_route("web.feature-login.demo.localhost:7331")
                self.assertEqual(route["port"], 42123)
                self.assertEqual((route["pid"], route["process_identity"]), (123, "synthetic start"))

    def test_routes_select_only_unique_live_matches_on_actual_listener(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Registry(Path(temp) / "home")
            host = "web.main.demo.localhost"

            def register(key, url, port):
                record = dict(branch="main", service="web", hostname=host, port=port, url=url, pid=0)
                registry.upsert_service(project_config(Path(temp) / key), record)
                return record

            one = register("one", f"http://{host}:7331", 41001)
            two = register("two", f"http://{host}:7332", 41002)
            with patch("switchyard.registry.process_matches", return_value=True) as verify:
                self.assertEqual(registry.find_route(host.upper() + ".:7332", 7331), one)
                verify.assert_called_once_with(one)
                self.assertEqual(registry.find_route(host, 7332), two)
                self.assertIsNone(registry.find_route(host, 7333))
                self.assertIsNone(registry.find_route(host))
                self.assertIsNone(registry.find_route(host + ":7332"))
                duplicate = register("duplicate", one["url"], 41003)
                self.assertIsNone(registry.find_route(host, 7331))
                self.assertEqual(registry.find_route(host, 7332), two)
                verify.side_effect = lambda record: record != duplicate
                self.assertEqual(registry.find_route(host, 7331), one)

    def test_route_defaults_and_invalid_candidates(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Registry(Path(temp) / "home")
            host = "web.main.demo.localhost"
            urls = [
                f"http://{host}", f"https://{host}", f"http://{host}:bad",
                f"http://{host}:65536", f"http://{host}:0", f"http://{host}:",
                f"ftp://{host}", "http://[", "http://other", f"http://user@{host}", "",
            ]
            for index, url in enumerate(urls):
                registry.upsert_service(project_config(Path(temp) / str(index)), dict(
                    branch="main", service="web", hostname=host, port=41000 + index, url=url, pid=0,
                ))
            with patch("switchyard.registry.process_matches", return_value=True) as verify:
                self.assertEqual(registry.find_route(host, 80)["port"], 41000)
                self.assertEqual(registry.find_route(host, 443)["port"], 41001)
                self.assertEqual(verify.call_count, 2)
                self.assertIsNone(registry.find_route(host, 7331))
                self.assertIsNone(registry.find_route(host))
            self.assertIsNone(registry.find_route(host, 80))

    def test_failed_write_preserves_state_and_removes_partial_file(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Registry(Path(temp) / "home")
            registry.ensure_project(project_config(Path(temp)))
            before = registry.path.read_bytes()
            with self.assertRaises(TypeError):
                registry.write({"invalid": object()})
            self.assertEqual(registry.path.read_bytes(), before)
            self.assertEqual(list(registry.home.glob("state.*.json")), [])

    def test_dead_service_cannot_route_to_reassigned_port(self):
        with tempfile.TemporaryDirectory() as temp:
            registry = Registry(Path(temp) / "home")
            registry.upsert_service(project_config(Path(temp)), {
                "branch": "one", "service": "web", "hostname": "web.one.demo.localhost",
                "url": "http://web.one.demo.localhost:7331", "port": 41000, "command": "dev", "pid": 0,
            })
            self.assertIsNone(registry.find_route("web.one.demo.localhost"))
            self.assertEqual(len(registry.services()), 1)

    def test_rejects_branch_slug_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            root = Path(temp) / "repo"
            root.mkdir()
            registry = Registry(home)
            config = project_config(root)

            registry.ensure_project(config)
            registry.upsert_worktree(config, "feature/login", Path(temp) / "one")

            with self.assertRaises(ValueError):
                registry.upsert_worktree(config, "feature-login", Path(temp) / "two")

    def test_default_paths_include_project_hash(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            root_one = Path(temp) / "one"
            root_two = Path(temp) / "two"
            root_one.mkdir()
            root_two.mkdir()
            registry = Registry(home)

            one = project_config(root_one)
            two = project_config(root_two)

            self.assertNotEqual(
                registry.default_worktree_path(one, "feature/demo").parent,
                registry.default_worktree_path(two, "feature/demo").parent,
            )

    def test_state_and_log_paths_are_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            root = Path(temp) / "repo"
            root.mkdir()
            registry = Registry(home)
            config = project_config(root)

            registry.ensure_project(config)
            log_path = registry.log_path(config, "feature/demo", "web")
            with private_append_binary(log_path) as handle:
                handle.write(b"ok\n")

            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((home / "logs").stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((home / "worktrees").stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((home / "locks").stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(registry.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
