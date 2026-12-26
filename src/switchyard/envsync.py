from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from .config import EnvConfig, validate_env_path


def safe_env_pair(source_root: Path, worktree: Path, item: str) -> tuple[Path, Path]:
    relative = Path(validate_env_path(item))
    source_base = source_root.resolve()
    target_base = worktree.resolve()
    source = (source_base / relative).resolve(strict=False)
    # The leaf may be a link from a previous sync. Replace the entry, never its referent.
    parent = (target_base / relative.parent).resolve(strict=False)
    if not source.is_relative_to(source_base) or source == source_base:
        raise ValueError(f"env source escapes project root: {item}")
    if not parent.is_relative_to(target_base):
        raise ValueError(f"env target escapes worktree: {item}")
    validate_env_path(str(source.relative_to(source_base)))
    validate_env_path(str((parent / relative.name).relative_to(target_base)))
    return source, parent / relative.name


def env_source_warnings(source_root: Path, env: EnvConfig) -> list[str]:
    warnings: list[str] = []
    for mode, items in [("link", env.link), ("copy", env.copy)]:
        for item in items:
            source, _ = safe_env_pair(source_root, source_root, item)
            if not source.exists():
                warnings.append(f"missing {mode} source {item}")
    return warnings


def _validate_copy_tree(directory: Path, root: Path, target: Path, ancestors: set[Path]) -> None:
    resolved = directory.resolve()
    if resolved in ancestors or target.is_relative_to(resolved):
        raise ValueError(f"recursive env directory copy: {directory.relative_to(root)}")
    for child in directory.iterdir():
        if child.is_symlink():
            destination = child.resolve()
            if not destination.is_relative_to(root):
                raise ValueError(f"unsafe symlink in env directory: {child.relative_to(root)}")
            validate_env_path(str(destination.relative_to(root)))
        if child.is_dir():
            _validate_copy_tree(child, root, target, ancestors | {resolved})


def preflight_env_files(source_root: Path, worktree: Path, env: EnvConfig) -> None:
    for item in env.link:
        safe_env_pair(source_root, worktree, item)
    for item in env.copy:
        source, target = safe_env_pair(source_root, worktree, item)
        if source.is_dir():
            _validate_copy_tree(source, source_root.resolve(), target, set())


def _replace_directory_entry(staged: Path, target: Path) -> None:
    # A failed rollback must outlive the staging directory, even on Ctrl-C.
    recovery = Path(tempfile.mkdtemp(dir=target.parent, prefix=".switchyard-recovery-"))
    previous = recovery / "previous"
    try:
        target.rename(previous)
        staged.replace(target)
    except BaseException:
        if previous.exists() or previous.is_symlink():
            try:
                if target.exists() or target.is_symlink():
                    raise FileExistsError(f"target was recreated: {target}")
                previous.rename(target)
            except BaseException as rollback:
                raise OSError(f"could not restore {target}; recover the original from {previous}") from rollback
        recovery.rmdir()  # Only removes an empty directory after a successful restore.
        raise
    shutil.rmtree(recovery)


def sync_env_files(source_root: Path, worktree: Path, env: EnvConfig, force: bool = False) -> list[str]:
    preflight_env_files(source_root, worktree, env)
    actions: list[str] = []
    for mode, items in [("link", env.link), ("copy", env.copy)]:
        for item in items:
            source, target = safe_env_pair(source_root, worktree, item)
            if not source.exists():
                actions.append(f"missing {mode} source {item}")
                continue
            existing = target.exists() or target.is_symlink()
            if existing and not force:
                actions.append(f"kept existing {item}")
                continue
            if source.is_relative_to(target) or target.is_relative_to(source):
                raise ValueError(f"env source and target overlap: {item}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".switchyard-env-") as temp:
                staged = Path(temp) / "new"
                if mode == "link":
                    staged.symlink_to(source)
                elif source.is_dir():
                    shutil.copytree(source, staged)
                else:
                    shutil.copy2(source, staged)
                if not force and (target.exists() or target.is_symlink()):
                    actions.append(f"kept existing {item}")
                    continue
                # Replacing a non-empty directory or changing its type requires a rename first.
                if force and existing and (target.is_dir() or staged.is_dir()):
                    _replace_directory_entry(staged, target)
                else:
                    staged.replace(target)
            actions.append(f"linked {item}" if mode == "link" else f"copied {item}")
    return actions
