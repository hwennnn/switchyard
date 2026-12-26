import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.check_docs import Page, check_navigation
from scripts import release_check as gate


class InstallDocsTests(unittest.TestCase):
    home = "[Quickstart](docs/quickstart.md)"
    quickstart = """pipx install switchyard-dev
switchyard --version
switchyard init --dry-run --json
## Run two worktrees
"""

    def test_package_readme_matches_install_and_preview(self):
        readme = gate.read("README.md")
        gate.check_install_docs(readme, self.home, self.quickstart)
        extra_install = "\npipx install switchyard-dev==0.1.1\n"
        with self.assertRaises(gate.CheckError):
            gate.check_install_docs(readme + extra_install, self.home, self.quickstart)
        with self.assertRaises(gate.CheckError):
            gate.check_install_docs(readme, self.home, self.quickstart + extra_install)
        with self.assertRaises(gate.CheckError):
            gate.check_install_docs(readme, self.home, self.quickstart.replace("switchyard-dev", "switchyard-dev==0.1.1"))
        for extra in ["Git build", "pipx install switchyard-dev", "pipx install git+https://example.org/demo.git@abcdef0",
                      "Before installing", "pipx runpip switchyard-dev freeze"]:
            with self.subTest(extra=extra), self.assertRaises(gate.CheckError):
                gate.check_install_docs(readme, self.home + "\n" + extra, self.quickstart)
        for missing in ["pipx install switchyard-dev", "switchyard --version", "switchyard init --dry-run"]:
            with self.subTest(missing=missing), self.assertRaises(gate.CheckError):
                gate.check_install_docs(readme, self.home, self.quickstart.replace(missing, ""))

    def test_legacy_links_cannot_mask_broken_homepage_buttons(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "index.html"
            for docs, start, broken in [
                ("docs/", "docs/quickstart/", False), (".", "docs/quickstart/", True),
                ("docs/", ".#fast-start", True), ("docs/quickstart/", "docs/", True),
            ]:
                with self.subTest(docs=docs, start=start):
                    path.write_text(f'''
                        <a href="{docs}">Docs</a>
                        <a href="{start}">Quickstart <span>→</span></a>
                        <a class="legacy" href="docs/">Docs</a>
                        <a class="legacy" href="docs/quickstart/">Quickstart</a>
                    ''', encoding="utf-8")
                    errors = []
                    check_navigation("", Page(path), lambda route, href, brand: href, errors)
                    self.assertEqual(bool(errors), broken)

    def test_manual_is_a_separate_destination(self):
        config = """nav:
  - Docs: docs/index.md
  - Quickstart: docs/quickstart.md
  - API: API.md
  - MCP: MCP.md
  - Agents: AGENT_INTERFACE.md
  - Architecture: ARCHITECTURE.md
"""
        home = "[Docs](docs/index.md) [Quickstart](docs/quickstart.md)"
        nav = """<a href="{{ 'docs/' | url }}">Docs</a><a href="/docs/quickstart/">Quickstart</a>"""
        manual = "[Preview](quickstart.md) [API](../API.md) [MCP](../MCP.md)"
        gate.check_manual_navigation(config, home, nav, manual, self.quickstart)
        with self.assertRaises(gate.CheckError):
            gate.check_manual_navigation(config + "  - Home: index.md\n", home, nav, manual, self.quickstart)
        for stale in ["{{ home_link }}#fast-start", "{{ root }}#switchyard-docs", "/#quickstart", "index.md#run-two-worktrees"]:
            with self.subTest(stale=stale), self.assertRaises(gate.CheckError):
                gate.check_manual_navigation(config, home, nav + f'<a href="{stale}">Start</a>', manual, self.quickstart)
        with self.assertRaises(gate.CheckError):
            gate.check_manual_navigation(config, home, nav, manual, self.quickstart, ("[Atlas](index.md#run-two-worktrees)",))
        with self.assertRaises(gate.CheckError):
            gate.check_manual_navigation(config.replace("docs/index.md", "index.md"), home, nav, manual, self.quickstart)
