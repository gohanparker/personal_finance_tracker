from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class ParsedTransaction:
    transaction_date: date
    description: str
    amount: Decimal
    transaction_type: str
    currency: str
    account_id: str
    source_record_id: str
    counterparty: str | None = None
    category_input: str | None = None
    status: str = "posted"
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParseResult:
    parser_name: str
    transactions: list[ParsedTransaction]


class FileParseError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code

