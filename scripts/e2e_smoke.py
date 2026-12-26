from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHONPATH = str(REPO_ROOT / "src")


def run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        print("COMMAND FAILED:", " ".join(args))
        print(result.stdout)
        print(result.stderr)
        raise SystemExit(result.returncode)
    return result


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def cleanup(repo: Path, env: dict[str, str]) -> None:
    cli = [sys.executable, "-m", "switchyard"]
    try:
        # This disposable project owns both branches and its own registry.
        run([*cli, "down"], repo, env)
    finally:
        run([*cli, "proxy", "stop"], repo, env)


def require_stopped(pid: int) -> None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return
    raise RuntimeError(f"service PID {pid} still exists after down")


def check_response(port: int, branch: str, host: str | None = None) -> None:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": host} if host else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in range(30):
        try:
            with opener.open(request, timeout=1) as response:
                body = response.read().decode()
        except OSError:
            if attempt == 29:
                raise
            time.sleep(0.2)
            continue
        if body != f"hello {branch} web":
            raise RuntimeError(f"unexpected response for {branch} on {port}: {body!r}")
        return


def main(source_path: str | None = PYTHONPATH) -> int:
    with tempfile.TemporaryDirectory(prefix="switchyard-e2e-") as temp:
        temp_path = Path(temp)
        repo = temp_path / "repo"
        home = temp_path / "home"
        repo.mkdir()
        env = os.environ.copy()
        if source_path is None:
            env.pop("PYTHONPATH", None)
        else:
            env["PYTHONPATH"] = source_path
        env["SWITCHYARD_HOME"] = str(home)

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        desired_port = blocker.getsockname()[1]
        proxy_port = free_port()
        blocker.listen()

        try:
            run(["git", "init"], repo, env)
            run(["git", "config", "user.email", "switchyard@example.test"], repo, env)
            run(["git", "config", "user.name", "Switchyard Test"], repo, env)

            (repo / "app.py").write_text(
                """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = f"hello {os.environ.get('SWITCHYARD_BRANCH')} {os.environ.get('SWITCHYARD_SERVICE')}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, fmt, *args):
        return

port = int(os.environ["PORT"])
ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""
            )
            (repo / "switchyard.toml").write_text(
                f"""
[project]
name = "demo"

[proxy]
host = "127.0.0.1"
port = {proxy_port}

[env]
link = []
copy = []

[services.web]
command = {json.dumps(shlex.quote(sys.executable) + " app.py")}
port = {desired_port}
"""
            )
            run(["git", "add", "."], repo, env)
            run(["git", "commit", "-m", "initial"], repo, env)

            cli = [sys.executable, "-m", "switchyard"]
            branches = ("feature/demo", "feature/search")
            records = []
            for branch in branches:
                run([*cli, "create", branch], repo, env)
                run([*cli, "up", branch, "web"], repo, env)
                result = run([*cli, "where", "web", branch, "--json"], repo, env)
                records.append(json.loads(result.stdout))
            blocker.close()

            for field in ("url", "port", "pid", "log_file", "worktree"):
                if records[0][field] == records[1][field]:
                    raise RuntimeError(f"branches share {field}")
            for branch, record in zip(branches, records):
                expected_host = f"web.{branch.replace('/', '-')}.demo.localhost"
                if record["url"] != f"http://{expected_host}:{proxy_port}":
                    raise RuntimeError(f"unexpected URL for {branch}")
                check_response(proxy_port, branch, expected_host)

            run([*cli, "checkout", branches[0], "web"], repo, env)
            check_response(desired_port, branches[0])
            run([*cli, "down", "--branch", branches[0], "web"], repo, env)
            check_response(proxy_port, branches[1], records[1]["hostname"])
            require_stopped(records[0]["pid"])
            run([*cli, "down", "--branch", branches[1], "web"], repo, env)
            require_stopped(records[1]["pid"])
            print("E2E OK")
        finally:
            blocker.close()
            cleanup(repo, env)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
