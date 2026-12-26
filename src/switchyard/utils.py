from __future__ import annotations

import os
import re
import shutil
import signal
import shlex
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


SLUG_RE = re.compile(r"[^a-z0-9]+")


def switchyard_home() -> Path:
    return Path(os.environ.get("SWITCHYARD_HOME", "~/.switchyard")).expanduser()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify(value: str) -> str:
    slug = SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return slug or "default"


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def run(
    args: list[str],
    cwd: Path | None = None,
    check: bool = True,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd) if cwd else None,
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )


def _can_bind(family: socket.AddressFamily, address: tuple) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
    except OSError:
        return False
    return True


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    checks: list[tuple[socket.AddressFamily, tuple]] = []
    if ":" in host:
        checks.append((socket.AF_INET6, (host, port, 0, 0)))
    else:
        checks.append((socket.AF_INET, (host, port)))
        if socket.has_ipv6:
            checks.append((socket.AF_INET6, ("::", port, 0, 0)))
    return all(_can_bind(family, address) for family, address in checks)


def find_free_port(
    preferred: int | None = None,
    host: str = "127.0.0.1",
    start: int = 41000,
    end: int = 49999,
    avoid: Iterable[int] = (),
) -> int:
    avoid_set = set(avoid)
    if preferred and preferred not in avoid_set and port_is_free(preferred, host):
        return preferred
    for port in range(start, end + 1):
        if port not in avoid_set and port_is_free(port, host):
            return port
    raise RuntimeError(f"no free TCP ports found in {start}-{end}")


def track_child(process: subprocess.Popen) -> None:
    # One waiter owns this exact Popen, never another session's PID. Popen.wait
    # serializes waitpid internally. Daemon waiters do not keep a CLI alive,
    # and an idle MCP parent reaps exits without waiting for its next request.
    threading.Thread(target=process.wait, name=f"switchyard-wait-{process.pid}", daemon=True).start()


def pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_identity(pid: int) -> str:
    # All runtime children start a new session. Command lines can legitimately
    # change after exec, but a session leader's PID and start time stay fixed.
    try:
        if pid <= 0 or os.getpgid(pid) != pid:
            return ""
        result = subprocess.run(
            ["ps", "-ww", "-p", str(pid), "-o", "stat=", "-o", "lstart="],
            env={"PATH": os.defpath, "LC_ALL": "C", "TZ": "UTC"},
            text=True,
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return ""
    # A proxy in a different process cannot reap a backend zombie itself.
    fields = result.stdout.strip().split(maxsplit=1)
    if result.returncode or len(fields) != 2 or fields[0].startswith("Z"):
        return ""
    return f"{pid} {fields[1]}"


def process_matches(record: dict[str, object]) -> bool:
    """An argv match alone cannot distinguish a reused PID in another tree."""
    pid = record.get("pid")
    identity = record.get("process_identity")
    return (
        type(pid) is int and 0 < pid <= 2**31 - 1
        and bool(identity) and pid_running(pid) and process_identity(pid) == identity
    )


def group_running(pid: int) -> bool:
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return False
    if pid_running(pid):
        return True
    # The session leader may have exited while a worker ignored SIGTERM.
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_process_group(pid: int, *, identity: str, timeout: float = 5.0) -> bool:
    for sig, grace in ((signal.SIGTERM, timeout), (signal.SIGKILL, 1.0)):
        # A leader can disappear while waiting for TERM. Never escalate
        # against a recycled PID or a group we can no longer identify.
        if not identity or process_identity(pid) != identity:
            return not group_running(pid)
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        deadline = time.monotonic() + grace
        while group_running(pid):
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        else:
            return True
    return False


def tail_lines(path: Path, limit: int = 80) -> list[str]:
    if not path.exists():
        return []
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        block = 4096
        data = b""
        while size > 0 and data.count(b"\n") <= limit:
            read_size = min(block, size)
            size -= read_size
            handle.seek(size)
            data = handle.read(read_size) + data
    lines = data.decode(errors="replace").splitlines()
    return lines[-limit:]


def lines_since(path: Path, offset: int) -> tuple[int, list[str]]:
    if not path.exists():
        return 0, []
    size = path.stat().st_size
    if size < offset:
        offset = 0
    with path.open("rb") as handle:
        handle.seek(offset)
        data = handle.read()
        next_offset = handle.tell()
    return next_offset, data.decode(errors="replace").splitlines()


def recent_error_lines(path: Path, limit: int = 8, scan_lines: int = 200) -> list[str]:
    needles = ("error", "exception", "failed", "traceback", "eaddrinuse", "panic")
    found = []
    for line in tail_lines(path, scan_lines):
        lower = line.lower()
        if any(needle in lower for needle in needles):
            found.append(line)
    return found[-limit:]


def render_command(command: str, values: dict[str, object]) -> str:
    rendered = command
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", shlex.quote(str(value)))
    return rendered


def command_argv(command: str) -> list[str]:
    argv = shlex.split(command)
    if argv and argv[0] == "python" and not shutil.which("python"):
        argv[0] = sys.executable
    return argv


def ensure_dir(path: Path, mode: int | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if mode is not None:
        path.chmod(mode)
    return path


def private_append_binary(path: Path):
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    return os.fdopen(fd, "ab", buffering=0)


def private_write_binary(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    return os.fdopen(fd, "wb", buffering=0)


def src_dir_for_child() -> str:
    return str(Path(__file__).resolve().parents[1])


def child_pythonpath(env: dict[str, str]) -> dict[str, str]:
    next_env = dict(env)
    current = next_env.get("PYTHONPATH")
    src_dir = src_dir_for_child()
    next_env["PYTHONPATH"] = src_dir if not current else f"{src_dir}{os.pathsep}{current}"
    return next_env


def print_table(headers: list[str], rows: list[list[object]]) -> None:
    data = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in data:
        widths = [max(width, len(cell)) for width, cell in zip(widths, row)]
    print("  ".join(header.ljust(width) for header, width in zip(headers, widths)))
    print("  ".join("-" * width for width in widths))
    for row in data:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)))


def fail(message: str, code: int = 1) -> int:
    print(f"error: {message}", file=sys.stderr)
    return code
