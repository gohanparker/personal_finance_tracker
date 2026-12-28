import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

import download
from download import amex_url, clean_url


class URLTests(unittest.TestCase):
    def test_allowed(self):
        self.assertTrue(amex_url("https://www.americanexpress.com/en-au/account/login"))
        self.assertTrue(amex_url("https://global.americanexpress.com/dashboard"))

    def test_rejected(self):
        for url in ("http://americanexpress.com", "https://americanexpress.com.evil.test", "https://user@americanexpress.com", "https://americanexpress.com:8443"):
            self.assertFalse(amex_url(url))

    def test_clean(self):
        self.assertEqual(clean_url("https://global.americanexpress.com/dashboard?token=secret#x"), "https://global.americanexpress.com/dashboard")


class ProfileTests(unittest.TestCase):
    def profile(self, platform, env):
        with patch.object(download.sys, "platform", platform), patch.dict(os.environ):
            for key in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME"):
                os.environ.pop(key, None)
            os.environ.update(env)
            return download.default_profile_dir()

    def test_windows_profile(self):
        self.assertEqual(
            self.profile("win32", {"LOCALAPPDATA": "/users/me/AppData/Local"}),
            Path("/users/me/AppData/Local/AmexAUDownloader/browser"),
        )

    def test_windows_profile_without_localappdata(self):
        self.assertEqual(
            self.profile("win32", {"HOME": "/users/me"}),
            Path("/users/me/AppData/Local/AmexAUDownloader/browser"),
        )

    def test_linux_profile_uses_xdg_data_home(self):
        self.assertEqual(
            self.profile("linux", {"XDG_DATA_HOME": "/home/me/.data"}),
            Path("/home/me/.data/AmexAUDownloader/browser"),
        )

    def test_linux_profile_default(self):
        self.assertEqual(
            self.profile("linux", {"HOME": "/home/me"}),
            Path("/home/me/.local/share/AmexAUDownloader/browser"),
        )

    def test_macos_profile(self):
        self.assertEqual(
            self.profile("darwin", {"HOME": "/Users/me"}),
            Path("/Users/me/Library/Application Support/AmexAUDownloader/browser"),
        )


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_duplicate_csv(self):
        class FakeDownload:
            suggested_filename = "transactions.csv"

            async def save_as(self, path):
                Path(path).write_text("date,amount\n2026-01-01,10\n", encoding="utf-8")

        with tempfile.TemporaryDirectory() as folder, patch.object(download, "OUTPUT", Path(folder)):
            first = await download.save_download(FakeDownload())
            second = await download.save_download(FakeDownload())
            self.assertEqual(first, second)
            self.assertEqual(len(list(Path(folder).glob("*.csv"))), 1)


if __name__ == "__main__":
    unittest.main()
