"""Core accounting primitives for the Advertising & Print ERP.

Money is represented as integer Egyptian piastres. Journal validation is kept
independent from persistence so it can be tested before database integration.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Iterable


class AccountingError(ValueError):
    """Raised when a monetary value or journal entry is invalid."""


class AccountType(str, Enum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    REVENUE = "revenue"
    EXPENSE = "expense"


@dataclass(frozen=True)
class JournalLine:
    account_code: str
    debit_piasters: int = 0
    credit_piasters: int = 0
    description: str = ""

    def __post_init__(self) -> None:
        if not self.account_code or not self.account_code.strip():
            raise AccountingError("Account code is required")
        if (
            isinstance(self.debit_piasters, bool)
            or isinstance(self.credit_piasters, bool)
            or not isinstance(self.debit_piasters, int)
            or not isinstance(self.credit_piasters, int)
        ):
            raise AccountingError("Journal amounts must be integer piastres")
        if self.debit_piasters < 0 or self.credit_piasters < 0:
            raise AccountingError("Debit and credit amounts cannot be negative")
        if self.debit_piasters and self.credit_piasters:
            raise AccountingError("A journal line cannot contain both debit and credit")
        if not self.debit_piasters and not self.credit_piasters:
            raise AccountingError("A journal line must contain a debit or credit")


@dataclass(frozen=True)
class JournalEntry:
    entry_number: str
    description: str
    lines: tuple[JournalLine, ...]

    @property
    def total_debit_piasters(self) -> int:
        return sum(line.debit_piasters for line in self.lines)

    @property
    def total_credit_piasters(self) -> int:
        return sum(line.credit_piasters for line in self.lines)

    @property
    def is_balanced(self) -> bool:
        return self.total_debit_piasters == self.total_credit_piasters


def egp_to_piasters(value: str | int | Decimal) -> int:
    """Convert an EGP amount to integer piastres using commercial rounding."""
    if isinstance(value, bool):
        raise AccountingError("Boolean values are not valid monetary amounts")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise AccountingError("Invalid monetary amount") from None
    if not amount.is_finite() or amount < 0:
        raise AccountingError("Amount must be a finite non-negative number")
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def piasters_to_egp_text(value: int) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise AccountingError("Piastres must be a non-negative integer")
    return f"{value // 100}.{value % 100:02d}"


def validate_journal_entry(entry: JournalEntry) -> None:
    """Reject incomplete, duplicate-free, or unbalanced journal entries."""
    if not entry.entry_number.strip():
        raise AccountingError("Journal entry number is required")
    if len(entry.lines) < 2:
        raise AccountingError("A journal entry requires at least two lines")
    if not entry.is_balanced:
        raise AccountingError(
            f"Unbalanced journal entry: debit={entry.total_debit_piasters}, "
            f"credit={entry.total_credit_piasters}"
        )
    if entry.total_debit_piasters <= 0:
        raise AccountingError("Journal entry total must be greater than zero")
    codes = [line.account_code.strip() for line in entry.lines]
    if len(codes) != len(set(codes)):
        raise AccountingError("An account may appear only once per journal entry")


def build_journal_entry(
    entry_number: str, description: str, lines: Iterable[JournalLine]
) -> JournalEntry:
    entry = JournalEntry(entry_number, description, tuple(lines))
    validate_journal_entry(entry)
    return entry
