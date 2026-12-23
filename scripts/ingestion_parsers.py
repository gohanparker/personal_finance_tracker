from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Sequence

import pdfplumber
from dateutil import parser as date_parser

from .ingestion_models import FileParseError, ParsedTransaction, ParseResult


DATE_HEADERS = {"date", "transaction date", "posted date", "value date", "effective date"}
DESCRIPTION_HEADERS = {
    "description", "details", "narrative", "transaction", "merchant", "memo",
    "transaction details", "particulars",
}
AMOUNT_HEADERS = {"amount", "transaction amount", "value"}
DEBIT_HEADERS = {"debit", "debits", "withdrawal", "withdrawals", "money out", "paid out"}
CREDIT_HEADERS = {"credit", "credits", "deposit", "deposits", "money in", "paid in"}
TYPE_HEADERS = {"type", "transaction type", "debit/credit", "dr/cr"}
CURRENCY_HEADERS = {"currency", "ccy"}
ACCOUNT_HEADERS = {"account", "account id", "account name"}
ID_HEADERS = {"transaction id", "reference", "reference number", "id"}
COUNTERPARTY_HEADERS = {"counterparty", "payee", "payer", "merchant"}
CATEGORY_HEADERS = {"category", "category input"}

SUPPORTED_CSV_MIME_TYPES = {
    "text/csv", "application/csv", "application/vnd.ms-excel", "text/plain",
    "application/octet-stream",
}


def parse_file(
    file_name: str,
    mime_type: str,
    content: bytes,
    default_account_id: str,
    default_currency: str,
) -> ParseResult:
    suffix = Path(file_name).suffix.lower()
    if suffix == ".csv" or mime_type in SUPPORTED_CSV_MIME_TYPES:
        return ParseResult(
            "generic_csv_v1",
            _parse_csv(content, default_account_id, default_currency),
        )
    if suffix == ".pdf" or mime_type == "application/pdf":
        return _parse_pdf(content, default_account_id, default_currency)
    raise FileParseError(
        "unsupported_file_type",
        f"Unsupported file type: {mime_type or suffix or 'unknown'}",
    )


def _parse_csv(
    content: bytes, default_account_id: str, default_currency: str
) -> list[ParsedTransaction]:
    text = _decode_text(content)
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [list(row) for row in csv.reader(io.StringIO(text), dialect)]
    return _parse_rows(rows, default_account_id, default_currency, "csv")


def _parse_pdf(
    content: bytes, default_account_id: str, default_currency: str
) -> ParseResult:
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            if not getattr(pdf.doc, "is_extractable", True):
                raise FileParseError("encrypted_pdf", "The PDF is password-protected")
            table_candidates: list[list[list[str]]] = []
            text_lines: list[str] = []
            for page in pdf.pages:
                for table in page.extract_tables() or []:
                    cleaned = [[_cell(cell) for cell in row] for row in table if row]
                    if cleaned:
                        table_candidates.append(cleaned)
                text = page.extract_text() or ""
                text_lines.extend(line.strip() for line in text.splitlines() if line.strip())
    except FileParseError:
        raise
    except Exception as exc:
        raise FileParseError("invalid_pdf", f"The PDF could not be read: {exc}") from exc

    if _is_american_express_au_statement(text_lines):
        return ParseResult(
            "american_express_au_v1",
            _parse_american_express_au_statement(
                text_lines, default_account_id, default_currency
            ),
        )

    for table in table_candidates:
        try:
            return ParseResult(
                "generic_pdf_table_v1",
                _parse_rows(table, default_account_id, default_currency, "pdf_table"),
            )
        except FileParseError:
            continue

    if not text_lines:
        raise FileParseError(
            "scanned_pdf_requires_ocr",
            "No selectable text was found. This scanned PDF needs OCR or a bank-specific parser.",
        )

    transactions = _parse_pdf_lines(text_lines, default_account_id, default_currency)
    if not transactions:
        raise FileParseError(
            "unrecognised_pdf_layout",
            "Text was extracted, but the statement layout was not recognised safely.",
        )
    return ParseResult("generic_pdf_text_v1", transactions)


def _is_american_express_au_statement(lines: Sequence[str]) -> bool:
    text = "\n".join(lines).lower()
    return (
        "american express" in text
        and "statement of account" in text
        and "transaction details" in text
        and "new credits" in text
        and "new debits" in text
    )


def _parse_american_express_au_statement(
    lines: Sequence[str], default_account_id: str, default_currency: str
) -> list[ParsedTransaction]:
    full_text = "\n".join(lines)
    statement_date_match = re.search(
        r"\b(January|February|March|April|May|June|July|August|September|October|"
        r"November|December)\s*([0-3]?\d),\s*(20\d{2})\b",
        full_text,
        re.IGNORECASE,
    )
    if not statement_date_match:
        raise FileParseError(
            "amex_missing_statement_date",
            "The American Express statement date could not be identified",
        )
    statement_date = date_parser.parse(statement_date_match.group(0), fuzzy=False).date()

    summary_match = re.search(
        r"OPENING BALANCE\s+NEW CREDITS\s+NEW DEBITS\s+CLOSING BALANCE\s+"
        r"[\d,]+\.\d{2}\s*-\s*([\d,]+\.\d{2})\s*\+\s*([\d,]+\.\d{2})",
        full_text,
        re.IGNORECASE,
    )
    if not summary_match:
        raise FileParseError(
            "amex_missing_summary",
            "The American Express credit and debit totals could not be identified",
        )
    expected_credits = _parse_decimal(summary_match.group(1))
    expected_debits = _parse_decimal(summary_match.group(2))

    transaction_pattern = re.compile(
        r"^(January|February|March|April|May|June|July|August|September|October|"
        r"November|December)\s*([0-3]?\d)\s+(.+)$",
        re.IGNORECASE,
    )
    amount_pattern = re.compile(r"(?<!\w)(\$?[\d,]+\.\d{2})(?!\w)")
    transactions: list[ParsedTransaction] = []
    in_transaction_section = False
    rejected_transaction_rows = 0

    for line_number, raw_line in enumerate(lines, start=1):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if line.upper() == "TRANSACTION DETAILS":
            in_transaction_section = True
            continue
        if not in_transaction_section:
            continue

        match = transaction_pattern.match(line)
        if not match:
            continue
        amount_matches = list(amount_pattern.finditer(match.group(3)))
        if not amount_matches:
            rejected_transaction_rows += 1
            continue

        selected_amount = amount_matches[-1]
        description = match.group(3)[: amount_matches[0].start()].strip(" -")
        if not description:
            rejected_transaction_rows += 1
            continue

        transaction_month = date_parser.parse(match.group(1), fuzzy=False).month
        transaction_year = statement_date.year - (
            1 if transaction_month > statement_date.month else 0
        )
        try:
            transaction_date = date(
                transaction_year, transaction_month, int(match.group(2))
            )
            amount = _parse_decimal(selected_amount.group(1))
        except (ValueError, InvalidOperation):
            rejected_transaction_rows += 1
            continue

        next_line = lines[line_number].strip().upper() if line_number < len(lines) else ""
        is_credit = next_line == "CR"
        if is_credit and "payment received" in description.lower():
            transaction_type = "transfer"
        elif is_credit:
            transaction_type = "income"
        else:
            transaction_type = "expense"

        transactions.append(
            ParsedTransaction(
                transaction_date=transaction_date,
                description=description,
                amount=abs(amount),
                transaction_type=transaction_type,
                currency=default_currency,
                account_id=default_account_id,
                source_record_id=f"amex-line-{line_number}",
                raw={
                    "source_kind": "american_express_au_pdf",
                    "line": line_number,
                    "text": line,
                    "credit_marker": is_credit,
                },
            )
        )

    if not transactions:
        raise FileParseError(
            "amex_no_transactions", "No American Express transactions were found"
        )
    if rejected_transaction_rows:
        raise FileParseError(
            "ambiguous_rows",
            f"Found {rejected_transaction_rows} American Express transaction row(s) "
            "that could not be parsed safely",
        )

    parsed_credits = sum(
        (transaction.amount for transaction in transactions if transaction.transaction_type != "expense"),
        Decimal("0"),
    )
    parsed_debits = sum(
        (transaction.amount for transaction in transactions if transaction.transaction_type == "expense"),
        Decimal("0"),
    )
    if parsed_credits != expected_credits or parsed_debits != expected_debits:
        raise FileParseError(
            "amex_totals_mismatch",
            "Parsed American Express transactions do not match the statement credit/debit totals "
            f"(credits {parsed_credits} of {expected_credits}; "
            f"debits {parsed_debits} of {expected_debits})",
        )
    return transactions


def _parse_rows(
    rows: Sequence[Sequence[str]],
    default_account_id: str,
    default_currency: str,
    source_kind: str,
) -> list[ParsedTransaction]:
    header_index = _find_header_index(rows)
    if header_index is None:
        raise FileParseError("missing_headers", "Could not find transaction date and amount columns")

    headers = [_normalise_header(value) for value in rows[header_index]]
    indexes = _column_indexes(headers)
    transactions: list[ParsedTransaction] = []
    rejected_data_rows = 0

    for row_number, row in enumerate(rows[header_index + 1 :], start=header_index + 2):
        values = list(row) + [""] * max(0, len(headers) - len(row))
        if not any(str(value).strip() for value in values):
            continue
        try:
            tx_date = _parse_date(_value(values, indexes["date"]))
            amount, transaction_type = _amount_and_type(
                values, indexes, require_explicit_type=source_kind.startswith("pdf")
            )
        except (ValueError, InvalidOperation):
            if _looks_like_data_row(values, indexes):
                rejected_data_rows += 1
            continue

        description = _value(values, indexes.get("description")) or "Imported transaction"
        currency = (_value(values, indexes.get("currency")) or default_currency).upper()
        account_id = _slug(_value(values, indexes.get("account")) or default_account_id)
        source_id = _value(values, indexes.get("id")) or f"row-{row_number}"
        raw = {
            headers[i] or f"column_{i + 1}": str(values[i]).strip()
            for i in range(len(headers))
        }
        transactions.append(
            ParsedTransaction(
                transaction_date=tx_date,
                description=description,
                counterparty=_nullable(_value(values, indexes.get("counterparty"))),
                category_input=_nullable(_value(values, indexes.get("category"))),
                amount=amount,
                transaction_type=transaction_type,
                currency=currency,
                account_id=account_id,
                source_record_id=source_id,
                raw={"source_kind": source_kind, "row": row_number, "values": raw},
            )
        )

    if not transactions:
        raise FileParseError("no_transactions", "No valid transaction rows were found")
    if rejected_data_rows:
        raise FileParseError(
            "ambiguous_rows",
            f"Found {rejected_data_rows} transaction-like row(s) that could not be parsed safely",
        )
    return transactions


def _parse_pdf_lines(
    lines: Iterable[str], default_account_id: str, default_currency: str
) -> list[ParsedTransaction]:
    date_pattern = re.compile(
        r"^(\d{1,2}[/-]\d{1,2}[/-](?:\d{2}|\d{4})|\d{4}-\d{2}-\d{2})\s+(.+)$"
    )
    amount_pattern = re.compile(
        r"(?<!\w)(\(?-?\$?[\d,]+\.\d{2}\)?\s*(?:CR|DR)?)(?!\w)",
        re.IGNORECASE,
    )
    transactions: list[ParsedTransaction] = []

    for line_number, line in enumerate(lines, start=1):
        match = date_pattern.match(line)
        if not match:
            continue
        try:
            tx_date = _parse_date(match.group(1))
        except ValueError:
            continue
        remainder = match.group(2)
        amount_matches = list(amount_pattern.finditer(remainder))
        if not amount_matches:
            continue
        selected = amount_matches[-2] if len(amount_matches) >= 2 else amount_matches[-1]
        token = selected.group(1).strip()
        upper = token.upper()
        if not any(marker in upper for marker in ("-", "(", "CR", "DR")):
            continue
        amount = _parse_decimal(token)
        transaction_type = (
            "income" if "CR" in upper or (amount > 0 and "DR" not in upper) else "expense"
        )
        description = remainder[: selected.start()].strip(" -") or "Imported transaction"
        transactions.append(
            ParsedTransaction(
                transaction_date=tx_date,
                description=description,
                amount=abs(amount),
                transaction_type=transaction_type,
                currency=default_currency,
                account_id=default_account_id,
                source_record_id=f"pdf-line-{line_number}",
                raw={"source_kind": "pdf_text", "line": line_number, "text": line},
            )
        )
    return transactions


def _find_header_index(rows: Sequence[Sequence[str]]) -> int | None:
    for index, row in enumerate(rows[:25]):
        headers = {_normalise_header(value) for value in row}
        if headers & DATE_HEADERS and headers & (AMOUNT_HEADERS | DEBIT_HEADERS | CREDIT_HEADERS):
            return index
    return None


def _column_indexes(headers: Sequence[str]) -> dict[str, int | None]:
    def first(aliases: set[str]) -> int | None:
        return next((i for i, header in enumerate(headers) if header in aliases), None)

    indexes = {
        "date": first(DATE_HEADERS),
        "description": first(DESCRIPTION_HEADERS),
        "amount": first(AMOUNT_HEADERS),
        "debit": first(DEBIT_HEADERS),
        "credit": first(CREDIT_HEADERS),
        "type": first(TYPE_HEADERS),
        "currency": first(CURRENCY_HEADERS),
        "account": first(ACCOUNT_HEADERS),
        "id": first(ID_HEADERS),
        "counterparty": first(COUNTERPARTY_HEADERS),
        "category": first(CATEGORY_HEADERS),
    }
    if indexes["date"] is None or (
        indexes["amount"] is None
        and indexes["debit"] is None
        and indexes["credit"] is None
    ):
        raise FileParseError("missing_headers", "Could not identify required columns")
    return indexes


def _amount_and_type(
    values: Sequence[str],
    indexes: dict[str, int | None],
    require_explicit_type: bool = False,
) -> tuple[Decimal, str]:
    debit = _optional_decimal(_value(values, indexes.get("debit")))
    credit = _optional_decimal(_value(values, indexes.get("credit")))
    if debit is not None and debit != 0:
        return abs(debit), "expense"
    if credit is not None and credit != 0:
        return abs(credit), "income"

    amount_text = _value(values, indexes.get("amount"))
    amount = _parse_decimal(amount_text)
    if amount == 0:
        raise ValueError("amount is zero")
    type_value = _value(values, indexes.get("type")).strip().lower()
    if type_value in {"credit", "cr", "income", "deposit"}:
        transaction_type = "income"
    elif type_value in {"debit", "dr", "expense", "withdrawal"}:
        transaction_type = "expense"
    else:
        upper_amount = amount_text.strip().upper()
        if require_explicit_type and not any(
            marker in upper_amount for marker in ("-", "(", "CR", "DR")
        ):
            raise ValueError("unsigned PDF amount cannot be classified safely")
        transaction_type = "income" if amount > 0 else "expense"
    return abs(amount), transaction_type


def _parse_decimal(value: str) -> Decimal:
    original = value.strip().upper()
    text = (
        original.replace("AUD", "")
        .replace("$", "")
        .replace(",", "")
        .replace(" ", "")
    )
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").removesuffix("CR").removesuffix("DR")
    number = Decimal(text)
    return -abs(number) if negative or original.endswith("DR") else number


def _optional_decimal(value: str) -> Decimal | None:
    if not value.strip() or value.strip() in {"-", "—"}:
        return None
    return _parse_decimal(value)


def _parse_date(value: str) -> date:
    if not value.strip():
        raise ValueError("date is blank")
    return date_parser.parse(value.strip(), dayfirst=True, fuzzy=False).date()


def _decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise FileParseError("unknown_text_encoding", "The CSV text encoding was not recognised")


def _normalise_header(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("_", " ").strip().lower())


def _cell(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def _value(values: Sequence[str], index: int | None) -> str:
    if index is None or index >= len(values):
        return ""
    return str(values[index] or "").strip()


def _looks_like_data_row(
    values: Sequence[str], indexes: dict[str, int | None]
) -> bool:
    return bool(_value(values, indexes.get("date"))) and any(
        _value(values, indexes.get(key)) for key in ("amount", "debit", "credit")
    )


def _nullable(value: str) -> str | None:
    return value or None


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
    return slug or "unknown"
