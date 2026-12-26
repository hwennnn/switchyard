from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from .config import ProjectConfig, ServiceConfig
from .envsync import env_source_warnings
from .gittools import GitError, ImplicitCheckout, verify_start_target
from .registry import Registry
from .utils import (
    child_pythonpath,
    command_argv,
    find_free_port,
    group_running,
    now_iso,
    port_is_free,
    process_identity,
    process_matches,
    track_child,
    pid_running,
    private_append_binary,
    private_write_binary,
    recent_error_lines,
    render_command,
    slugify,
    stop_process_group,
    tail_lines,
)


def service_hostname(config: ProjectConfig, branch: str, service: str) -> str:
    return f"{slugify(service)}.{slugify(branch)}.{config.slug}.{config.proxy.tld}".lower()


def service_url(config: ProjectConfig, branch: str, service: str) -> str:
    return f"http://{service_hostname(config, branch, service)}:{config.proxy.port}"


def proxy_health_info(port: int, host: str = "127.0.0.1") -> dict[str, object] | None:
    conn = http.client.HTTPConnection(host, port, timeout=0.5)
    try:
        conn.request("GET", "/__switchyard/health")
        response = conn.getresponse()
        body = response.read()
        if response.status != 200:
            return None
        try:
            data = json.loads(body.decode())
        except Exception:
            data = {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return None
    finally:
        conn.close()


def proxy_health(port: int, host: str = "127.0.0.1") -> bool:
    return proxy_health_info(port, host) is not None


class StopError(RuntimeError):
    """Ordered outcomes of a shutdown that left at least one target unresolved."""

    def __init__(self, messages: list[str]):
        self.messages = list(messages)
        super().__init__("\n".join(self.messages))


def _managed_running(record: dict[str, object]) -> bool:
    """Do not replace or remove a record while its group may still be active."""
    if record.get("process_identity") and process_matches(record):
        return True
    pid = record.get("pid")
    if group_running(pid):
        # An observed, different birth time proves this PID was reused.
        if record.get("process_identity") and pid_running(pid):
            current = process_identity(pid)
            if current and current != record["process_identity"]:
                return False
        raise RuntimeError(
            f"cannot verify ownership of process group {pid}; registry entry retained. "
            "Inspect the group and stop its remaining workers manually before retrying."
        )
    return False


@contextmanager
def _defer_termination():
    # Defer ordinary termination through publication without changing the
    # child's signal mask or replacing application-installed signal handlers.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = None
    previous = {}

    def defer(signum, frame):
        nonlocal pending
        pending = pending or signum

    try:
        for sig, handler in ((signal.SIGTERM, signal.SIG_DFL), (signal.SIGINT, signal.default_int_handler)):
            if signal.getsignal(sig) == handler:
                previous[sig] = signal.signal(sig, defer)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if pending is not None:
            signal.raise_signal(pending)


@contextmanager
def _launch(argv: list[str], log, env: dict[str, str], cwd: Path | None = None):
    """Keep responsibility for the child until its registry write succeeds."""
    with log, _defer_termination():
        process = subprocess.Popen(
            argv, cwd=str(cwd) if cwd else None, stdout=log, stderr=log,
            stdin=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        identity = ""
        try:
            track_child(process)
            identity = process_identity(process.pid)
            if not identity:
                raise RuntimeError(f"could not establish ownership of launched process {process.pid}")
            yield {"pid": process.pid, "process_identity": identity}
        except BaseException as exc:
            if identity:
                stopped = stop_process_group(process.pid, identity=identity)
            else:
                # Waiter startup or identity capture failed. Popen still owns
                # this direct child, but we have no authority over its group.
                try:
                    process.kill()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as cleanup:
                    raise RuntimeError(
                        f"{exc}; could not reap child {process.pid}: {cleanup}. "
                        "Inspect the process group before retrying."
                    ) from exc
                stopped = not group_running(process.pid)
            if not stopped:
                raise RuntimeError(
                    f"{exc}; launch failed and process group {process.pid} may still have workers. "
                    "Inspect group membership and stop only verified workers before retrying."
                ) from exc
            raise


def ensure_proxy(config: ProjectConfig, registry: Registry) -> str:
    with registry.exclusive_lock(f"proxy-{config.proxy.port}"), registry.exclusive_lock("ports"):
        return _ensure_proxy_locked(config, registry)


def _ensure_proxy_locked(config: ProjectConfig, registry: Registry) -> str:
    port, host = config.proxy.port, config.proxy.host
    expected_home = str(registry.home.expanduser().resolve())

    def healthy() -> bool:
        health = proxy_health_info(port, host)
        return bool(
            health and health.get("ok") is True and health.get("name") == "switchyard-proxy"
            and health.get("registry_home") == expected_home
        )

    existing = registry.get_proxy(port)
    if existing and _managed_running(existing):
        if healthy() and process_matches(existing):
            return "proxy already running"
        raise RuntimeError(f"registered proxy on {host}:{port} is unhealthy; stop it before retrying")
    if existing:
        registry.remove_proxy(port)
    if port in registry.reserved_ports():
        raise RuntimeError(f"proxy port {port} is reserved by another runtime")
    if not port_is_free(port, host):
        raise RuntimeError(f"proxy port {port} is occupied by a Switchyard proxy or another listener")

    log_path = registry.proxy_log_path(port)
    argv = [
        sys.executable, "-m", "switchyard", "proxy", "serve",
        "--host", host, "--port", str(port), "--home", expected_home,
    ]
    env = child_pythonpath(os.environ)
    env.pop("SWITCHYARD_FORWARD_IDENTITY", None)
    with _launch(argv, private_append_binary(log_path), env) as child:
        for _ in range(20):
            if not process_matches(child):
                break
            if healthy():
                if not process_matches(child):
                    break
                registry.set_proxy(port, {
                    **child, "host": host, "port": port, "log_file": str(log_path), "started_at": now_iso(),
                })
                return f"started proxy on {host}:{port}"
            time.sleep(0.1)
        raise RuntimeError(f"proxy failed to bind or verify {host}:{port}; check {log_path}")


def stop_proxy(config: ProjectConfig, registry: Registry) -> bool:
    with registry.exclusive_lock(f"proxy-{config.proxy.port}"):
        record = registry.get_proxy(config.proxy.port)
        if not record:
            return True
        if _managed_running(record) and not stop_process_group(record["pid"], identity=record["process_identity"]):
            return False
        registry.remove_proxy(config.proxy.port)
        return True


def service_and_checkout_status(
    service: dict[str, object], checkout: dict[str, object] | None = None,
) -> tuple[bool, bool]:
    """Verify both sides of one mapping without reusing results across reads."""
    if not process_matches(service):
        return False, False
    if not checkout:
        return True, False
    host = service.get("backend_host", "127.0.0.1")
    verified = (
        checkout.get("branch") == service.get("branch")
        and checkout.get("service") == service.get("service")
        and checkout.get("listen_host") == host
        and checkout.get("listen_port") == service.get("desired_port")
        and checkout.get("target_host") == host
        and checkout.get("target_port") == service.get("port")
        and process_matches(checkout)
    )
    return True, verified


def checkout_matches(checkout: dict[str, object], service: dict[str, object]) -> bool:
    return service_and_checkout_status(service, checkout)[1]


def _clear_checkout(config: ProjectConfig, registry: Registry, branch: str, service: str) -> None:
    if registry.find_checkout(config.root, service, branch):
        _stop_checkouts_locked(config, registry, branch, [service])


def validate_services(selected: list[str] | None) -> None:
    if any(not name.strip() for name in selected or ()):
        raise ValueError("service must not be blank")


def start_checkouts(
    config: ProjectConfig,
    registry: Registry,
    branch: str,
    selected: list[str] | None = None,
) -> list[str]:
    validate_services(selected)
    with registry.exclusive_project_lock(config.root), registry.exclusive_lock("ports"):
        registry.check_branch(config.root, branch)
        return _start_checkouts_locked(config, registry, branch, selected)


def _start_checkouts_locked(
    config: ProjectConfig,
    registry: Registry,
    branch: str,
    selected: list[str] | None = None,
) -> list[str]:
    messages: list[str] = []
    selected_slugs = {slugify(item) for item in selected} if selected else None
    records = hydrate_status(registry.services(config.root, branch), registry)
    for record in records:
        service_name = str(record.get("service"))
        if selected_slugs and service_name not in selected_slugs:
            continue
        if record.get("status") != "running":
            _managed_running(record)  # Refuse to treat unverifiable live groups as stopped.
            messages.append(f"{service_name} is not running for {branch}")
            continue
        desired = record.get("desired_port")
        if not desired:
            messages.append(f"{service_name} has no canonical port configured")
            continue
        desired_port = int(desired)
        actual_port = int(record["port"])
        if desired_port == actual_port:
            messages.append(f"{service_name} already owns canonical port {desired_port}")
            continue

        existing = registry.find_checkout(config.root, service_name, branch)
        if existing and checkout_matches(existing, record):
            messages.append(f"{service_name} checkout already running on canonical port {desired_port}")
            continue
        if existing:
            _clear_checkout(config, registry, branch, service_name)
        if desired_port in registry.reserved_ports() or not port_is_free(
            desired_port, str(record.get("backend_host", "127.0.0.1"))
        ):
            messages.append(f"{service_name} cannot bind canonical port {desired_port}; something else owns it")
            continue

        if not process_matches(record):
            raise RuntimeError(f"cannot verify ownership of backend for {service_name}")
        log_path = registry.checkout_log_path(config, branch, service_name)
        env = child_pythonpath(os.environ)
        env["SWITCHYARD_FORWARD_IDENTITY"] = json.dumps({
            "pid": record["pid"], "process_identity": record["process_identity"],
        })
        checkout_command = [
            sys.executable,
            "-m",
            "switchyard",
            "forward",
            "serve",
            "--host",
            str(record.get("backend_host", "127.0.0.1")),
            "--port",
            str(desired_port),
            "--target-host",
            str(record.get("backend_host", "127.0.0.1")),
            "--target-port",
            str(actual_port),
        ]
        with _launch(checkout_command, private_write_binary(log_path), env) as child:
            registry.upsert_checkout(
                config,
                {
                    "project": config.name,
                    "branch": record["branch"],
                    "branch_slug": slugify(branch),
                    "service": service_name,
                    **child,
                    "command": " ".join(checkout_command),
                    "listen_host": str(record.get("backend_host", "127.0.0.1")),
                    "listen_port": desired_port,
                    "target_host": str(record.get("backend_host", "127.0.0.1")),
                    "target_port": actual_port,
                    "log_file": str(log_path),
                    "started_at": now_iso(),
                },
            )
        messages.append(f"checked out {service_name}: localhost:{desired_port} -> :{actual_port}")
    if not messages:
        messages.append("no matching running services to checkout")
    return messages


def stop_checkouts(
    config: ProjectConfig,
    registry: Registry,
    branch: str | None = None,
    selected: list[str] | None = None,
) -> list[str]:
    validate_services(selected)
    with registry.exclusive_project_lock(config.root):
        registry.check_branch(config.root, branch)
        return _stop_checkouts_locked(config, registry, branch, selected)


def _stop_checkouts_locked(
    config: ProjectConfig,
    registry: Registry,
    branch: str | None = None,
    selected: list[str] | None = None,
) -> list[str]:
    return _stop_targets(config, registry, registry.checkouts(config.root, branch), selected, checkout=True)


def _stop_one(config: ProjectConfig, registry: Registry, record: dict, *, checkout: bool) -> str:
    service = str(record["service"])
    branch = str(record["branch"])
    if _managed_running(record) and not stop_process_group(record["pid"], identity=record["process_identity"]):
        target = f"checkout for {service}" if checkout else service
        raise RuntimeError(f"could not stop {target} pid {record['pid']}; registry entry retained")
    if checkout:
        registry.remove_checkout(config.root, branch, service)
        return f"unchecked {service} from canonical port {record.get('listen_port')}"
    registry.remove_service(config.root, branch, service)
    return f"stopped {service}"


def _stop_targets(
    config: ProjectConfig, registry: Registry, records: list[dict], selected: list[str] | None, *, checkout: bool,
) -> list[str]:
    selected_slugs = {slugify(item) for item in selected} if selected else None
    messages = []
    outcomes = []
    failed = False
    for record in records:
        name, branch = str(record["service"]), str(record["branch"])
        if selected_slugs and name not in selected_slugs:
            continue
        try:
            if not checkout:
                forwarder = registry.find_checkout(config.root, name, branch)
                if forwarder:
                    # Never leave a forwarding port pointing at a stopped service.
                    _stop_one(config, registry, forwarder, checkout=True)
            result = _stop_one(config, registry, record, checkout=checkout)
            messages.append(result)
        except (RuntimeError, OSError) as exc:
            failed = True
            result = str(exc)
        outcomes.append(f"{branch}/{name}: {result}")
    if failed:
        raise StopError(outcomes)
    return messages or ["no matching checkouts" if checkout else "no matching running services"]


def build_service_record(
    config: ProjectConfig,
    service: ServiceConfig,
    branch: str,
    worktree: Path,
    port: int,
    command: str,
    log_path: Path,
    pid: int,
) -> dict[str, object]:
    hostname = service_hostname(config, branch, service.name)
    return {
        "project": config.name,
        "project_slug": config.slug,
        "project_root": str(config.root),
        "branch": branch,
        "branch_slug": slugify(branch),
        "service": service.name,
        "pid": pid,
        "command": command,
        "desired_port": service.port,
        "port": port,
        "backend_host": service.host,
        "hostname": hostname,
        "url": service_url(config, branch, service.name),
        "worktree": str(worktree),
        "log_file": str(log_path),
        "started_at": now_iso(),
    }


def start_services(
    config: ProjectConfig,
    registry: Registry,
    branch: str,
    worktree: Path,
    selected: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    *, implicit: ImplicitCheckout | None = None,
) -> list[str]:
    validate_services(selected)
    with registry.exclusive_project_lock(config.root):
        registry.check_branch(config.root, branch)
        return _start_services_locked(config, registry, branch, worktree, selected, extra_env, implicit=implicit)


def _start_services_locked(
    config: ProjectConfig,
    registry: Registry,
    branch: str,
    worktree: Path,
    selected: list[str] | None = None,
    extra_env: dict[str, str] | None = None,
    *, implicit: ImplicitCheckout | None = None,
) -> list[str]:
    selected_slugs = {slugify(item) for item in selected} if selected else set(config.services)
    unknown = sorted(selected_slugs - set(config.services))
    if unknown:
        raise ValueError(f"unknown service(s): {', '.join(unknown)}")

    proxy_message = ensure_proxy(config, registry)
    # Different projects share the same TCP namespace. Keep the allocation
    # snapshot locked until every launched child has a published reservation.
    with registry.exclusive_lock("ports"):
        return [proxy_message, *_launch_services(config, registry, branch, worktree, selected_slugs, extra_env, implicit)]


def _launch_services(
    config: ProjectConfig, registry: Registry, branch: str, worktree: Path,
    selected_slugs: set[str], extra_env: dict[str, str] | None, implicit: ImplicitCheckout | None,
) -> list[str]:
    messages: list[str] = []
    allocated: dict[str, int] = {}
    # Stop obsolete forwarders before reassigning a crashed backend's port.
    for checkout in registry.checkouts(config.root, branch):
        name = str(checkout["service"])
        if name in selected_slugs:
            service_record = registry.find_service(config.root, name, branch)
            if not service_record or not checkout_matches(checkout, service_record):
                _clear_checkout(config, registry, branch, name)
    avoid = registry.reserved_ports()
    peer_ports: dict[str, int] = {}

    for service_name, service in config.services.items():
        if service_name not in selected_slugs:
            continue
        existing = registry.find_service(config.root, service_name, branch)
        if existing and _managed_running(existing):
            messages.append(f"{service_name} already running at {existing.get('url')}")
            continue
        port = find_free_port(service.port, service.host, config.ports.start, config.ports.end, avoid.union(allocated.values()))
        allocated[service_name] = port

    urls = {name: service_url(config, branch, name) for name in allocated}
    for record in registry.services(config.root, branch):
        service_name = str(record.get("service"))
        if service_name not in config.services:
            continue
        if not process_matches(record):
            continue
        if record.get("url") and record.get("port"):
            urls.setdefault(service_name, str(record["url"]))
            peer_ports[service_name] = int(record["port"])
    peer_ports.update(allocated)

    for service_name, port in allocated.items():
        service = config.services[service_name]
        url = service_url(config, branch, service_name)
        values = {
            "port": port,
            "host": service.host,
            "url": url,
            "service": service_name,
            "branch": branch,
            "branch_slug": slugify(branch),
            "project": config.name,
            "project_slug": config.slug,
        }
        for key, value in (extra_env or {}).items():
            values.setdefault(key.lower(), value)
        for other_name, other_url in urls.items():
            placeholder_names = {other_name, other_name.replace("-", "_")}
            for placeholder_name in placeholder_names:
                values[f"{placeholder_name}_url"] = other_url
                if other_name in peer_ports:
                    values[f"{placeholder_name}_port"] = peer_ports[other_name]
        command = render_command(service.command, values)
        log_path = registry.log_path(config, branch, service_name)
        env = os.environ.copy()
        env.update(extra_env or {})
        env.update(service.env)
        env.pop("SWITCHYARD_FORWARD_IDENTITY", None)
        env.update(
            {
                "PORT": str(port),
                "HOST": service.host,
                "CANONICAL_PORT": str(service.port or port),
                "SWITCHYARD": "1",
                "SWITCHYARD_PROJECT": config.name,
                "SWITCHYARD_PROJECT_SLUG": config.slug,
                "SWITCHYARD_BRANCH": branch,
                "SWITCHYARD_BRANCH_SLUG": slugify(branch),
                "SWITCHYARD_SERVICE": service_name,
                "SWITCHYARD_PORT": str(port),
                "SWITCHYARD_URL": url,
            }
        )
        for other_name, other_url in urls.items():
            env_name = other_name.upper().replace("-", "_")
            env[f"SWITCHYARD_{env_name}_URL"] = other_url
            if other_name in peer_ports:
                env[f"SWITCHYARD_{env_name}_PORT"] = str(peer_ports[other_name])

        # The checkout may have changed during lock acquisition, proxy startup
        # or an earlier service launch in the same batch.
        if implicit is None:
            verify_start_target(config.root, worktree, branch)
        elif worktree != config.root or ImplicitCheckout.capture(worktree) != implicit:
            raise GitError(f"checkout changed during startup at {worktree}; retry from the intended checkout")
        with _launch(command_argv(command), private_write_binary(log_path), env, worktree) as child:
            record = build_service_record(config, service, branch, worktree, port, command, log_path, child["pid"])
            registry.upsert_service(config, {**record, **child})
        messages.append(f"started {service_name} on :{port} -> {url}")

    return messages


def stop_services(
    config: ProjectConfig,
    registry: Registry,
    branch: str | None = None,
    selected: list[str] | None = None,
) -> list[str]:
    validate_services(selected)
    with registry.exclusive_project_lock(config.root):
        registry.check_branch(config.root, branch)
        return _stop_services_locked(config, registry, branch, selected)


def _stop_services_locked(
    config: ProjectConfig,
    registry: Registry,
    branch: str | None = None,
    selected: list[str] | None = None,
) -> list[str]:
    return _stop_targets(config, registry, registry.services(config.root, branch), selected, checkout=False)


def hydrate_status(records: list[dict[str, object]], registry: Registry | None = None) -> list[dict[str, object]]:
    hydrated = []
    for record in records:
        next_record = dict(record)
        running = process_matches(record)
        next_record["status"] = "running" if running else "stale"
        log_file = Path(str(next_record.get("log_file", "")))
        next_record["recent_errors"] = recent_error_lines(log_file) if not registry or registry.is_log_path(log_file) else []
        hydrated.append(next_record)
    return hydrated


def hydrate_checkouts(records: list[dict[str, object]], registry: Registry | None = None) -> list[dict[str, object]]:
    return hydrate_status(records, registry)


def brief_for(config: ProjectConfig, registry: Registry, branch: str | None, changed_files: list[str]) -> dict[str, object]:
    records = hydrate_status(registry.services(config.root, branch), registry)
    checkouts = hydrate_checkouts(registry.checkouts(config.root, branch), registry)
    for checkout in checkouts:
        if checkout["status"] == "running":
            service = registry.find_service(config.root, str(checkout["service"]), str(checkout["branch"]))
            if not service or not checkout_matches(checkout, service):
                checkout["status"] = "stale"
    errors = []
    for record in records:
        for line in record.get("recent_errors", []):
            errors.append({"service": record.get("service"), "line": line})
    for record in checkouts:
        for line in record.get("recent_errors", []):
            errors.append({"service": record.get("service"), "line": line})
    return {
        "project": config.name,
        "project_root": str(config.root),
        "branch": branch,
        "configured_services": sorted(config.services),
        "configured_profiles": sorted(config.profiles),
        "services": [
            {
                "service": record.get("service"),
                "branch": record.get("branch"),
                "status": record.get("status"),
                "url": record.get("url"),
                "port": record.get("port"),
                "log_file": record.get("log_file"),
            }
            for record in records
        ],
        "checkouts": [
            {
                "service": record.get("service"),
                "branch": record.get("branch"),
                "status": record.get("status"),
                "listen_host": record.get("listen_host"),
                "listen_port": record.get("listen_port"),
                "target_host": record.get("target_host"),
                "target_port": record.get("target_port"),
                "log_file": record.get("log_file"),
            }
            for record in checkouts
        ],
        "changed_files": changed_files[:50],
        "env_warnings": env_source_warnings(config.root, config.env),
        "recent_errors": errors[:20],
    }


def format_log_tail(log_path: Path, lines: int) -> str:
    return "\n".join(tail_lines(log_path, lines))
