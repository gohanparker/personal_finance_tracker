from __future__ import annotations

import unittest

from scripts.ingestion_models import FileParseError
from scripts.ingestion_parsers import (
    _parse_american_express_au_statement,
    _parse_rows,
    parse_file,
)


class CsvParserTests(unittest.TestCase):
    def test_signed_amount_csv(self):
        content = (
            "Date,Description,Amount,Currency\n"
            "01/08/2026,Coffee,-5.50,AUD\n"
            "02/08/2026,Salary,2500.00,AUD\n"
        ).encode()

        result = parse_file("statement.csv", "text/csv", content, "everyday", "AUD")

        self.assertEqual("generic_csv_v1", result.parser_name)
        self.assertEqual(2, len(result.transactions))
        self.assertEqual("expense", result.transactions[0].transaction_type)
        self.assertEqual("income", result.transactions[1].transaction_type)
        self.assertEqual("5.50", str(result.transactions[0].amount))

    def test_debit_and_credit_columns(self):
        content = (
            "Transaction Date,Details,Debit,Credit\n"
            "03/08/2026,Groceries,84.12,\n"
            "04/08/2026,Refund,,12.00\n"
        ).encode()

        result = parse_file("bank.csv", "text/csv", content, "everyday", "AUD")

        self.assertEqual(["expense", "income"], [tx.transaction_type for tx in result.transactions])

    def test_ambiguous_data_row_rejects_entire_file(self):
        content = (
            "Date,Description,Amount\n"
            "01/08/2026,Coffee,-5.50\n"
            "02/08/2026,Bad value,not-a-number\n"
        ).encode()

        with self.assertRaises(FileParseError) as context:
            parse_file("statement.csv", "text/csv", content, "everyday", "AUD")

        self.assertEqual("ambiguous_rows", context.exception.code)

    def test_unknown_file_type_is_rejected(self):
        with self.assertRaises(FileParseError) as context:
            parse_file("notes.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"x", "everyday", "AUD")

        self.assertEqual("unsupported_file_type", context.exception.code)

    def test_unsigned_pdf_amount_is_not_guessed(self):
        rows = [["Date", "Description", "Amount"], ["01/08/2026", "Purchase", "5.50"]]

        with self.assertRaises(FileParseError) as context:
            _parse_rows(rows, "everyday", "AUD", "pdf_table")

        self.assertEqual("no_transactions", context.exception.code)

    def test_american_express_statement_transactions_and_totals(self):
        lines = [
            "Qantas American Express Ultimate Card",
            "Statement of Account",
            "Date July 13, 2026",
            "OPENING BALANCE NEW CREDITS NEW DEBITS CLOSING BALANCE",
            "50.00 - 113.04 + 110.26 = 47.22",
            "TRANSACTION DETAILS",
            "June16 PayID Payment Received, Thank you 100.00",
            "CR",
            "June17 EXAMPLE SHOP SYDNEY 105.50",
            "June18 EXAMPLE REFUND SYDNEY 13.04",
            "CR",
            "June29 FOREIGN MERCHANT 299.00 4.76",
        ]

        transactions = _parse_american_express_au_statement(lines, "amex", "AUD")

        self.assertEqual(4, len(transactions))
        self.assertEqual(
            ["transfer", "expense", "income", "expense"],
            [transaction.transaction_type for transaction in transactions],
        )
        self.assertEqual(
            ["100.00", "105.50", "13.04", "4.76"],
            [str(transaction.amount) for transaction in transactions],
        )
        self.assertEqual("FOREIGN MERCHANT", transactions[-1].description)


if __name__ == "__main__":
    unittest.main()
