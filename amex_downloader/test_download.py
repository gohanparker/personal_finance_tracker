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
