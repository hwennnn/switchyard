from __future__ import annotations

import signal
import socket
import subprocess
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from switchyard.utils import lines_since, port_is_free, process_identity, stop_process_group


class UtilsTests(unittest.TestCase):
    def test_unreaped_backend_is_not_a_live_identity(self):
        with patch("switchyard.utils.os.getpgid", return_value=123), patch("switchyard.utils.subprocess.run") as ps:
            ps.return_value = subprocess.CompletedProcess([], 0, "Ss  Sat Dec 26 00:00:00 2026")
            self.assertEqual(process_identity(123), "123 Sat Dec 26 00:00:00 2026")
            ps.return_value = subprocess.CompletedProcess([], 0, "Z  Sat Dec 26 00:00:00 2026")
            self.assertEqual(process_identity(123), "")

    def test_shutdown_never_escalates_against_unverified_or_reused_groups(self):
        for observed in ("", "reused"):
            with (
                patch("switchyard.utils.process_identity", side_effect=["owned", observed]),
                patch("switchyard.utils.group_running", return_value=True),
                patch("switchyard.utils.os.killpg") as kill,
            ):
                self.assertFalse(stop_process_group(123, identity="owned", timeout=0))
                kill.assert_called_once_with(123, signal.SIGTERM)

    def test_shutdown_verifies_identity_before_each_signal(self):
        with (
            patch("switchyard.utils.process_identity", return_value="owned"),
            patch("switchyard.utils.group_running", side_effect=[True, False]),
            patch("switchyard.utils.os.killpg") as kill,
        ):
            self.assertTrue(stop_process_group(123, identity="owned", timeout=0))
            self.assertEqual([c.args for c in kill.call_args_list], [(123, signal.SIGTERM), (123, signal.SIGKILL)])

    def test_port_probe_sees_ipv6_wildcard_listener(self) -> None:
        if not socket.has_ipv6:
            self.skipTest("IPv6 is unavailable")
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("::", 0))
            listener.listen()
            port = int(listener.getsockname()[1])

            self.assertFalse(port_is_free(port, "127.0.0.1"))

    def test_lines_since_reads_only_appended_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "service.log"
            path.write_text("one\ntwo\n")
            offset = path.stat().st_size

            path.write_text("one\ntwo\nthree\n")
            next_offset, lines = lines_since(path, offset)

            self.assertEqual(lines, ["three"])
            self.assertEqual(next_offset, path.stat().st_size)

    def test_lines_since_handles_truncated_logs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "service.log"
            path.write_text("long before rotate\n")
            offset = path.stat().st_size

            path.write_text("new\n")
            next_offset, lines = lines_since(path, offset)

            self.assertEqual(lines, ["new"])
            self.assertEqual(next_offset, path.stat().st_size)


if __name__ == "__main__":
    unittest.main()
