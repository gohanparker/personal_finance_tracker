from __future__ import annotations

import ipaddress
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path

from scripts import start_local


class StartLocalHelperTests(unittest.TestCase):
    def test_port_probe_detects_listener_and_free_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            busy_port = listener.getsockname()[1]
            self.assertTrue(start_local._port_in_use("127.0.0.1", busy_port))

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            free_port = probe.getsockname()[1]
        self.assertFalse(start_local._port_in_use("127.0.0.1", free_port))

    def test_running_stack_pids_reads_process_file_and_removes_stale_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "local-processes.json"
            path.write_text(
                json.dumps({"watcher_pid": os.getpid(), "dashboard_pid": 0}),
                encoding="utf-8-sig",
            )

            self.assertEqual([os.getpid()], start_local._running_stack_pids(path))
            self.assertTrue(path.exists())

            path.write_text(
                json.dumps({"watcher_pid": 0, "dashboard_pid": -1}),
                encoding="utf-8",
            )
            self.assertEqual([], start_local._running_stack_pids(path))
            self.assertFalse(path.exists())

    def test_process_file_removal_is_scoped_to_recorded_pids(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "local-processes.json"
            start_local._write_process_file(
                path, {"supervisor_pid": 111, "watcher_pid": 222}
            )

            start_local._remove_process_file(path, {333, 444})
            self.assertTrue(path.exists())

            start_local._remove_process_file(path, {111, 222})
            self.assertFalse(path.exists())

    def test_phone_addresses_are_usable_non_loopback_ipv4(self):
        addresses = start_local._phone_addresses()

        self.assertIsInstance(addresses, list)
        for value in addresses:
            address = ipaddress.IPv4Address(value)
            self.assertFalse(address.is_loopback)
            self.assertFalse(address.is_link_local)
            self.assertFalse(address.is_unspecified)


if __name__ == "__main__":
    unittest.main()
