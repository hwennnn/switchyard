from __future__ import annotations

import http.client
import http.server
import json
import os
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from switchyard.config import load_config
from switchyard.proxy import FixedTargetProxyHandler, SwitchyardProxyHandler, serve, serve_fixed
from switchyard.registry import Registry
from switchyard.utils import process_identity, process_matches


class Backend(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/hop":
            self.send_response(200)
            self.send_header("Connection", "keep-alive, X-Hidden")
            self.send_header("Connection", "X-Second")
            self.send_header("x-hidden", "omit")
            self.send_header("x-second", "omit")
            self.send_header("X-End", "keep")
            self.end_headers()
            self.wfile.write(str([self.headers.get(k) for k in ("X-One", "X-Two", "X-End")]).encode())
            return
        if self.path in ("/unsupported", "/stacked", "/multiple"):
            coding = {
                "/unsupported": b"gzip",
                "/stacked": b"gzip, chunked",
                "/multiple": b"chunked\r\nTransfer-Encoding: gzip",
            }[self.path]
            self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: " + coding +
                             b"\r\nX-Upstream: yes\r\n\r\n3\r\nabc\r\n0\r\n\r\n")
            return
        if self.path == "/chunks":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                             b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n")
            return
        if self.path == "/duplicate":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\nContent-Length: 4\r\n\r\nabc")
            return
        if self.path == "/short-chunks":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n")
            return
        if self.path == "/short":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nabc")
            return
        if self.path == "/bad":
            self.wfile.write(b"bad status\r\n")
            return
        body = self.server.label.encode()
        if self.path == "/headers":
            body = str(self.headers.get_all("X-Switchyard-Branch")).encode()
        self.send_response(200)
        if self.path != "/stream":
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        if self.path == "/stream":
            self.server.release.wait(4)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if len(body) < int(self.headers["Content-Length"]):
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, fmt: str, *args: object) -> None:
        return


class ProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.registry = Registry(self.root / "home")

        class Handler(SwitchyardProxyHandler):
            registry_home = self.registry.home

        self.proxy = self.listen(Handler)

        # Threaded fixtures have no independent process. Only stand in for
        # identities explicitly marked as fixtures, never for PID-only rows.
        def matches(record):
            if record.get("process_identity") == "fixture" and record["pid"] == os.getpid():
                return True
            return process_matches(record)

        self.enterContext(patch("switchyard.registry.process_matches", side_effect=matches))
        self.enterContext(patch("switchyard.proxy.process_matches", side_effect=matches))

    def listen(self, handler, label="", port=0):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
        server.label = label
        server.release = threading.Event()
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.release.set)
        return server

    def register(self, branch, port, project="demo", **overrides):
        root = self.root / project
        root.mkdir(exist_ok=True)
        path = root / "switchyard.toml"
        path.write_text('[project]\nname="Demo"\n[services.web]\ncommand="dev"\n')
        host = f"web.{branch}.demo.localhost"
        self.registry.upsert_service(load_config(path), {
            "branch": branch, "service": "web", "hostname": host,
            "url": f"http://{host}:{self.proxy.server_port}",
            "backend_host": "127.0.0.1", "port": port, "pid": os.getpid(),
            "process_identity": "fixture", **overrides,
        })
        return host

    def request(self, host, path="/", method="GET", server=None, **headers):
        with closing(http.client.HTTPConnection(*(server or self.proxy).server_address[:2], timeout=2)) as client:
            client.request(method, path, headers={"Host": host, **headers})
            with client.getresponse() as response:
                return response.status, response.read(), response.getheader("Content-Length")

    def exercise_listener(self, launch, check):
        original = http.server.ThreadingHTTPServer.serve_forever

        def run(server):
            thread = threading.Thread(target=original, args=(server, 0.02))
            thread.start()
            try:
                check(server)
            finally:
                server.shutdown()
                thread.join()

        with patch.object(http.server.ThreadingHTTPServer, "serve_forever", run):
            launch()

    def launch_backend(self):
        script = (
            "from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler\n"
            "with ThreadingHTTPServer(('127.0.0.1', 0), SimpleHTTPRequestHandler) as server:\n"
            "    print(server.server_port, flush=True)\n"
            "    server.serve_forever()"
        )
        (self.root / "index.html").write_text("original")
        child = subprocess.Popen([sys.executable, "-c", script], cwd=self.root, start_new_session=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)
            child.stdout.close()

        self.addCleanup(cleanup)
        self.assertTrue(select.select([child.stdout], [], [], 5)[0])
        port = int(child.stdout.readline())
        identity = {"pid": child.pid, "process_identity": process_identity(child.pid)}
        self.assertTrue(identity["process_identity"])
        return child, port, identity

    def test_named_route_rechecks_original_identity_after_connect(self):
        child, port, identity = self.launch_backend()
        host = self.register("alpha", port, **identity)
        self.assertEqual(self.request(host)[:2], (200, b"original"))
        looked_up = threading.Event()
        resume = threading.Event()
        find_route = Registry.find_route

        def pause_after_lookup(registry, host, listener):
            record = find_route(registry, host, listener)
            if record:
                looked_up.set()
                if not resume.wait(5):
                    raise TimeoutError("replacement did not bind")
            return record

        received = []
        connected = threading.Event()

        class Replacement(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.settimeout(2)
                data = self.request.recv(4096)
                received.append(data)
                connected.set()
                if data:
                    self.request.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nother")

        with patch.object(Registry, "find_route", autospec=True, side_effect=pause_after_lookup) as lookup:
            with closing(http.client.HTTPConnection(*self.proxy.server_address, timeout=5)) as client:
                client.request("GET", "/private", headers={"Host": host})
                try:
                    self.assertTrue(looked_up.wait(2))
                    child.terminate()
                    child.wait(timeout=2)
                    replacement = self.listen(Replacement, port=port)
                finally:
                    resume.set()
                with client.getresponse() as response:
                    status = response.status
                    response.read()
                lookup.assert_called_once()
        self.assertTrue(connected.wait(2))
        self.assertEqual(self.request(host, "/control", server=replacement)[:2], (200, b"other"))
        self.assertIn(b"GET /control ", received[1])
        self.assertEqual((status, received[0]), (502, b""))

    def test_managed_checkout_never_sends_http_to_replacement(self):
        child, port, identity = self.launch_backend()

        def check(server):
            self.assertEqual(self.request("localhost", server=server)[:2], (200, b"original"))
            child.terminate()
            child.wait(timeout=5)
            with socket.socket() as replacement:
                replacement.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                replacement.bind(("127.0.0.1", port))
                replacement.listen()
                with closing(http.client.HTTPConnection(*server.server_address, timeout=2)) as client:
                    client.request("GET", "/private")
                    ready = select.select([replacement, client.sock], [], [], 2)[0]
                    if replacement in ready:
                        with replacement.accept()[0] as conn:
                            conn.settimeout(2)
                            self.assertEqual(conn.recv(1024), b"")
                    with client.getresponse() as response:
                        self.assertEqual(response.status, 502)
                # Simulate death between the first check and connect.
                with patch("switchyard.proxy.process_matches", side_effect=[True, False]) as matches:
                    self.assertEqual(self.request("localhost", server=server)[0], 502)
                    self.assertEqual(matches.call_count, 2)
                    replacement.settimeout(2)
                    with replacement.accept()[0] as conn:
                        conn.settimeout(2)
                        self.assertEqual(conn.recv(1024), b"")

        with patch.dict(os.environ, {"SWITCHYARD_FORWARD_IDENTITY": json.dumps(identity)}):
            self.exercise_listener(lambda: serve_fixed("127.0.0.1", 0, "127.0.0.1", port), check)

    def test_unsupported_response_transfer_codings_fail_before_headers(self):
        backend = self.listen(Backend)
        host = self.register("alpha", backend.server_port)
        for path in ("/unsupported", "/stacked", "/multiple"):
            with self.subTest(path=path), closing(http.client.HTTPConnection(*self.proxy.server_address, timeout=2)) as client:
                client.request("GET", path, headers={"Host": host})
                with client.getresponse() as response:
                    self.assertEqual(response.status, 502)
                    self.assertIsNone(response.getheader("X-Upstream"))
                    self.assertTrue(response.will_close)
                    self.assertNotIn(b"abc", response.read())
        self.assertEqual(self.request(host, "/chunks")[:2], (200, b"abcde"))

    def test_invalid_managed_identity_refuses_start(self):
        for value in ("", "null", "{}", "bad", '{"pid":true,"process_identity":"x"}',
                      '{"pid":1,"process_identity":""}', '{"pid":1,"process_identity":"x","command":"a"}'):
            with self.subTest(value=value), patch.dict(os.environ, {"SWITCHYARD_FORWARD_IDENTITY": value}):
                with patch.object(http.server.ThreadingHTTPServer, "serve_forever"), self.assertRaises(ValueError):
                    serve_fixed("127.0.0.1", 0, "127.0.0.1", self.proxy.server_port)

    @unittest.skipUnless(socket.has_ipv6, "IPv6 unavailable")
    def test_ipv6_route_and_unmanaged_fixed_listeners(self):
        with socket.socket(socket.AF_INET6) as probe:
            try:
                probe.bind(("::1", 0))
            except OSError:
                self.skipTest("IPv6 loopback unavailable")
        backend = self.listen(Backend, "alpha")
        with patch.dict(os.environ):
            os.environ.pop("SWITCHYARD_FORWARD_IDENTITY", None)
            self.exercise_listener(
                lambda: serve("::1", 0, self.registry.home),
                lambda server: self.assertEqual(self.request("localhost", "/__switchyard/health", server=server)[0], 200),
            )
            self.exercise_listener(
                lambda: serve_fixed("::1", 0, "127.0.0.1", backend.server_port),
                lambda server: self.assertEqual(self.request("localhost", server=server)[:2], (200, b"alpha")),
            )

    def test_connection_fields_are_local_to_each_hop(self):
        backend = self.listen(Backend)
        host = self.register("alpha", backend.server_port)
        with closing(http.client.HTTPConnection(*self.proxy.server_address, timeout=2)) as client:
            client.putrequest("GET", "/hop", skip_host=True)
            client.putheader("Host", host)
            client.putheader("Connection", "keep-alive, x-ONE")
            client.putheader("Connection", "x-two")
            for name in ("X-One", "X-Two", "X-End"):
                client.putheader(name, "keep")
            client.endheaders()
            with client.getresponse() as response:
                self.assertEqual(response.read(), b"[None, None, 'keep']")
                self.assertIsNone(response.getheader("X-Hidden"))
                self.assertIsNone(response.getheader("X-Second"))
                self.assertEqual(response.getheader("X-End"), "keep")

    def test_duplicate_lengths_and_truncation_and_chunks(self):
        backend = self.listen(Backend)
        host = self.register("alpha", backend.server_port)
        for headers in ("Content-Length: 2\r\nContent-Length: 3", "Content-Length: 3"):
            with socket.create_connection(self.proxy.server_address, timeout=2) as client:
                client.sendall(f"POST / HTTP/1.1\r\nHost: {host}\r\n{headers}\r\n\r\nab".encode())
                client.shutdown(socket.SHUT_WR)
                with http.client.HTTPResponse(client) as response:
                    response.begin()
                    self.assertEqual(response.status, 400)
                    self.assertTrue(response.will_close)
        self.assertEqual(self.request(host, "/chunks")[:2], (200, b"abcde"))
        with self.assertRaises(http.client.IncompleteRead) as error:
            self.request(host, "/short")
        self.assertEqual(error.exception.partial, b"abc")
        with self.subTest("duplicate response lengths"):
            self.assertEqual(self.request(host, "/duplicate")[0], 502)
        with self.subTest("truncated chunks"), self.assertRaises(http.client.IncompleteRead):
            self.request(host, "/short-chunks")

    def test_proxy_routes_by_host_header(self) -> None:
        alpha = self.listen(Backend, "alpha")
        beta = self.listen(Backend, "beta")
        a = self.register("alpha", alpha.server_port)
        b = self.register("beta", beta.server_port)
        self.assertEqual(self.request(f"{a.upper()}:{self.proxy.server_port}")[:2], (200, b"alpha"))
        self.assertEqual(self.request(b)[:2], (200, b"beta"))
        alpha.shutdown()
        alpha.server_close()
        self.assertEqual(self.request(a)[0], 502)
        self.assertEqual(self.request(b)[:2], (200, b"beta"))
        self.assertEqual(self.request("unknown.localhost")[0], 502)
        self.assertEqual(self.request(b, "/__switchyard/health")[0], 200)

    def test_proxy_rejects_tampered_non_loopback_backend(self) -> None:
        host = self.register("alpha", 80, backend_host="192.168.1.10")
        status, body, _ = self.request(host)
        self.assertEqual(status, 502)
        self.assertIn(b"refused non-loopback", body)

    def test_same_hostname_is_scoped_to_listener_and_ambiguity_fails_closed(self):
        first = self.listen(Backend, "first")
        second = self.listen(Backend, "second")
        host = self.register("alpha", first.server_port, "a",
                             url=f"http://web.alpha.demo.localhost:{first.server_port}")
        self.register("alpha", second.server_port, "b")
        self.assertEqual(self.request(host)[:2], (200, b"second"))
        self.assertEqual(self.request(f"{host}:{first.server_port}")[:2], (200, b"second"))
        self.register("alpha", first.server_port, "a")
        self.assertEqual(self.request(host)[0], 502)

    def test_stale_record_cannot_forward_to_reused_port(self):
        backend = self.listen(Backend, "other")
        for stale in ({"pid": 0}, {"process_identity": ""}, {"process_identity": "wrong-start"}):
            with self.subTest(stale=stale):
                host = self.register("alpha", backend.server_port, **stale)
                self.assertEqual(self.request(host)[0], 502)

    def test_invalid_backend_port_is_a_gateway_error(self):
        for port in (None, -1, 65536, self.proxy.server_port):
            with self.subTest(port=port):
                host = self.register("alpha", port)
                self.assertEqual(self.request(host)[0], 502)

    def test_forwarding_metadata_is_authoritative(self):
        backend = self.listen(Backend, "alpha")
        host = self.register("alpha", backend.server_port)
        self.assertEqual(self.request(host, "/headers", **{"x-switchyard-branch": "beta"})[1], b"['alpha']")

    def test_both_forwarders_stream_and_preserve_head(self):
        backend = self.listen(Backend, "alpha")
        host = self.register("alpha", backend.server_port)

        class Fixed(FixedTargetProxyHandler):
            target_port = backend.server_port

        for server in (self.proxy, self.listen(Fixed)):
            with self.subTest(server=server.server_port):
                with closing(http.client.HTTPConnection(*server.server_address, timeout=2)) as client:
                    payload = b"test" * 40000
                    client.request("POST", "/", payload, headers={"Host": host})
                    with client.getresponse() as response:
                        self.assertEqual(response.read(), payload)
                    client.request("GET", "/", headers={"Host": host})
                    with client.getresponse() as response:
                        self.assertEqual(response.read(), b"alpha")
                backend.release.clear()
                try:
                    with closing(http.client.HTTPConnection(*server.server_address, timeout=1)) as client:
                        client.request("GET", "/stream", headers={"Host": host})
                        with client.getresponse() as response:
                            self.assertEqual(response.read(5), b"alpha")
                            backend.release.set()
                            self.assertEqual(response.read(), b"")
                finally:
                    backend.release.set()
                self.assertEqual(self.request(host, method="HEAD", server=server), (200, b"", "5"))
                self.assertEqual(self.request(host, "/bad", server=server)[0], 502)
                self.assertEqual(self.request(host, server=server, **{"Content-Length": "oops"})[0], 400)
                self.assertEqual(self.request(host, server=server, **{"Transfer-Encoding": "chunked"})[0], 501)


if __name__ == "__main__":
    unittest.main()
