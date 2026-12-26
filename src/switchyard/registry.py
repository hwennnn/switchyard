from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import ProjectConfig
from .utils import ensure_dir, group_running, now_iso, process_matches, slugify, switchyard_home


STATE_VERSION = 1


class Registry:
    def __init__(self, home: Path | None = None, create: bool = True) -> None:
        self.home = home or switchyard_home()
        self.create = create
        if create:
            ensure_dir(self.home, 0o700)
            ensure_dir(self.home / "logs", 0o700)
            ensure_dir(self.home / "worktrees", 0o700)
            ensure_dir(self.home / "locks", 0o700)
        self.path = self.home / "state.json"

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": STATE_VERSION, "projects": {}, "project_aliases": {}, "proxies": {}}
        try:
            data = json.loads(self.path.read_text())
        except json.JSONDecodeError:
            if not self.create:
                return {"version": STATE_VERSION, "projects": {}, "project_aliases": {}, "proxies": {}}
            backup = self.path.with_suffix(".corrupt.json")
            self.path.replace(backup)
            return {"version": STATE_VERSION, "projects": {}, "project_aliases": {}, "proxies": {}}
        data.setdefault("version", STATE_VERSION)
        data.setdefault("projects", {})
        data.setdefault("project_aliases", {})
        data.setdefault("proxies", {})
        return data

    def write(self, data: dict[str, Any]) -> None:
        ensure_dir(self.path.parent, 0o700)
        fd, temp_name = tempfile.mkstemp(prefix="state.", suffix=".json", dir=self.path.parent)
        try:
            with open(fd, "w") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
            Path(temp_name).replace(self.path)
        finally:
            Path(temp_name).unlink(missing_ok=True)

    def project_key(self, root: Path) -> str:
        return str(root.resolve())

    def project_dir_name(self, config: ProjectConfig) -> str:
        digest = hashlib.sha256(str(config.root.resolve()).encode()).hexdigest()[:8]
        return f"{config.slug}-{digest}"

    @contextmanager
    def exclusive_lock(self, name: str):
        lock_path = self.home / "locks" / f"{name}.lock"
        ensure_dir(lock_path.parent, 0o700)
        with lock_path.open("w") as lock:
            lock_path.chmod(0o600)
            try:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            except ImportError:
                fcntl = None
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def exclusive_project_lock(self, root: Path):
        digest = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
        with self.exclusive_lock(f"project-{digest}"):
            yield

    @contextmanager
    def exclusive_state_lock(self):
        with self.exclusive_lock("state"):
            yield

    def ensure_project(self, config: ProjectConfig) -> dict[str, Any]:
        with self.exclusive_state_lock():
            data = self.read()
            key = self.project_key(config.root)
            project = data["projects"].setdefault(
                key,
                {
                    "name": config.name,
                    "slug": config.slug,
                    "root": str(config.root),
                    "config": str(config.path),
                    "created_at": now_iso(),
                    "updated_at": now_iso(),
                    "worktrees": {},
                    "services": {},
                    "checkouts": {},
                },
            )
            project.update(
                {
                    "name": config.name,
                    "slug": config.slug,
                    "root": str(config.root),
                    "config": str(config.path),
                    "updated_at": now_iso(),
                }
            )
            project.setdefault("worktrees", {})
            project.setdefault("services", {})
            project.setdefault("checkouts", {})
            self.write(data)
            return project

    def register_project_alias(self, alias: str, root: Path, force: bool = False) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            aliases = data.setdefault("project_aliases", {})
            resolved = str(root.resolve())
            existing = aliases.get(alias)
            if existing and str(Path(str(existing)).expanduser().resolve()) != resolved and not force:
                raise ValueError(
                    f"MCP project alias {alias!r} already points to {existing}; "
                    "use --name for another project or --force to replace it"
                )
            aliases[alias] = resolved
            self.write(data)

    def resolve_project_alias(self, alias: str) -> Path | None:
        root = self.read().get("project_aliases", {}).get(alias)
        if not root:
            return None
        return Path(str(root)).expanduser().resolve()

    def project_aliases(self) -> list[dict[str, str]]:
        aliases = self.read().get("project_aliases", {})
        return [
            {"name": str(name), "root": str(Path(str(root)).expanduser().resolve())}
            for name, root in sorted(aliases.items())
        ]

    def default_worktree_path(self, config: ProjectConfig, branch: str) -> Path:
        branch_slug = slugify(branch)
        if config.worktree_root:
            base = Path(config.worktree_root).expanduser()
            if not base.is_absolute():
                base = config.root / base
            return (base / branch_slug).resolve()
        return (self.home / "worktrees" / self.project_dir_name(config) / branch_slug).resolve()

    def log_path(self, config: ProjectConfig, branch: str, service: str) -> Path:
        path = self.home / "logs" / self.project_dir_name(config) / slugify(branch) / f"{slugify(service)}.log"
        ensure_dir(path.parent, 0o700)
        return path

    def checkout_log_path(self, config: ProjectConfig, branch: str, service: str) -> Path:
        path = self.log_path(config, branch, service)
        return ensure_dir(path.parent / "checkouts", 0o700) / path.name

    def proxy_log_path(self, port: int) -> Path:
        path = self.home / "logs" / "proxy" / f"{port}.log"
        ensure_dir(path.parent, 0o700)
        return path

    def is_log_path(self, path: Path) -> bool:
        try:
            resolved = path.expanduser().resolve()
            logs = (self.home / "logs").expanduser().resolve()
        except OSError:
            return False
        return resolved == logs or resolved.is_relative_to(logs)

    @staticmethod
    def _check_branch(project: dict[str, Any], branch: str) -> None:
        slug = slugify(branch)
        for kind in ("worktrees", "services", "checkouts"):
            for record in project.get(kind, {}).values():
                existing = record.get("branch")
                if existing and existing != branch and slugify(existing) == slug:
                    raise ValueError(f"branch names collide after slugging: {existing} and {branch}")

    def check_branch(self, root: Path, branch: str | None) -> None:
        if branch is not None:
            self._check_branch(self.get_project(root) or {}, branch)

    def upsert_worktree(self, config: ProjectConfig, branch: str, path: Path) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            key = self.project_key(config.root)
            project = data["projects"].setdefault(key, {"worktrees": {}, "services": {}, "checkouts": {}})
            worktrees = project.setdefault("worktrees", {})
            branch_slug = slugify(branch)
            self._check_branch(project, branch)
            worktrees[branch_slug] = {
                "branch": branch,
                "slug": branch_slug,
                "path": str(path.resolve()),
                "updated_at": now_iso(),
            }
            project.update({"name": config.name, "slug": config.slug, "root": str(config.root), "config": str(config.path)})
            self.write(data)

    def get_project(self, root: Path) -> dict[str, Any] | None:
        return self.read()["projects"].get(self.project_key(root))

    def get_worktree(self, root: Path, branch: str) -> dict[str, Any] | None:
        project = self.get_project(root)
        if not project:
            return None
        self._check_branch(project, branch)
        worktrees = project.get("worktrees", {})
        return worktrees.get(slugify(branch))

    def list_worktrees(self, root: Path) -> list[dict[str, Any]]:
        project = self.get_project(root)
        if not project:
            return []
        return list(project.get("worktrees", {}).values())

    def find_worktree_containing(self, cwd: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
        resolved = cwd.resolve()
        for project in self.read()["projects"].values():
            for record in project.get("worktrees", {}).values():
                worktree = Path(str(record.get("path", ""))).resolve()
                if resolved == worktree or resolved.is_relative_to(worktree):
                    return project, record
        return None

    def service_key(self, branch: str, service: str) -> str:
        return f"{slugify(branch)}::{slugify(service)}"

    def upsert_service(self, config: ProjectConfig, record: dict[str, Any]) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            key = self.project_key(config.root)
            project = data["projects"].setdefault(key, {"worktrees": {}, "services": {}, "checkouts": {}})
            project.update({"name": config.name, "slug": config.slug, "root": str(config.root), "config": str(config.path)})
            self._check_branch(project, record["branch"])
            project.setdefault("services", {})[self.service_key(record["branch"], record["service"])] = record
            self.write(data)

    def remove_service(self, root: Path, branch: str, service: str) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            project = data["projects"].get(self.project_key(root))
            if project:
                self._check_branch(project, branch)
                project.get("services", {}).pop(self.service_key(branch, service), None)
            self.write(data)

    def services(self, root: Path | None = None, branch: str | None = None) -> list[dict[str, Any]]:
        data = self.read()
        records: list[dict[str, Any]] = []
        projects = data["projects"]
        selected = [projects.get(self.project_key(root))] if root else projects.values()
        for project in selected:
            if not project:
                continue
            for record in project.get("services", {}).values():
                if branch is not None and record.get("branch") != branch:
                    continue
                records.append(record)
        return records

    def reserved_ports(self) -> set[int]:
        """Include children that have been launched but have not bound yet."""
        data = self.read()
        # An unverifiable group may still own a listener. Keep its reservation
        # even though it is ineligible for routing or signalling.
        ports = {int(port) for port, record in data["proxies"].items() if group_running(record.get("pid"))}
        for project in data["projects"].values():
            for kind, field in (("services", "port"), ("checkouts", "listen_port")):
                for record in project.get(kind, {}).values():
                    if group_running(record.get("pid")):
                        ports.add(int(record[field]))
                        # A surviving forwarder must never expose a new owner
                        # of its old backend port after a crash.
                        if kind == "checkouts" and record.get("target_port"):
                            ports.add(int(record["target_port"]))
        return ports

    def find_service(self, root: Path, service: str, branch: str) -> dict[str, Any] | None:
        key = self.service_key(branch, service)
        project = self.get_project(root)
        if not project:
            return None
        self._check_branch(project, branch)
        return project.get("services", {}).get(key)

    def find_route(self, host: str, listener_port: int | None = None) -> dict[str, Any] | None:
        # The Host header's optional port is client input. Only the actual
        # listening socket can select between proxies sharing this registry.
        hostname = host.split(":", 1)[0].lower().rstrip(".")
        if not hostname:
            return None
        match = None
        for record in self.services():
            if str(record.get("hostname", "")).lower().rstrip(".") != hostname:
                continue
            backend_port = record.get("port")
            if type(backend_port) is not int or not 1 <= backend_port <= 65535:
                continue
            try:
                url = urlsplit(str(record.get("url", "")))
                if url.scheme not in ("http", "https") or url.username is not None:
                    continue
                if not url.hostname or url.hostname.rstrip(".") != hostname or url.netloc.endswith(":"):
                    continue
                port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
            except ValueError:
                continue
            if not port or (listener_port is not None and port != listener_port):
                continue
            if not process_matches(record):
                continue
            if match is not None:
                return None
            match = record
        return match

    def upsert_checkout(self, config: ProjectConfig, record: dict[str, Any]) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            key = self.project_key(config.root)
            project = data["projects"].setdefault(key, {"worktrees": {}, "services": {}, "checkouts": {}})
            project.update({"name": config.name, "slug": config.slug, "root": str(config.root), "config": str(config.path)})
            self._check_branch(project, record["branch"])
            project.setdefault("checkouts", {})[self.service_key(record["branch"], record["service"])] = record
            self.write(data)

    def checkouts(self, root: Path, branch: str | None = None) -> list[dict[str, Any]]:
        project = self.get_project(root)
        if not project:
            return []
        records = list(project.get("checkouts", {}).values())
        if branch is not None:
            return [record for record in records if record.get("branch") == branch]
        return records

    def find_checkout(self, root: Path, service: str, branch: str) -> dict[str, Any] | None:
        project = self.get_project(root)
        if not project:
            return None
        self._check_branch(project, branch)
        return project.get("checkouts", {}).get(self.service_key(branch, service))

    def remove_checkout(self, root: Path, branch: str, service: str) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            project = data["projects"].get(self.project_key(root))
            if project:
                self._check_branch(project, branch)
                project.get("checkouts", {}).pop(self.service_key(branch, service), None)
            self.write(data)

    def set_proxy(self, port: int, record: dict[str, Any]) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            data.setdefault("proxies", {})[str(port)] = record
            self.write(data)

    def get_proxy(self, port: int) -> dict[str, Any] | None:
        return self.read().get("proxies", {}).get(str(port))

    def remove_proxy(self, port: int) -> None:
        with self.exclusive_state_lock():
            data = self.read()
            data.setdefault("proxies", {}).pop(str(port), None)
            self.write(data)
