from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import duckdb

from scripts.database_lock import (
    DatabaseBusyError,
    exclusive_file_lock,
    open_database,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class DatabaseLockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "finance.duckdb"
        with duckdb.connect(str(self.database_path)) as connection:
            connection.execute("CREATE TABLE items (value INTEGER)")
            connection.execute("INSERT INTO items VALUES (1)")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _spawn(self, code: str, ready: Path, hold_seconds: float) -> subprocess.Popen:
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            value for value in (str(REPO_ROOT), env.get("PYTHONPATH", "")) if value
        )
        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                code,
                str(self.database_path),
                str(ready),
                str(hold_seconds),
            ],
            env=env,
        )
        deadline = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(ready.exists(), "child process did not signal readiness")
        return process

    def test_reader_waits_for_exclusive_process_lock_and_reads_latest_data(self):
        ready = Path(self.temp_dir.name) / "writer_ready"
        writer_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from scripts.database_lock import open_database\n"
            "with open_database(sys.argv[1], read_only=False) as connection:\n"
            "    connection.execute('INSERT INTO items VALUES (2)')\n"
            "    Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "    time.sleep(float(sys.argv[3]))\n"
        )
        writer = self._spawn(writer_code, ready, 0.6)
        try:
            started = time.monotonic()
            with open_database(self.database_path, read_only=True, timeout=5) as connection:
                elapsed = time.monotonic() - started
                values = connection.execute("SELECT value FROM items ORDER BY value").fetchall()
            self.assertGreaterEqual(elapsed, 0.35)
            self.assertEqual([(1,), (2,)], values)
        finally:
            writer.wait(timeout=5)

    def test_readers_share_lock_and_run_concurrently(self):
        ready = Path(self.temp_dir.name) / "reader_ready"
        reader_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from scripts.database_lock import open_database\n"
            "with open_database(sys.argv[1], read_only=True) as connection:\n"
            "    connection.execute('SELECT * FROM items').fetchall()\n"
            "    Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "    time.sleep(float(sys.argv[3]))\n"
        )
        reader = self._spawn(reader_code, ready, 0.8)
        try:
            started = time.monotonic()
            with open_database(self.database_path, read_only=True, timeout=1) as connection:
                count = connection.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            elapsed = time.monotonic() - started
            self.assertEqual(1, count)
            self.assertLess(elapsed, 0.4)
        finally:
            reader.wait(timeout=5)

    def test_lock_timeout_raises_busy_error(self):
        ready = Path(self.temp_dir.name) / "writer_ready"
        writer_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from scripts.database_lock import open_database\n"
            "with open_database(sys.argv[1], read_only=False):\n"
            "    Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "    time.sleep(float(sys.argv[3]))\n"
        )
        writer = self._spawn(writer_code, ready, 0.8)
        try:
            with self.assertRaises(DatabaseBusyError):
                with open_database(self.database_path, read_only=True, timeout=0.1):
                    pass
        finally:
            writer.wait(timeout=5)

    def test_exclusive_file_lock_rejects_concurrent_holder(self):
        lock_path = Path(self.temp_dir.name) / "sync.lock"
        ready = Path(self.temp_dir.name) / "lock_ready"
        holder_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from scripts.database_lock import exclusive_file_lock\n"
            "with exclusive_file_lock(sys.argv[1], timeout=5):\n"
            "    Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "    time.sleep(float(sys.argv[3]))\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            value for value in (str(REPO_ROOT), env.get("PYTHONPATH", "")) if value
        )
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                holder_code,
                str(lock_path),
                str(ready),
                "0.6",
            ],
            env=env,
        )
        try:
            deadline = time.monotonic() + 5
            while not ready.exists() and holder.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists())
            with self.assertRaises(DatabaseBusyError):
                with exclusive_file_lock(lock_path, timeout=0.1):
                    pass
        finally:
            holder.wait(timeout=5)

    def test_reader_retries_duckdb_lock_held_without_advisory_lock(self):
        ready = Path(self.temp_dir.name) / "legacy_writer_ready"
        writer_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "import duckdb\n"
            "connection = duckdb.connect(sys.argv[1])\n"
            "Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "time.sleep(float(sys.argv[3]))\n"
            "connection.close()\n"
        )
        writer = self._spawn(writer_code, ready, 0.5)
        try:
            started = time.monotonic()
            with open_database(self.database_path, read_only=True, timeout=5) as connection:
                count = connection.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            elapsed = time.monotonic() - started
            self.assertEqual(1, count)
            self.assertGreaterEqual(elapsed, 0.3)
        finally:
            writer.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
