from __future__ import annotations

from pathlib import Path

from .config import ProjectConfig
from .envsync import preflight_env_files, sync_env_files
from .registry import Registry
from .utils import command_exists, run


class GitError(RuntimeError):
    pass


def require_git() -> None:
    if not command_exists("git"):
        raise GitError("git is required but was not found on PATH")


def repo_root(cwd: Path) -> Path:
    require_git()
    result = run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, check=False)
    if result.returncode != 0:
        raise GitError("current directory is not inside a git repository")
    return Path(result.stdout.strip()).resolve()


def current_branch(cwd: Path) -> str:
    result = run(["git", "branch", "--show-current"], cwd=cwd, check=False)
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or "could not read current branch")
    branch = result.stdout.strip()
    if branch:
        return branch
    result = run(["git", "rev-parse", "--short", "HEAD"], cwd=cwd, check=False)
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or "could not read current commit")
    return result.stdout.strip() or "detached"


def branch_exists(repo: Path, branch: str) -> bool:
    result = run(["git", "show-ref", "--verify", f"refs/heads/{branch}"], cwd=repo, check=False)
    return result.returncode == 0


def create_worktree(repo: Path, path: Path, branch: str, base: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise GitError(f"worktree path already exists: {path}; choose an empty directory with --path")
    if branch_exists(repo, branch):
        args = ["git", "worktree", "add", str(path), branch]
    else:
        args = ["git", "worktree", "add", "-b", branch, str(path)]
        if base:
            args.append(base)
    result = run(args, cwd=repo, check=False)
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or "git worktree add failed")


def _git_common_dir(path: Path) -> Path | None:
    result = run(["git", "rev-parse", "--git-common-dir"], cwd=path, check=False)
    if result.returncode:
        if any((parent / ".git").exists() for parent in (path, *path.parents)):
            raise GitError(f"cannot verify Git repository at {path}")
        return None
    return (path / result.stdout.rstrip("\n")).resolve()


def _verify_start_target(root: Path, path: Path, branch: str) -> None:
    if not path.is_dir():
        raise GitError(f"worktree does not exist: {path}; run `switchyard create {branch}` first")
    common = _git_common_dir(root)
    target_common = _git_common_dir(path)
    if common is None and target_common is None:
        return
    if common != target_common or repo_root(path) != path:
        raise GitError(f"not a worktree of {root}: {path}; check `git worktree list`")
    # A copied .git file can point at another worktree's metadata. Check the
    # project-side path as well as the candidate's own HEAD and common dir.
    listing = run(["git", "worktree", "list", "--porcelain", "-z"], cwd=root, check=False)
    if listing.returncode or f"worktree {path}" not in listing.stdout.split("\0"):
        raise GitError(f"Git does not list {path} as a worktree of {root}; check `git worktree list`")
    head = run(["git", "symbolic-ref", "--quiet", "HEAD"], cwd=path, check=False)
    if head.returncode or head.stdout.rstrip("\n") != f"refs/heads/{branch}":
        raise GitError(f"worktree {path} is not on branch {branch}; check `git worktree list`")


def _exact_worktree(config: ProjectConfig, registry: Registry, branch: str) -> dict | None:
    record = registry.get_worktree(config.root, branch)
    if record and record["branch"] != branch:
        raise ValueError(f"branch names collide after slugging: {record['branch']} and {branch}")
    return record


def resolve_branch_and_worktree(
    config: ProjectConfig, registry: Registry, branch: str | None, cwd: Path, *, for_start: bool = False
) -> tuple[str, Path]:
    if branch is not None:
        if not branch.strip():
            raise ValueError("branch must not be blank")
        record = _exact_worktree(config, registry, branch)
        path = Path(record["path"]) if record else registry.default_worktree_path(config, branch)
    else:
        registered = registry.find_worktree_containing(cwd)
        if registered and Path(registered[0]["root"]).resolve() == config.root:
            record = registered[1]
            branch, path = record["branch"], Path(record["path"])
        else:
            try:
                branch = current_branch(config.root)
            except GitError:
                branch = "current"
            # Omission selects this checkout, never another directory with a matching slug.
            _exact_worktree(config, registry, branch)
            return branch, config.root
    path = path.resolve()
    if for_start:
        _verify_start_target(config.root, path, branch)
    return branch, path


def create_project_worktree(
    config: ProjectConfig, registry: Registry, branch: str, path: Path,
    base: str | None = None, force_env: bool = False,
) -> list[str]:
    _exact_worktree(config, registry, branch)
    preflight_env_files(config.root, path, config.env)
    create_worktree(config.root, path, branch, base)
    # Git has created a real checkout. Keep it discoverable even if env sync is interrupted.
    try:
        registry.upsert_worktree(config, branch, path)
    except Exception as exc:
        raise GitError(f"created worktree at {path} but registration failed: {exc}") from exc
    try:
        return sync_env_files(config.root, path, config.env, force=force_env)
    except Exception as exc:
        raise GitError(f"registered worktree at {path} but env sync failed: {exc}; check env files before starting") from exc


def status_short(cwd: Path) -> list[str]:
    result = run(["git", "status", "--short"], cwd=cwd, check=False)
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


def append_info_exclude(repo: Path, pattern: str) -> None:
    git_dir_result = run(["git", "rev-parse", "--git-common-dir"], cwd=repo, check=False)
    if git_dir_result.returncode != 0:
        return
    git_dir = Path(git_dir_result.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (repo / git_dir).resolve()
    exclude = git_dir / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    if pattern not in existing.splitlines():
        with exclude.open("a") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write(f"{pattern}\n")
