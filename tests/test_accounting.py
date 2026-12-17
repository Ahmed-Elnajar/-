import unittest

from app.accounting import (
    AccountingError,
    JournalLine,
    build_journal_entry,
    egp_to_piasters,
    piasters_to_egp_text,
)


class MoneyTests(unittest.TestCase):
    def test_decimal_conversion_avoids_float_drift(self):
        self.assertEqual(egp_to_piasters("0.10"), 10)
        self.assertEqual(egp_to_piasters("12.345"), 1235)

    def test_formatting(self):
        self.assertEqual(piasters_to_egp_text(123456), "1234.56")

    def test_rejects_negative_and_non_finite(self):
        for value in ("-1", "NaN", "Infinity", "not-money"):
            with self.subTest(value=value), self.assertRaises(AccountingError):
                egp_to_piasters(value)


class JournalTests(unittest.TestCase):
    def test_accepts_balanced_entry(self):
        entry = build_journal_entry(
            "JV-0001",
            "Cash sale",
            [
                JournalLine("1110", debit_piasters=15000),
                JournalLine("4110", credit_piasters=15000),
            ],
        )
        self.assertTrue(entry.is_balanced)
        self.assertEqual(entry.total_debit_piasters, 15000)

    def test_rejects_unbalanced_entry(self):
        with self.assertRaisesRegex(AccountingError, "Unbalanced"):
            build_journal_entry(
                "JV-0002",
                "Invalid",
                [
                    JournalLine("1110", debit_piasters=15000),
                    JournalLine("4110", credit_piasters=14999),
                ],
            )

    def test_rejects_line_with_both_sides(self):
        with self.assertRaises(AccountingError):
            JournalLine("1110", debit_piasters=100, credit_piasters=100)

    def test_rejects_duplicate_account(self):
        with self.assertRaisesRegex(AccountingError, "only once"):
            build_journal_entry(
                "JV-0003",
                "Duplicate",
                [
                    JournalLine("1110", debit_piasters=100),
                    JournalLine("1110", credit_piasters=100),
                ],
            )


if __name__ == "__main__":
    unittest.main()
