from __future__ import annotations

import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import BaseRequestHandler
from types import SimpleNamespace
from unittest.mock import patch

from switchyard import runtime
from switchyard.config import EnvConfig, PortsConfig, ProjectConfig, ProxyConfig, ServiceConfig
from switchyard.registry import Registry
from switchyard.runtime import (
    brief_for, checkout_matches, ensure_proxy, hydrate_status, service_hostname, service_url,
    start_checkouts, start_services, stop_checkouts, stop_proxy, stop_services,
)
from switchyard.utils import command_argv, pid_running, process_matches, render_command, slugify, stop_process_group


@contextmanager
def mock_launch():
    with (
        patch("switchyard.runtime.subprocess", wraps=subprocess) as module,
        patch("switchyard.runtime.track_child"),
        patch("switchyard.runtime.process_identity", return_value="mock"),
    ):
        yield module.Popen


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = Registry(self.root / "home")
        with socket.socket() as first, socket.socket() as second:
            first.bind(("127.0.0.1", 0))
            second.bind(("127.0.0.1", 0))
            preferred, fallback = first.getsockname()[1], second.getsockname()[1]
        self.config = ProjectConfig(
            "demo", self.root, self.root / "switchyard.toml", None, EnvConfig(),
            ProxyConfig(), PortsConfig(fallback, fallback),
            {"web": ServiceConfig("web", f'"{sys.executable}" -c "import time; time.sleep(30)"', preferred)},
        )
        self.proxy = self.enterContext(patch("switchyard.runtime.ensure_proxy", return_value="ok"))
        self.addCleanup(stop_services, self.config, self.registry)

    def test_setup_failure_reaps_direct_child(self):
        for step in ("track_child", "process_identity"):
            with self.subTest(step=step):
                children = []
                popen = subprocess.Popen

                def spawn(*args, **kwargs):
                    child = popen(*args, **kwargs)
                    children.append(child)
                    return child

                error = OSError("setup failed")
                try:
                    with (
                        patch("switchyard.runtime.subprocess.Popen", side_effect=spawn),
                        patch.object(runtime, step, side_effect=error),
                        patch("switchyard.utils.os.killpg", wraps=os.killpg) as killpg,
                        self.assertRaises(Exception) as raised,
                    ):
                        with runtime._launch([sys.executable, "-c", "import time; time.sleep(30)"],
                                             (self.root / "log").open("wb"), os.environ.copy()):
                            self.fail("published without identity")
                    self.assertIsNotNone(children[0].returncode)
                    self.assertIs(raised.exception, error)
                    self.assertFalse(pid_running(children[0].pid))
                    self.assertFalse(any(call.args[1] for call in killpg.call_args_list))
                finally:
                    for child in children:
                        if child.poll() is None:
                            child.kill()
                        child.wait(timeout=5)

    def test_recheck_git_after_proxy_wait(self):
        root = self.root.resolve()
        subprocess.run(["git", "init", "-q", "-b", "one"], cwd=root, check=True)

        def switch(config, registry):
            subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/two"], cwd=root, check=True)
            return "ok"

        self.proxy.side_effect = switch
        with patch.object(runtime, "_launch", side_effect=AssertionError("unrelated launch")) as launch:
            with self.assertRaisesRegex(RuntimeError, "not on branch one"):
                start_services(replace(self.config, root=root), self.registry, "one", root)
            launch.assert_not_called()
        self.assertFalse(self.registry.services())

    def test_blank_services_rejected_before_runtime_dispatch(self):
        for action in (start_services, stop_services, start_checkouts, stop_checkouts):
            for blank in ("", "  "):
                with self.subTest(action=action, blank=blank), self.assertRaisesRegex(ValueError, "service must not be blank"):
                    args = [self.root] if action is start_services else []
                    action(self.config, self.registry, "one", *args, selected=[blank])
        self.proxy.assert_not_called()

    def test_idle_mcp_children_can_be_stopped_and_restarted_from_cli(self):
        preferred = self.config.services["web"].port
        fallback = self.config.ports.start
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            proxy_port = probe.getsockname()[1]
        cfg = replace(self.config, proxy=ProxyConfig(port=proxy_port))
        self.addCleanup(stop_proxy, cfg, self.registry)
        (self.root / "probe").write_text("ready")
        (self.root / "switchyard.toml").write_text(
            f'[project]\nname="demo"\n[proxy]\nport={proxy_port}\n'
            f'[ports]\nstart={fallback}\nend={fallback}\n'
            f'[services.web]\nport={preferred}\n'
            f'command=\'"{sys.executable}" -m http.server {{port}} --bind 127.0.0.1\'\n'
        )
        env = dict(PATH=os.environ["PATH"], HOME=str(self.root), SWITCHYARD_HOME=str(self.registry.home),
                   PYTHONPATH=str(Path(runtime.__file__).resolve().parents[1]), PYTHONDONTWRITEBYTECODE="1")
        command = [sys.executable, "-m", "switchyard"]
        mcp = subprocess.Popen([*command, "mcp"], cwd=self.root, env=env, text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)

        def call(name, **arguments):
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}
            mcp.stdin.write(json.dumps(request) + "\n")
            mcp.stdin.flush()
            self.assertTrue(select.select([mcp.stdout], [], [], 8)[0])
            reply = json.loads(mcp.stdout.readline())
            self.assertFalse(reply["result"].get("isError"), reply)
            return reply["result"]["structuredContent"]

        def cli(*args):
            result = subprocess.run([*command, *args], cwd=self.root, env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(mcp.poll())
            return result.stdout

        def ready(port):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                conn = HTTPConnection("127.0.0.1", port, timeout=1)
                try:
                    conn.request("GET", "/probe")
                    if conn.getresponse().read() == b"ready":
                        return
                except ConnectionRefusedError:
                    pass
                finally:
                    conn.close()
                time.sleep(0.02)
            self.fail(f"no HTTP response on {port}")

        def exited(record, port):
            self.assertFalse(pid_running(record["pid"]), record)
            self.assertNotIn(port, self.registry.reserved_ports())
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))

        try:
            branch = call("switchyard_up")["branch"]
            original, = self.registry.services()
            proxy = self.registry.get_proxy(proxy_port)
            ready(preferred)
            result = cli("down", "--branch", branch)
            self.assertEqual(self.registry.services(), [], result)
            exited(original, preferred)

            cli("up")
            retry, = self.registry.services()
            self.assertNotEqual(original["pid"], retry["pid"])
            ready(preferred)
            cli("down", "--branch", branch)
            exited(retry, preferred)

            with socket.socket() as occupied:
                occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                occupied.bind(("127.0.0.1", preferred))
                occupied.listen()
                call("switchyard_up")
            backend, = self.registry.services()
            ready(fallback)
            call("switchyard_checkout", branch=branch)
            checkout, = self.registry.checkouts(self.root)
            ready(preferred)
            cli("uncheckout", "--branch", branch)
            self.assertFalse(self.registry.checkouts(self.root))
            exited(checkout, preferred)
            ready(fallback)
            cli("down", "--branch", branch)
            exited(backend, fallback)
            cli("proxy", "stop")
            exited(proxy, proxy_port)
            self.assertFalse(self.registry.get_proxy(proxy_port))
            self.assertFalse(self.registry.services())
            self.assertIsNone(mcp.poll())
        finally:
            mcp.stdin.close()
            try:
                mcp.wait(timeout=5)
            finally:
                mcp.stdout.close()

    def test_sigint_inside_spawn_is_deferred_until_registration(self):
        launcher = """
import os, signal, subprocess, sys
from pathlib import Path
from unittest.mock import patch
from switchyard.runtime import _launch
from switchyard.utils import private_write_binary
from switchyard.registry import Registry
root = Path(sys.argv[1])
registry = Registry(root / "home")
original = subprocess.Popen
children = []
def interrupt(*args, **kwargs):
    child = original(*args, **kwargs)
    if kwargs.get("start_new_session"):
        children.append(child)
        signal.raise_signal(signal.SIGINT)
    return child
try:
    with patch("switchyard.runtime.subprocess.Popen", side_effect=interrupt):
        with _launch([sys.executable, "-c", "import time; time.sleep(30)"],
                     private_write_binary(root / "launch.log"), {}) as child:
            registry.set_proxy(1, child)
except KeyboardInterrupt:
    print("interrupted", flush=True)
finally:
    for process in children:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=3)
"""
        result = subprocess.run([sys.executable, "-c", launcher, str(self.root)], capture_output=True,
                                text=True, timeout=8, check=True)
        self.assertEqual(result.stdout.strip(), "interrupted")
        self.assertIsNotNone(self.registry.get_proxy(1))
        self.assertFalse(pid_running(self.registry.get_proxy(1)["pid"]))

    def test_wrapper_exits_before_capture_reports_surviving_group(self):
        worker = """
import os, time
from pathlib import Path
Path("worker").write_text(str(os.getpid()))
for _ in range(500):
    if Path("release").exists():
        break
    time.sleep(.02)
"""
        (self.root / "wrap.py").write_text(
            f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{worker!r}])"
        )
        config = replace(self.config, services={"web": ServiceConfig("web", f'"{sys.executable}" wrap.py')})
        group = []

        def after_exit(pid):
            group.append(pid)
            deadline = time.monotonic() + 5
            while pid_running(pid) or not (self.root / "worker").exists():
                if time.monotonic() >= deadline:
                    self.fail("wrapper did not exit before capture")
                time.sleep(0.02)
            return ""

        try:
            with patch("switchyard.runtime.process_identity", side_effect=after_exit):
                with self.assertRaises(RuntimeError) as raised:
                    start_services(config, self.registry, "one", self.root)
            worker_pid = int((self.root / "worker").read_text())
            self.assertEqual(os.getpgid(worker_pid), group[0])
            self.assertIn(f"process group {group[0]}", str(raised.exception))
            self.assertIn("inspect", str(raised.exception).lower())
            self.assertFalse(self.registry.services())
        finally:
            (self.root / "release").touch()
            if group:
                deadline = time.monotonic() + 5
                while runtime.group_running(group[0]) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(runtime.group_running(group[0]))

    def test_mixed_stops_report_each_branch_and_keep_only_failed_targets(self):
        for branch in ("one", "two"):
            start_services(self.config, self.registry, branch, self.root)
        one, two = self.registry.services()

        def selective_stop(pid, **kwargs):
            return False if pid == one["pid"] else stop_process_group(pid, **kwargs)

        with patch("switchyard.runtime.stop_process_group", side_effect=selective_stop):
            with self.assertRaises(runtime.StopError) as error:
                stop_services(self.config, self.registry)
        self.assertEqual(error.exception.messages, [
            f"one/web: could not stop web pid {one['pid']}; registry entry retained",
            "two/web: stopped web",
        ])
        self.assertEqual(str(error.exception), "\n".join(error.exception.messages))
        self.assertIn("one", str(error.exception))
        self.assertIn("could not stop web", str(error.exception))
        self.assertIn("two", str(error.exception))
        self.assertIn("stopped web", str(error.exception))
        self.assertEqual(self.registry.services(), [one])
        self.assertTrue(process_matches(one))
        self.assertFalse(pid_running(two["pid"]))
        self.assertEqual(stop_services(self.config, self.registry), ["stopped web"])

    def test_mixed_checkout_stops_retain_unverified_target(self):
        for branch in ("one", "two"):
            start_services(self.config, self.registry, branch, self.root)
        one, two = self.registry.services()
        for record in (one, two):
            self.registry.upsert_checkout(self.config, dict(
                branch=record["branch"], service="web", pid=record["pid"] if record is one else 0,
                listen_port=record["port"],
            ))
        self.addCleanup(self.registry.remove_checkout, self.root, "one", "web")
        with self.assertRaises(runtime.StopError) as error:
            stop_checkouts(self.config, self.registry)
        self.assertEqual(len(error.exception.messages), 2)
        self.assertIn("; registry entry retained.", error.exception.messages[0])
        self.assertIn("two/web: unchecked web", error.exception.messages[1])
        self.assertIn("ownership", str(error.exception))
        self.assertIn("one", str(error.exception))
        self.assertIn("two", str(error.exception))
        self.assertIn("unchecked web", str(error.exception))
        self.assertTrue(process_matches(one))
        self.assertEqual([record["branch"] for record in self.registry.checkouts(self.root)], ["one"])

    def test_profile_cannot_replace_runtime_values_or_inject_forward_identity(self):
        service = replace(self.config.services["web"], command="web {host} {port} {branch} {url}")
        config = replace(self.config, services={"web": service})
        extra = {"PORT": "1", "HOST": "foreign", "BRANCH": "other", "URL": "wrong",
                 "SWITCHYARD_FORWARD_IDENTITY": "untrusted"}
        with mock_launch() as popen, patch("switchyard.registry.group_running", return_value=True):
            popen.side_effect = [SimpleNamespace(pid=1001), SimpleNamespace(pid=1002)]
            for branch in ("one", "two"):
                start_services(config, self.registry, branch, self.root, extra_env=extra)
                record = self.registry.find_service(self.root, "web", branch)
                env = popen.call_args.kwargs["env"]
                self.assertEqual(popen.call_args.args[0], ["web", env["HOST"], str(record["port"]), branch, record["url"]])
                self.assertEqual(env["PORT"], str(record["port"]))
                self.assertNotIn("SWITCHYARD_FORWARD_IDENTITY", env)
        # Mock PIDs are never candidates for teardown.
        for branch in ("one", "two"):
            self.registry.remove_service(self.root, branch, "web")

    def test_colliding_branch_cannot_view_or_mutate_sibling(self):
        self.registry.upsert_worktree(self.config, "feature/a", self.root)
        start_services(self.config, self.registry, "feature/a", self.root)
        before = self.registry.read()
        for branch in ("feature_a", "feature-a"):
            for action in (
                lambda: self.registry.get_worktree(self.root, branch),
                lambda: start_services(self.config, self.registry, branch, self.root),
                lambda: start_checkouts(self.config, self.registry, branch),
                lambda: stop_checkouts(self.config, self.registry, branch),
                lambda: stop_services(self.config, self.registry, branch),
                lambda: self.registry.remove_service(self.root, branch, "web"),
            ):
                with self.assertRaisesRegex(ValueError, "branch names collide"):
                    action()
            self.assertEqual(self.registry.read(), before)
        self.assertEqual(stop_services(self.config, self.registry, "feature/a"), ["stopped web"])

    def test_forwarder_has_dedicated_log_and_verified_identity(self):
        start_services(self.config, self.registry, "one", self.root)
        start_services(self.config, self.registry, "two", self.root)
        stop_services(self.config, self.registry, "one")
        service, = self.registry.services()
        log = self.registry.log_path(self.config, "two", "checkout-web")
        log.write_text("service output")
        with patch.dict(os.environ, {"SWITCHYARD_FORWARD_IDENTITY": "inherited"}):
            with patch("switchyard.runtime._launch") as launch:
                launch.return_value.__enter__.return_value = {"pid": 0}
                start_checkouts(self.config, self.registry, "two")
                launch.call_args.args[1].close()
                self.assertEqual(log.read_text(), "service output")
                identity = json.loads(launch.call_args.args[2]["SWITCHYARD_FORWARD_IDENTITY"])
                self.assertEqual(identity, {k: service[k] for k in ("pid", "process_identity")})
                launch.reset_mock()
                self.registry.remove_checkout(self.root, "two", "web")
                self.registry.upsert_service(self.config, dict(service, process_identity=""))
                try:
                    with self.assertRaisesRegex(RuntimeError, "ownership"):
                        start_checkouts(self.config, self.registry, "two")
                    launch.assert_not_called()
                    self.assertFalse(self.registry.checkouts(self.root))
                finally:
                    self.registry.upsert_service(self.config, service)

    def test_legacy_same_command_is_not_ownership(self):
        other = self.root / "unrelated"
        other.mkdir()
        cmd = self.config.services["web"].command
        with subprocess.Popen(command_argv(cmd), cwd=other, start_new_session=True) as unrelated:
            try:
                record = dict(branch="one", service="web", pid=unrelated.pid, command=cmd,
                              port=self.config.services["web"].port)
                self.registry.upsert_service(self.config, record)
                self.assertFalse(process_matches(record))
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    stop_services(self.config, self.registry, "one")
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    start_services(self.config, self.registry, "one", self.root)
                self.assertIsNone(unrelated.poll())
                self.assertEqual(self.registry.services(), [record])
            finally:
                unrelated.terminate()

    def test_proxy_cannot_take_delayed_service_reservation(self):
        start_services(self.config, self.registry, "one", self.root)
        service, = self.registry.services()
        other = replace(self.config, proxy=ProxyConfig(port=service["port"]))
        self.addCleanup(stop_proxy, other, self.registry)
        with self.assertRaisesRegex(RuntimeError, "reserved"):
            ensure_proxy(other, self.registry)
        self.assertIsNone(self.registry.get_proxy(service["port"]))
        self.assertTrue(process_matches(service))

    def test_foreign_404_never_publishes_a_proxy(self):
        class Foreign(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_error(404)
            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Foreign) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                cfg = replace(self.config, proxy=ProxyConfig(port=server.server_port))
                self.addCleanup(stop_proxy, cfg, self.registry)
                with self.assertRaises(RuntimeError):
                    ensure_proxy(cfg, self.registry)
                self.assertIsNone(self.registry.get_proxy(server.server_port))
                # Simulate losing the race after a successful bind probe.
                with (
                    patch("switchyard.runtime.port_is_free", return_value=True),
                    patch("switchyard.runtime.track_child", wraps=runtime.track_child) as track,
                    self.assertRaises(RuntimeError),
                ):
                    ensure_proxy(cfg, self.registry)
                child = track.call_args.args[0]
                self.assertIsNotNone(child.poll())
                self.assertIsNone(self.registry.get_proxy(server.server_port))
                self.assertTrue(thread.is_alive())
            finally:
                server.shutdown()
                thread.join(3)

    def test_different_homes_compete_for_one_proxy(self):
        cfg = replace(self.config, proxy=ProxyConfig(port=self.config.ports.start))
        homes = [self.registry, Registry(self.root / "second")]
        barrier = threading.Barrier(2)
        for home in homes:
            self.addCleanup(stop_proxy, cfg, home)

        def start(home):
            barrier.wait(timeout=5)
            try:
                ensure_proxy(cfg, home)
            except RuntimeError:
                return False
            return True

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(start, homes))
        self.assertEqual(sum(results), 1)
        winner = homes[results.index(True)]
        self.assertIn(cfg.proxy.port, winner.reserved_ports())
        self.assertIsNone(homes[results.index(False)].get_proxy(cfg.proxy.port))
        self.assertEqual(ensure_proxy(cfg, winner), "proxy already running")

    def test_termination_during_registration_does_not_orphan_child(self):
        launcher = """
from pathlib import Path
import json, sys
from switchyard.runtime import _launch
from switchyard.utils import private_write_binary
from switchyard.registry import Registry
root = Path(sys.argv[1])
registry = Registry(root / "home")
with _launch([sys.executable, "-c", "import time; time.sleep(30)"],
             private_write_binary(root / "launch.log"), {}) as child:
    print(json.dumps(child), flush=True)
    sys.stdin.readline()
    registry.set_proxy(1, child)
"""
        with subprocess.Popen([sys.executable, "-c", launcher, str(self.root)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as proc:
            child = json.loads(proc.stdout.readline())
            try:
                proc.terminate()
                proc.communicate("release\n", timeout=5)
                self.assertNotEqual(proc.returncode, 0)
                if process_matches(child):
                    self.assertEqual(self.registry.get_proxy(1), child)
            finally:
                if process_matches(child):
                    self.assertTrue(stop_process_group(child["pid"], identity=child["process_identity"]))
                self.registry.remove_proxy(1)

    def test_dead_leader_with_live_worker_retains_state_until_worker_exits(self):
        worker = """
from pathlib import Path
import os, time
print(os.getpid(), flush=True)
for _ in range(500):
    if Path("release").exists():
        break
    time.sleep(.02)
"""
        wrapper = f"import subprocess,sys; subprocess.Popen([sys.executable,'-c',{worker!r}])"
        leader = subprocess.Popen([sys.executable, "-c", wrapper], start_new_session=True,
                                  cwd=self.root, stdout=subprocess.PIPE, text=True)
        with leader:
            try:
                pid = int(leader.stdout.readline())
                leader.wait(timeout=5)
                self.assertEqual(os.getpgid(pid), leader.pid)
                record = dict(branch="one", service="web", pid=leader.pid,
                              process_identity="dead leader", port=self.config.ports.start)
                self.registry.upsert_service(self.config, record)
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    stop_services(self.config, self.registry, "one")
                self.assertEqual(self.registry.services(), [record])
                self.assertIn(record["port"], self.registry.reserved_ports())
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    start_services(self.config, self.registry, "one", self.root)
                self.assertEqual(os.getpgid(pid), leader.pid)
            finally:
                (self.root / "release").touch()
                deadline = time.monotonic() + 5
                while pid_running(pid) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(pid_running(pid))
        self.assertEqual(stop_services(self.config, self.registry, "one"), ["stopped web"])

    def test_joint_service_and_checkout_status_probes_once(self):
        service = dict(branch="b", service="web", port=1234, desired_port=1235)
        checkout = dict(branch="b", service="web", target_port=1234, listen_port=1235,
                        listen_host="127.0.0.1", target_host="127.0.0.1")
        for forwarder, probes, result in (
            (None, [True], (True, False)),
            (checkout, [False], (False, False)),
            (checkout, [True, False], (True, False)),
            (checkout, [True, True], (True, True)),
            (dict(checkout, target_port=999), [True], (True, False)),
        ):
            with patch("switchyard.runtime.process_matches", side_effect=probes) as verify:
                self.assertEqual(runtime.service_and_checkout_status(service, forwarder), result)
                self.assertEqual(verify.call_count, len(probes))
                self.assertEqual(verify.call_args_list[0].args[0], service)

    def test_checkout_rejects_reused_backend_before_sending_http_bytes(self):
        (self.root / "probe").write_text("original")
        command = f'"{sys.executable}" -m http.server {{port}} --bind 127.0.0.1'
        service = replace(self.config.services["web"], command=command)
        config = replace(self.config, services={"web": service})
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", service.port))
            occupied.listen()
            start_services(config, self.registry, "one", self.root)
        backend, = self.registry.services()
        self.assertNotEqual(backend["port"], service.port)
        start_checkouts(config, self.registry, "one")
        forwarder, = self.registry.checkouts(self.root)

        def request(port):
            conn = HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/probe")
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        deadline = time.monotonic() + 5
        while True:
            try:
                if request(service.port) == (200, b"original"):
                    break
            except ConnectionRefusedError:
                pass
            if time.monotonic() >= deadline:
                self.fail("checkout did not serve the original backend")
            time.sleep(0.02)
        self.assertTrue(stop_process_group(backend["pid"], identity=backend["process_identity"]))
        received = bytearray()

        class Replacement(BaseRequestHandler):
            def handle(self):
                self.request.settimeout(2)
                chunk = self.request.recv(4096)
                if chunk:
                    received.extend(chunk)
                    self.request.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nother")

        with HTTPServer(("127.0.0.1", backend["port"]), Replacement) as replacement:
            thread = threading.Thread(target=replacement.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                response = request(service.port)
                self.assertEqual(received, b"")
                self.assertEqual(response[0], 502)
                self.assertEqual(request(backend["port"]), (200, b"other"))
                self.assertTrue(received.startswith(b"GET /probe "))
            finally:
                replacement.shutdown()
                thread.join(3)
        stop_services(config, self.registry, "one")
        self.assertFalse(pid_running(forwarder["pid"]))

    def test_interrupted_registration_reaps_child_and_allows_retry(self):
        for failure in (KeyboardInterrupt(), OSError("write failed")):
            with self.subTest(failure=failure), patch.object(self.registry, "upsert_service", side_effect=failure) as write:
                with self.assertRaises(type(failure)):
                    start_services(self.config, self.registry, "one", self.root)
                pid = write.call_args.args[1]["pid"]
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                self.assertEqual(self.registry.services(), [])
        start_services(self.config, self.registry, "one", self.root)
        record, = self.registry.services()
        self.assertTrue(record["process_identity"])
        self.assertEqual(hydrate_status([record], self.registry)[0]["status"], "running")
        self.assertEqual(stop_services(self.config, self.registry), ["stopped web"])
        with self.assertRaises(ProcessLookupError):
            os.kill(record["pid"], 0)

    def test_down_reaps_both_python_services_after_framework_exec(self):
        # Framework Python changes argv[0] to Python.app before running this
        # script. Wait for both interpreters to finish that exec before down.
        (self.root / "ready.py").write_text("import time; print('ready', flush=True); time.sleep(30)")
        config = replace(self.config, services={
            "web": replace(self.config.services["web"], command=f'"{sys.executable}" ready.py'),
        })
        for branch in ("one", "two"):
            start_services(config, self.registry, branch, self.root)
        records = self.registry.services()
        self.assertEqual(len(records), 2)
        deadline = time.monotonic() + 5
        for record in records:
            while "ready" not in Path(record["log_file"]).read_text():
                if time.monotonic() >= deadline:
                    self.fail("Python child did not reach ready.py")
                time.sleep(0.01)
        self.assertEqual(stop_services(config, self.registry), ["stopped web", "stopped web"])
        self.assertEqual(self.registry.services(), [])
        for record in records:
            with self.assertRaises(ProcessLookupError):
                os.kill(record["pid"], 0)

    def test_stale_identity_does_not_skip_restart_or_kill_other_branch(self):
        start_services(self.config, self.registry, "one", self.root)
        original, = self.registry.services()
        stale = dict(
            original, branch="two", hostname="web.two.demo.localhost",
            url="http://web.two.demo.localhost:7331", process_identity="different start time",
        )
        self.registry.upsert_service(self.config, stale)
        self.assertIsNone(self.registry.find_route(stale["hostname"]))
        self.assertEqual(hydrate_status([stale], self.registry)[0]["status"], "stale")
        start_services(self.config, self.registry, "two", self.root)
        replacement = self.registry.find_service(self.root, "web", "two")
        self.assertNotEqual(replacement["pid"], original["pid"])
        self.assertNotEqual(replacement["port"], original["port"])
        stop_services(self.config, self.registry, "two")
        self.assertEqual(self.registry.services(), [original])
        self.assertEqual(hydrate_status([original], self.registry)[0]["status"], "running")

    def test_concurrent_projects_reserve_ports_before_children_bind(self):
        import fcntl

        other_root = self.root / "other"
        other_root.mkdir()
        other = replace(self.config, root=other_root, name="other")
        self.addCleanup(stop_services, other, self.registry)
        ready = threading.Barrier(2)
        self.proxy.side_effect = lambda *_: ready.wait(timeout=5)
        publish = self.registry.upsert_service

        def check_lock(config, record):
            # A second allocator cannot enter between selection and publication.
            with (self.registry.home / "locks" / "ports.lock").open() as lock:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            publish(config, record)

        with patch.object(self.registry, "upsert_service", side_effect=check_lock), ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(start_services, c, self.registry, "main", c.root) for c in (self.config, other)]
            for future in futures:
                future.result(timeout=10)
        self.assertEqual({r["port"] for r in self.registry.services()},
                         {self.config.services["web"].port, self.config.ports.start})
        fallback = next(
            c for c in (self.config, other)
            if self.registry.find_service(c.root, "web", "main")["port"] == c.ports.start
        )
        self.assertIn("cannot bind", start_checkouts(fallback, self.registry, "main")[0])

    def test_restart_removes_forwarder_for_crashed_backend(self):
        start_services(self.config, self.registry, "one", self.root)
        start_services(self.config, self.registry, "two", self.root)
        stop_services(self.config, self.registry, "one")
        start_checkouts(self.config, self.registry, "two")
        checkout, = self.registry.checkouts(self.root)
        service, = self.registry.services()

        self.assertTrue(stop_process_group(service["pid"], identity=service["process_identity"]))
        self.assertIn(service["port"], self.registry.reserved_ports())
        start_services(self.config, self.registry, "two", self.root)
        self.assertEqual(self.registry.checkouts(self.root), [])
        with self.assertRaises(ProcessLookupError):
            os.kill(checkout["pid"], 0)
        replacement, = self.registry.services()
        self.assertEqual(replacement["port"], checkout["listen_port"])

    def test_failed_checkout_shutdown_preserves_retry_state(self):
        start_services(self.config, self.registry, "one", self.root)
        start_services(self.config, self.registry, "two", self.root)
        stop_services(self.config, self.registry, "one")
        start_checkouts(self.config, self.registry, "two")
        checkout, = self.registry.checkouts(self.root)
        service, = self.registry.services()
        self.assertTrue(checkout_matches(checkout, service))
        self.registry.upsert_checkout(self.config, dict(checkout, target_port=1))
        self.assertEqual(brief_for(self.config, self.registry, "two", [])["checkouts"][0]["status"], "stale")
        self.registry.upsert_checkout(self.config, checkout)
        self.assertFalse(checkout_matches(dict(checkout, target_port=1), service))
        self.assertFalse(checkout_matches(dict(checkout, process_identity="other"), service))
        self.assertIn(checkout["listen_port"], self.registry.reserved_ports())
        with patch("switchyard.runtime.stop_process_group", return_value=False) as stop:
            with self.assertRaisesRegex(RuntimeError, "could not stop checkout"):
                stop_services(self.config, self.registry, "two")
            self.assertEqual(stop.call_count, 1)
            self.assertEqual(stop.call_args.args[0], checkout["pid"])
            self.assertTrue(process_matches(service))
        self.assertEqual(self.registry.checkouts(self.root), [checkout])
        self.assertEqual(len(self.registry.services()), 1)
        self.assertEqual(stop_services(self.config, self.registry, "two"), ["stopped web"])
        self.assertEqual(self.registry.checkouts(self.root), [])
        with self.assertRaises(ProcessLookupError):
            os.kill(checkout["pid"], 0)


class RuntimeTests(unittest.TestCase):
    def test_slugify_is_url_safe(self) -> None:
        self.assertEqual(slugify("Feature/Login Redesign"), "feature-login-redesign")

    def test_render_command_replaces_known_tokens_only(self) -> None:
        command = render_command("dev --port {port} --name {service}", {"port": 3001, "service": "web"})
        self.assertEqual(command, "dev --port 3001 --name web")

    def test_render_command_shell_quotes_placeholder_values(self) -> None:
        command = render_command("dev --branch {branch}", {"branch": "feature/demo; touch owned"})
        self.assertEqual(command, "dev --branch 'feature/demo; touch owned'")
        self.assertEqual(command_argv(command), ["dev", "--branch", "feature/demo; touch owned"])

    def test_command_argv_uses_current_python_when_python_is_missing(self) -> None:
        with patch("switchyard.utils.shutil.which", return_value=None):
            self.assertEqual(command_argv("python -m http.server 41000")[0], sys.executable)

    def test_service_url(self) -> None:
        config = ProjectConfig(
            name="Entropic",
            root=Path("/tmp/repo"),
            path=Path("/tmp/repo/switchyard.toml"),
            worktree_root=None,
            env=EnvConfig(),
            proxy=ProxyConfig(port=7331),
            ports=PortsConfig(),
            services={"web": ServiceConfig(name="web", command="dev")},
        )

        self.assertEqual(service_hostname(config, "feature/login", "web"), "web.feature-login.entropic.localhost")
        self.assertEqual(
            service_url(config, "feature/login", "web"),
            "http://web.feature-login.entropic.localhost:7331",
        )

    def test_start_rejects_unknown_services_before_proxy_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="dev", port=3000)},
            )
            registry = Registry(home)

            with patch("switchyard.runtime.ensure_proxy") as ensure_proxy:
                with self.assertRaises(ValueError):
                    start_services(config, registry, "feature/demo", root, ["typo"])

            ensure_proxy.assert_not_called()

    def test_start_expands_peer_service_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(start=41000, end=41010),
                services={
                    "db-main": ServiceConfig(name="db-main", command="db --port {port}", port=5432),
                    "api": ServiceConfig(
                        name="api",
                        command="api --port {port} --db {db_main_port} --db-url {db_main_url}",
                        port=8000,
                    ),
                },
            )
            registry = Registry(home)

            with patch("switchyard.runtime.ensure_proxy", return_value="proxy ok"):
                with patch("switchyard.runtime.find_free_port", side_effect=[41000, 41001]):
                    with mock_launch() as popen:
                        popen.side_effect = [SimpleNamespace(pid=1001), SimpleNamespace(pid=1002)]

                        messages = start_services(config, registry, "feature/demo", root)

            api_call = popen.call_args_list[1]
            api_command = api_call.args[0]
            api_env = api_call.kwargs["env"]
            self.assertEqual(api_command, ["api", "--port", "41001", "--db", "41000", "--db-url", "http://db-main.feature-demo.demo.localhost:7331"])
            self.assertEqual(api_env["SWITCHYARD_DB_MAIN_PORT"], "41000")
            self.assertEqual(
                api_env["SWITCHYARD_DB_MAIN_URL"],
                "http://db-main.feature-demo.demo.localhost:7331",
            )
            self.assertIn("started api on :41001 -> http://api.feature-demo.demo.localhost:7331", messages)

    def test_start_uses_extra_env_as_placeholders_and_process_env(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(start=41000, end=41010),
                services={"api": ServiceConfig(name="api", command="api --db {postgres_port}")},
            )
            registry = Registry(home)

            with patch("switchyard.runtime.ensure_proxy", return_value="proxy ok"):
                with patch("switchyard.runtime.find_free_port", return_value=41000):
                    with mock_launch() as popen:
                        popen.return_value = SimpleNamespace(pid=1001)

                        start_services(config, registry, "feature/demo", root, ["api"], {"POSTGRES_PORT": "5432"})

            call = popen.call_args
            self.assertEqual(call.args[0], ["api", "--db", "5432"])
            self.assertEqual(call.kwargs["env"]["POSTGRES_PORT"], "5432")

    def test_restart_truncates_old_error_lines_from_service_log(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(start=41000, end=41010),
                services={"web": ServiceConfig(name="web", command="python -m http.server {port}")},
            )
            registry = Registry(home)
            log_path = registry.log_path(config, "feature/demo", "web")
            log_path.write_text("Traceback: old failure\n")

            with patch("switchyard.runtime.ensure_proxy", return_value="proxy ok"):
                with patch("switchyard.runtime.find_free_port", return_value=41000):
                    with mock_launch() as popen:
                        popen.return_value = SimpleNamespace(pid=1001)

                        start_services(config, registry, "feature/demo", root, ["web"])

            self.assertEqual(log_path.read_text(), "")
            self.assertEqual(brief_for(config, registry, "feature/demo", [])["recent_errors"], [])

    def test_ensure_proxy_rejects_unregistered_healthy_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            config = ProjectConfig(
                name="Demo",
                root=Path(temp) / "repo",
                path=Path(temp) / "repo" / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="dev")},
            )
            registry = Registry(Path(temp) / "home")
            with patch("switchyard.runtime.port_is_free", return_value=False):
                with self.assertRaisesRegex(RuntimeError, "occupied by a Switchyard proxy"):
                    ensure_proxy(config, registry)

    def test_ensure_proxy_starts_proxy_with_registry_home(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="dev")},
            )
            registry = Registry(Path(temp) / "home")

            with (
                patch("switchyard.runtime.proxy_health_info", return_value={
                    "registry_home": str(registry.home.resolve()), "name": "switchyard-proxy", "ok": True,
                }),
                patch("switchyard.runtime.port_is_free", return_value=True),
                patch("switchyard.runtime.process_matches", return_value=True),
            ):
                with mock_launch() as popen:
                    popen.return_value = SimpleNamespace(pid=1001)

                    ensure_proxy(config, registry)

            command = popen.call_args.args[0]
            self.assertIn("--home", command)
            self.assertEqual(command[command.index("--home") + 1], str(registry.home.resolve()))

    def test_stop_retains_unverified_record_without_killing_process(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="python app.py", port=3000)},
            )
            registry = Registry(home)
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            try:
                registry.upsert_service(
                    config,
                    {
                        "project": config.name,
                        "branch": "feature/demo",
                        "service": "web",
                        "pid": process.pid,
                        "command": "definitely-not-this-process",
                        "port": 3000,
                        "url": "http://web.feature-demo.demo.localhost:7331",
                        "log_file": str(root / "web.log"),
                    },
                )

                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    stop_services(config, registry, "feature/demo", ["web"])
                self.assertIsNone(process.poll())
                self.assertIsNotNone(registry.find_service(config.root, "web", "feature/demo"))
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_stop_checkout_does_not_kill_tampered_pid(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="python app.py", port=3000)},
            )
            registry = Registry(home)
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            try:
                registry.upsert_checkout(
                    config,
                    {
                        "project": config.name,
                        "branch": "feature/demo",
                        "service": "web",
                        "pid": process.pid,
                        "command": "definitely-not-this-process",
                        "listen_port": 3000,
                        "log_file": str(root / "checkout-web.log"),
                    },
                )

                messages = stop_services(config, registry, "feature/demo", ["web"])

                self.assertIsNone(process.poll())
                self.assertEqual(messages, ["no matching running services"])
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    stop_checkouts(config, registry, "feature/demo", ["web"])
                self.assertIsNone(process.poll())
                self.assertIsNotNone(registry.find_checkout(config.root, "web", "feature/demo"))
            finally:
                process.terminate()
                process.wait(timeout=5)

    def test_brief_includes_canonical_checkouts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo"
            home = Path(temp) / "home"
            root.mkdir()
            config = ProjectConfig(
                name="Demo",
                root=root,
                path=root / "switchyard.toml",
                worktree_root=None,
                env=EnvConfig(link=[".env.local"]),
                proxy=ProxyConfig(port=7331),
                ports=PortsConfig(),
                services={"web": ServiceConfig(name="web", command="python app.py", port=3000)},
            )
            registry = Registry(home)
            process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
            try:
                registry.ensure_project(config)
                registry.upsert_checkout(
                    config,
                    {
                        "project": config.name,
                        "branch": "feature/demo",
                        "service": "web",
                        "pid": process.pid,
                        "command": "definitely-not-this-process",
                        "listen_host": "127.0.0.1",
                        "listen_port": 3000,
                        "target_host": "127.0.0.1",
                        "target_port": 41000,
                        "log_file": str(root / "checkout-web.log"),
                    },
                )

                brief = brief_for(config, registry, "feature/demo", [])

                self.assertEqual(brief["checkouts"][0]["service"], "web")
                self.assertEqual(brief["checkouts"][0]["status"], "stale")
                self.assertEqual(brief["checkouts"][0]["listen_port"], 3000)
                self.assertEqual(brief["checkouts"][0]["target_port"], 41000)
                self.assertEqual(brief["configured_services"], ["web"])
                self.assertEqual(brief["env_warnings"], ["missing link source .env.local"])
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
