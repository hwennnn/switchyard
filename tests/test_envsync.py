from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from switchyard.config import EnvConfig
from switchyard.envsync import sync_env_files


class EnvSyncTests(unittest.TestCase):
    def test_links_and_copies_env_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            worktree = Path(temp) / "worktree"
            root.mkdir()
            worktree.mkdir()
            (root / ".env").write_text("TOKEN=source\n")
            (root / ".env.local").write_text("LOCAL=source\n")

            actions = sync_env_files(root, worktree, EnvConfig(link=[".env"], copy=[".env.local"]))

            self.assertIn("linked .env", actions)
            self.assertIn("copied .env.local", actions)
            self.assertTrue((worktree / ".env").is_symlink())
            self.assertEqual((worktree / ".env.local").read_text(), "LOCAL=source\n")

    def test_rejects_direct_escape_paths_before_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            worktree = Path(temp) / "worktree"
            root.mkdir()
            worktree.mkdir()

            with self.assertRaises(ValueError):
                sync_env_files(root, worktree, EnvConfig(link=["../secret"]), force=True)

            self.assertFalse((Path(temp) / "secret").exists())

    def test_repeat_sync_preserves_links_and_force_replaces_only_the_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            worktree = root / "worktree"
            worktree.mkdir()
            source = root / ".env"
            source.write_text("source")
            target = worktree / ".env"
            env = EnvConfig(link=[".env"])
            sync_env_files(root, worktree, env)
            self.assertEqual(sync_env_files(root, worktree, env), ["kept existing .env"])
            target.unlink()
            notes = worktree / "notes"
            notes.write_text("edited")
            target.symlink_to("notes")
            sync_env_files(root, worktree, env, force=True)
            self.assertEqual(notes.read_text(), "edited")
            self.assertEqual(target.resolve(), source.resolve())
            sync_env_files(root, worktree, EnvConfig(copy=[".env"]), force=True)
            self.assertFalse(target.is_symlink())
            self.assertEqual(target.read_text(), "source")

    def test_dangling_link_kept_and_parent_escape_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            worktree = root / "worktree"
            worktree.mkdir()
            (root / ".env").write_text("source")
            (worktree / ".env").symlink_to(root / "missing")
            env = EnvConfig(copy=[".env"])
            self.assertEqual(sync_env_files(root, worktree, env), ["kept existing .env"])
            self.assertFalse((root / "missing").exists())
            (worktree / "nested").symlink_to(root)
            with self.assertRaisesRegex(ValueError, "target escapes"):
                sync_env_files(root, worktree, EnvConfig(copy=["nested/.env"]), force=True)

    def test_recursive_directory_is_rejected_before_other_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".env").write_text("demo")
            source = root / "settings"
            source.mkdir()
            (source / "cycle").symlink_to(source)
            tree = root / "tree"
            with self.assertRaisesRegex(ValueError, "recursive env"):
                sync_env_files(root, tree, EnvConfig(link=[".env"], copy=["settings"]))
            self.assertFalse(tree.exists())

    def test_interrupt_restores_edited_directory_and_failed_rollback_keeps_backup(self) -> None:
        for fail_rollback in (False, True):
            with self.subTest(fail_rollback=fail_rollback), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "settings").mkdir()
                (root / "settings/new").write_text("replacement")
                tree = root / "tree"
                target = tree / "settings"
                target.mkdir(parents=True)
                (target / "edited").write_text("keep me")
                env = EnvConfig(copy=["settings"])
                rename = Path.rename

                def rename_entry(path, destination):
                    if fail_rollback and path.name == "previous":
                        raise OSError("rollback denied")
                    return rename(path, destination)

                error = OSError("busy") if fail_rollback else KeyboardInterrupt()
                with patch.object(Path, "rename", rename_entry), patch.object(Path, "replace", side_effect=error):
                    with self.assertRaises(type(error)) as raised:
                        sync_env_files(root, tree, env, force=True)
                backups = list(tree.glob(".switchyard-recovery-*/previous"))
                if fail_rollback:
                    self.assertEqual(len(backups), 1)
                    self.assertIn(str(backups[0].resolve()), str(raised.exception))
                    self.assertEqual((backups[0] / "edited").read_text(), "keep me")
                    backups[0].rename(target)
                else:
                    self.assertEqual(backups, [])
                self.assertEqual((target / "edited").read_text(), "keep me")
                self.assertEqual(sync_env_files(root, tree, env), ["kept existing settings"])
                self.assertEqual((target / "edited").read_text(), "keep me")

    def test_unsafe_directory_copy_preserves_existing_edits_and_can_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "root"
            worktree = Path(temp) / "worktree"
            source = root / "settings"
            target = worktree / "settings"
            source.mkdir(parents=True)
            target.mkdir(parents=True)
            (target / "custom").write_text("edited")
            (source / "config").symlink_to(Path(temp) / "outside")
            env = EnvConfig(copy=["settings"])
            with self.assertRaisesRegex(ValueError, "unsafe symlink"):
                sync_env_files(root, worktree, env, force=True)
            self.assertEqual((target / "custom").read_text(), "edited")
            (source / "config").unlink()
            (source / "config").write_text("fixed")
            with patch.object(Path, "replace", side_effect=OSError("busy")):
                with self.assertRaisesRegex(OSError, "busy"):
                    sync_env_files(root, worktree, env, force=True)
            self.assertEqual((target / "custom").read_text(), "edited")
            self.assertEqual(sync_env_files(root, worktree, env, force=True), ["copied settings"])
            self.assertEqual((target / "config").read_text(), "fixed")


if __name__ == "__main__":
    unittest.main()
