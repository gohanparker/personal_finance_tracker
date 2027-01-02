from __future__ import annotations

import unittest

from scripts.category_selection_summary import (
    CATEGORY_DRILLDOWN_CONTAINER_KEY,
    category_selection_summary_html,
)


class CategorySelectionSummaryTests(unittest.TestCase):
    def test_summary_html_targets_drilldown_grid_and_currency(self):
        markup = category_selection_summary_html("AUD")
        self.assertIn(
            f'st-key-{CATEGORY_DRILLDOWN_CONTAINER_KEY}', markup
        )
        self.assertIn('data-currency="AUD"', markup)
        self.assertIn("Running sum", markup)
        self.assertNotIn("__CONTAINER_KEY__", markup)
        self.assertNotIn("__CURRENCY__", markup)

    def test_summary_html_escapes_currency_attribute(self):
        markup = category_selection_summary_html('AUD" data-extra="<test>')
        self.assertIn(
            'data-currency="AUD&quot; data-extra=&quot;&lt;test&gt;"',
            markup,
        )
        self.assertNotIn('data-currency="AUD"', markup)


if __name__ == "__main__":
    unittest.main()
