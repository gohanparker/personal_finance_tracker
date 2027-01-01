from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from scripts.transaction_categories import (
    CategoryMatcher,
    CategoryRule,
    ensure_category_rules_file,
    load_category_matcher,
    slugify_category_id,
)


class CategoryMatcherTests(unittest.TestCase):
    def test_matches_description_case_insensitively(self):
        matcher = CategoryMatcher(
            [CategoryRule("supermarkets", "groceries", ("woolworths",))]
        )

        match = matcher.match("WOOLWORTHS 1149 MARRICKVILLE", None, "expense")

        self.assertEqual("groceries", match.category_id)
        self.assertEqual("supermarkets", match.rule_name)

    def test_first_matching_rule_wins(self):
        matcher = CategoryMatcher(
            [
                CategoryRule("food_delivery", "dining", ("uber eats",)),
                CategoryRule("transport", "transport", ("uber",)),
            ]
        )

        match = matcher.match("UBER EATS HELP.UBER.COM", None, "expense")

        self.assertEqual("dining", match.category_id)

    def test_keyword_does_not_match_inside_another_word(self):
        matcher = CategoryMatcher(
            [CategoryRule("housing", "housing", ("rent",))]
        )

        match = matcher.match("CURRENT CAFE", None, "expense")

        self.assertEqual("uncategorized", match.category_id)

    def test_transaction_type_fallbacks(self):
        matcher = CategoryMatcher([])

        self.assertEqual("transfers", matcher.match("Payment", None, "transfer").category_id)
        self.assertEqual("other_income", matcher.match("Refund", None, "income").category_id)
        self.assertEqual(
            "uncategorized", matcher.match("Unknown merchant", None, "expense").category_id
        )

    def test_rules_file_is_created_and_custom_rules_load(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            rules_path = Path(temp_dir) / "category_rules.json"
            ensure_category_rules_file(rules_path)
            self.assertTrue(rules_path.exists())

            rules_path.write_text(
                json.dumps(
                    {
                        "rules": [
                            {
                                "name": "coffee",
                                "category_id": "dining",
                                "keywords": ["Local Cafe"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            matcher = load_category_matcher(rules_path)

            self.assertEqual("dining", matcher.match("LOCAL CAFE", None, "expense").category_id)

    def test_slugifies_new_category_names_and_rejects_symbols(self):
        self.assertEqual("pet_care", slugify_category_id("  Pet Care  "))
        self.assertEqual("health_fitness", slugify_category_id("health--fitness"))
        self.assertEqual("a" * 60, slugify_category_id("a" * 70))
        with self.assertRaises(ValueError):
            slugify_category_id("!!!")


if __name__ == "__main__":
    unittest.main()
