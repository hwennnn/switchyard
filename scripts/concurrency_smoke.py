from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit


REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHONPATH = str(REPO_ROOT / "src")


def run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=str(cwd), env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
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


def expect_exited(pid: int) -> None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return
    raise RuntimeError(f"runtime process {pid} survived shutdown")


def expect_branch(record: dict, proxy_port: int) -> None:
    branch = record["branch"]
    url = urlsplit(record["url"])
    if url.port != proxy_port or url.hostname != record["hostname"]:
        raise RuntimeError(f"wrong URL for {branch}")
    for port in (record["port"], proxy_port):
        deadline = time.monotonic() + 10
        while True:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
            try:
                connection.request("GET", "/", headers={"Host": url.netloc})
                response = connection.getresponse()
                if response.status == 200:
                    if response.read().decode() != branch:
                        raise RuntimeError(f"wrong branch served for {branch}")
                    break
            except OSError:
                pass
            finally:
                connection.close()
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{branch} did not become ready on {port}")
            time.sleep(0.05)
    if Path(record["log_file"]).read_text().splitlines() != [branch]:
        raise RuntimeError(f"unexpected log for {branch}")


def cleanup(repo: Path, env: dict[str, str], procs: list[subprocess.Popen[str]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
    for branch in ["feature/one", "feature/two"]:
        subprocess.run(
            [sys.executable, "-m", "switchyard", "down", "--branch", branch],
            cwd=repo,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    subprocess.run(
        [sys.executable, "-m", "switchyard", "proxy", "stop"],
        cwd=repo,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="switchyard-concurrency-") as temp:
        temp_path = Path(temp)
        repo = temp_path / "repo"
        home = temp_path / "home"
        repo.mkdir()
        env = {
            "PATH": os.environ["PATH"],
            "HOME": temp,
            "GIT_CONFIG_NOSYSTEM": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        env["PYTHONPATH"] = PYTHONPATH
        env["SWITCHYARD_HOME"] = str(home)
        procs: list[subprocess.Popen[str]] = []
        runtime_pids: set[int] = set()

        try:
            cli = [sys.executable, "-m", "switchyard"]
            proxy_port = free_port()
            run(["git", "init"], repo, env)
            run(["git", "config", "user.email", "switchyard@example.test"], repo, env)
            run(["git", "config", "user.name", "Switchyard Test"], repo, env)

            (repo / "app.py").write_text(
                """
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import time

branch = os.environ["SWITCHYARD_BRANCH"]
print(branch, flush=True)
# Neither backend binds until both service processes have reached this point.
home = Path(os.environ["SWITCHYARD_HOME"])
(home / os.environ["SWITCHYARD_BRANCH_SLUG"]).touch()
deadline = time.monotonic() + 10
while not all((home / name).exists() for name in ("feature-one", "feature-two")):
    if time.monotonic() >= deadline:
        raise RuntimeError("peer never started")
    time.sleep(0.05)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = os.environ.get("SWITCHYARD_BRANCH", "").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, fmt, *args):
        return

ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""
            )
            dynamic_start = free_port()
            preferred = free_port()
            while preferred == proxy_port:
                preferred = free_port()
            while dynamic_start in (proxy_port, preferred):
                dynamic_start = free_port()
            (repo / "switchyard.toml").write_text(
                f"""
[project]
name = "parallel"

[proxy]
host = "127.0.0.1"
port = {proxy_port}

[ports]
start = {dynamic_start}
end = {dynamic_start}

[env]
link = []
copy = []

[services.web]
command = "{sys.executable} app.py"
port = {preferred}
"""
            )
            run(["git", "add", "."], repo, env)
            run(["git", "commit", "-m", "initial"], repo, env)
            run([sys.executable, "-m", "switchyard", "create", "feature/one"], repo, env)
            run([sys.executable, "-m", "switchyard", "create", "feature/two"], repo, env)

            procs = [
                subprocess.Popen(
                    [sys.executable, "-m", "switchyard", "up", branch, "web"],
                    cwd=str(repo),
                    env=env,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                for branch in ("feature/one", "feature/two")
            ]
            for proc in procs:
                stdout, stderr = proc.communicate(timeout=20)
                if proc.returncode:
                    print(stdout)
                    print(stderr)
                    return proc.returncode

            def running():
                status = json.loads(run([*cli, "status", "--json"], repo, env).stdout)
                runtime_pids.update(r["pid"] for r in status["services"])
                return {r["branch"]: r for r in status["services"] if r["status"] == "running"}

            first = running()
            one, two = first["feature/one"], first["feature/two"]
            for field in ("worktree", "port", "pid", "url", "log_file"):
                if one[field] == two[field]:
                    raise RuntimeError(f"branches share {field}")
            for record in first.values():
                expect_branch(record, proxy_port)

            run([*cli, "down", "--branch", "feature/one"], repo, env)
            expect_exited(one["pid"])
            if running() != {"feature/two": two}:
                raise RuntimeError("scoped shutdown changed the other branch")
            expect_branch(two, proxy_port)
            run([*cli, "up", "feature/one", "web"], repo, env)
            restarted = running()
            if restarted["feature/two"] != two or restarted["feature/one"]["pid"] == one["pid"]:
                raise RuntimeError("unexpected restart scope")
            for record in restarted.values():
                expect_branch(record, proxy_port)
            state = json.loads((home / "state.json").read_text())
            runtime_pids.update(r["pid"] for r in state["proxies"].values())
        finally:
            cleanup(repo, env, procs)
            if (home / "state.json").exists():
                state = json.loads((home / "state.json").read_text())
                if state["proxies"] or any(p["services"] for p in state["projects"].values()):
                    raise RuntimeError("cleanup left registered children")
            for pid in runtime_pids:
                expect_exited(pid)
        print("CONCURRENCY OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
