from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


CATEGORY_ID_MAX_LENGTH = 60
CATEGORY_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")

DEFAULT_CATEGORY_RULES = {
    "version": 1,
    "rules": [
        {
            "name": "salary",
            "category_id": "salary",
            "keywords": ["salary", "payroll", "wages"],
        },
        {
            "name": "groceries",
            "category_id": "groceries",
            "keywords": [
                "woolworths",
                "coles",
                "aldi",
                "iga",
                "costco",
                "harris farm",
                "gooday mart",
                "little india supermar",
                "pattan supermarket",
                "kp markets",
                "huang s fresh",
                "desi kasai",
                "tender fresh meat",
                "hp meats",
                "yugo seafoods",
            ],
        },
        {
            "name": "dining",
            "category_id": "dining",
            "keywords": [
                "uber eats",
                "doordash",
                "menulog",
                "restaurant",
                "cafe",
                "diner",
                "kebab",
                "pancakes on the rocks",
                "patisserie",
                "blessed fruit pies",
                "chinta ria",
                "pista hou",
                "hong phuoc",
            ],
        },
        {
            "name": "public_and_shared_transport",
            "category_id": "transport",
            "keywords": [
                "tfnsw",
                "opal fare",
                "lime ride",
                "lime prime",
                "13cabs",
                "taxi",
            ],
        },
        {
            "name": "insurance",
            "category_id": "insurance",
            "keywords": [
                "bupa",
                "hospitals contribu",
                "medibank",
                "nib health",
                "ahm health",
                "allianz",
                "aami",
                "nrma insurance",
            ],
        },
        {
            "name": "healthcare",
            "category_id": "healthcare",
            "keywords": [
                "chemist warehouse",
                "pharmacy",
                "dental",
                "doctor",
                "medical centre",
            ],
        },
        {
            "name": "utilities_and_communications",
            "category_id": "utilities",
            "keywords": [
                "superloop",
                "amaysim",
                "telstra",
                "optus",
                "vodafone",
                "origin energy",
                "agl energy",
                "ausgrid",
            ],
        },
        {
            "name": "entertainment_and_fitness",
            "category_id": "entertainment",
            "keywords": [
                "youtube",
                "netflix",
                "spotify",
                "disney plus",
                "pcyc nsw",
                "event cinemas",
            ],
        },
        {
            "name": "shopping",
            "category_id": "shopping",
            "keywords": [
                "amazon marketplace",
                "k mart",
                "kmart",
                "ikea",
                "kogan",
                "foot locker",
                "fila",
                "reject shop",
            ],
        },
        {
            "name": "housing",
            "category_id": "housing",
            "keywords": [
                "rent",
                "real estate",
                "strata",
                "locksmith",
                "bunnings",
            ],
        },
        {
            "name": "travel",
            "category_id": "travel",
            "keywords": [
                "airbnb",
                "booking com",
                "qantas",
                "virgin australia",
                "jetstar",
                "hotel",
            ],
        },
        {
            "name": "government_and_professional_fees",
            "category_id": "fees",
            "keywords": [
                "migration agency",
                "afp web",
                "service nsw",
                "bank fee",
                "annual fee",
            ],
        },
    ],
}


@dataclass(frozen=True)
class CategoryRule:
    name: str
    category_id: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class CategoryMatch:
    category_id: str
    rule_name: str


class CategoryMatcher:
    def __init__(self, rules: list[CategoryRule]):
        self.rules = rules

    def match(
        self,
        description: str | None,
        counterparty: str | None,
        transaction_type: str,
    ) -> CategoryMatch:
        text = _normalize_text(" ".join(value for value in (description, counterparty) if value))
        searchable_text = f" {text} "
        for rule in self.rules:
            if any(f" {keyword} " in searchable_text for keyword in rule.keywords):
                return CategoryMatch(rule.category_id, rule.name)

        if transaction_type == "transfer":
            return CategoryMatch("transfers", "transaction_type_transfer")
        if transaction_type == "income":
            return CategoryMatch("other_income", "transaction_type_income")
        return CategoryMatch("uncategorized", "no_match")


def normalize_category_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("category must be a lowercase slug")
    category = value.strip().lower()
    if not category:
        raise ValueError("category is required")
    if len(category) > CATEGORY_ID_MAX_LENGTH or not CATEGORY_ID_PATTERN.fullmatch(
        category
    ):
        raise ValueError("category must be a lowercase slug")
    return category


def slugify_category_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("category must be text")
    category = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    category = category[:CATEGORY_ID_MAX_LENGTH].strip("_")
    if not category:
        raise ValueError("category needs at least one letter or number")
    return normalize_category_id(category)


def ensure_category_rules_file(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(DEFAULT_CATEGORY_RULES, indent=2) + "\n",
        encoding="utf-8",
    )


def load_category_matcher(path: Path) -> CategoryMatcher:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("rules"), list):
        raise ValueError("category_rules.json must contain a 'rules' list")

    rules: list[CategoryRule] = []
    for index, raw_rule in enumerate(payload["rules"], start=1):
        rules.append(_parse_rule(raw_rule, index))
    return CategoryMatcher(rules)


def _parse_rule(raw_rule: Any, index: int) -> CategoryRule:
    if not isinstance(raw_rule, dict):
        raise ValueError(f"Category rule {index} must be an object")

    name = str(raw_rule.get("name", "")).strip()
    category_id = str(raw_rule.get("category_id", "")).strip().lower()
    keywords = raw_rule.get("keywords")
    if not name or not category_id or not isinstance(keywords, list) or not keywords:
        raise ValueError(
            f"Category rule {index} needs name, category_id, and at least one keyword"
        )

    normalized_keywords = tuple(
        keyword
        for keyword in (_normalize_text(str(value)) for value in keywords)
        if keyword
    )
    if not normalized_keywords:
        raise ValueError(f"Category rule {index} has no usable keywords")
    return CategoryRule(name, category_id, normalized_keywords)


def _normalize_text(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.lower()).split())
