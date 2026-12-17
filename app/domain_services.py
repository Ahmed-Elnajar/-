"""Transactional domain services for stock, production costing and journal posting.

Quantities are stored as integer thousandths of the base unit; money as integer
piastres. These functions intentionally require a caller-managed SQLAlchemy
transaction so a document and its ledger effects can commit atomically.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.accounting import AccountingError, JournalEntry, JournalLine, build_journal_entry
from app.domain_models import (
    Account, ERPUser, JournalEntryRecord, JournalLineRecord, StockMovement,
)


class DomainError(ValueError):
    pass


@dataclass(frozen=True)
class ProductionCost:
    material_piasters: int
    machine_piasters: int
    labor_piasters: int
    other_piasters: int

    @property
    def total_piasters(self) -> int:
        return (
            self.material_piasters + self.machine_piasters
            + self.labor_piasters + self.other_piasters
        )


def _nonnegative_int(value: int, label: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DomainError(f"{label} must be a non-negative integer")


def line_cost_piasters(quantity_milli: int, unit_cost_piasters: int) -> int:
    """Cost = quantity (3 decimals) × cost per base unit, rounded to piastre."""
    _nonnegative_int(quantity_milli, "quantity_milli")
    _nonnegative_int(unit_cost_piasters, "unit_cost_piasters")
    amount = (Decimal(quantity_milli) * Decimal(unit_cost_piasters) / Decimal(1000))
    return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calculate_production_cost(
    *, material_lines: list[tuple[int, int]], machine_minutes: int,
    machine_cost_per_hour_piasters: int, labor_minutes: int,
    labor_cost_per_hour_piasters: int, other_cost_piasters: int = 0,
) -> ProductionCost:
    _nonnegative_int(machine_minutes, "machine_minutes")
    _nonnegative_int(machine_cost_per_hour_piasters, "machine_cost_per_hour_piasters")
    _nonnegative_int(labor_minutes, "labor_minutes")
    _nonnegative_int(labor_cost_per_hour_piasters, "labor_cost_per_hour_piasters")
    _nonnegative_int(other_cost_piasters, "other_cost_piasters")
    material_total = sum(line_cost_piasters(q, c) for q, c in material_lines)
    def minute_cost(minutes: int, hourly_rate_piasters: int) -> int:
        amount = Decimal(minutes) * Decimal(hourly_rate_piasters) / Decimal(60)
        return int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    machine_total = minute_cost(machine_minutes, machine_cost_per_hour_piasters)
    labor_total = minute_cost(labor_minutes, labor_cost_per_hour_piasters)
    return ProductionCost(material_total, machine_total, labor_total, other_cost_piasters)


def stock_balance_milli(
    session: Session, *, warehouse_id: int, material_id: int
) -> int:
    """Net balance from immutable movement ledger (receipts less issues)."""
    rows = session.execute(
        select(StockMovement.movement_type, func.sum(StockMovement.quantity))
        .where(
            StockMovement.warehouse_id == warehouse_id,
            StockMovement.material_id == material_id,
        )
        .group_by(StockMovement.movement_type)
    ).all()
    balance = 0
    for movement_type, quantity in rows:
        q = int((Decimal(str(quantity)) * Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if movement_type in {"receipt", "adjustment_in", "transfer_in"}:
            balance += q
        elif movement_type in {"issue", "adjustment_out", "transfer_out"}:
            balance -= q
        else:
            raise DomainError(f"Unsupported stock movement type: {movement_type}")
    return balance


def record_stock_movement(
    session: Session, *, warehouse_id: int, material_id: int,
    movement_type: str, quantity_milli: int, unit_cost_piasters: int,
    source_type: str, source_id: int, source_line: int = 1,
    created_by: int | None = None,
) -> StockMovement:
    """Add one immutable movement; reject duplicate source lines and negative stock."""
    allowed = {"receipt", "issue", "adjustment_in", "adjustment_out", "transfer_in", "transfer_out"}
    if movement_type not in allowed:
        raise DomainError("Unsupported stock movement type")
    for value, label in ((warehouse_id, "warehouse_id"), (material_id, "material_id")):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise DomainError(f"{label} must be a positive integer")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    if isinstance(quantity_milli, bool) or not isinstance(quantity_milli, int) or quantity_milli <= 0:
        raise DomainError("Quantity must be a positive integer in thousandths")
    _nonnegative_int(unit_cost_piasters, "unit_cost_piasters")
    if (not isinstance(source_type, str) or not source_type.strip()
            or isinstance(source_id, bool) or not isinstance(source_id, int) or source_id <= 0
            or isinstance(source_line, bool) or not isinstance(source_line, int) or source_line <= 0):
        raise DomainError("A valid source document and line are required")
    existing = session.scalar(select(StockMovement.id).where(
        StockMovement.source_type == source_type,
        StockMovement.source_id == source_id,
        StockMovement.source_line == source_line,
        StockMovement.movement_type == movement_type,
    ))
    if existing is not None:
        raise DomainError("This source document movement has already been posted")
    if movement_type in {"issue", "adjustment_out", "transfer_out"}:
        current = stock_balance_milli(
            session, warehouse_id=warehouse_id, material_id=material_id
        )
        if quantity_milli > current:
            raise DomainError("Insufficient stock for this issue")
    movement = StockMovement(
        warehouse_id=warehouse_id,
        material_id=material_id,
        movement_type=movement_type,
        quantity=Decimal(quantity_milli) / Decimal(1000),
        unit_cost_piasters=unit_cost_piasters,
        source_type=source_type,
        source_id=source_id,
        source_line=source_line,
        created_by=created_by,
    )
    session.add(movement)
    session.flush()
    return movement


def post_journal_entry(
    session: Session, *, entry_number: str, description: str,
    entry_date, lines: list[JournalLine], created_by: int | None = None,
    source_type: str | None = None, source_id: int | None = None,
) -> JournalEntryRecord:
    """Persist a balanced journal in the caller's transaction; no silent posting."""
    try:
        entry: JournalEntry = build_journal_entry(entry_number, description, lines)
    except AccountingError as exc:
        raise DomainError(str(exc)) from exc
    if session.scalar(select(JournalEntryRecord.id).where(
        JournalEntryRecord.entry_number == entry_number
    )) is not None:
        raise DomainError("Journal entry number already exists")
    account_codes = {line.account_code for line in entry.lines}
    accounts = session.scalars(
        select(Account).where(Account.code.in_(account_codes))
    ).all()
    account_map = {account.code: account for account in accounts}
    missing = sorted(account_codes - set(account_map))
    if missing:
        raise DomainError(f"Unknown account code(s): {', '.join(missing)}")
    for code, account in account_map.items():
        if not account.is_active:
            raise DomainError(f"Account {code} is inactive")
        if not account.allow_posting:
            raise DomainError(f"Account {code} is a header account and cannot receive postings")
    record = JournalEntryRecord(
        entry_number=entry_number, entry_date=entry_date,
        description=description, source_type=source_type, source_id=source_id,
        status="posted", created_by=created_by,
    )
    session.add(record)
    session.flush()
    for index, line in enumerate(entry.lines, start=1):
        session.add(JournalLineRecord(
            journal_entry_id=record.id, line_number=index,
            account_code=line.account_code,
            debit_piasters=line.debit_piasters,
            credit_piasters=line.credit_piasters,
            description=line.description,
        ))
    session.flush()
    return record


def record_stock_transfer(
    session: Session, *, from_warehouse_id: int, to_warehouse_id: int,
    material_id: int, quantity_milli: int, unit_cost_piasters: int,
    source_type: str, source_id: int, source_line: int = 1,
    created_by: int | None = None,
) -> tuple[StockMovement, StockMovement]:
    """Create a paired transfer-out/transfer-in in the caller's transaction.

    Both ledger rows are added together and must be committed or rolled back by
    the caller as one transaction. A transfer cannot move stock within the
    same warehouse or create a negative source balance.
    """
    for value, label in (
        (from_warehouse_id, "from_warehouse_id"),
        (to_warehouse_id, "to_warehouse_id"),
        (material_id, "material_id"),
        (source_id, "source_id"),
        (source_line, "source_line"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise DomainError(f"{label} must be a positive integer")
    if from_warehouse_id == to_warehouse_id:
        raise DomainError("Source and destination warehouses must differ")
    if isinstance(quantity_milli, bool) or not isinstance(quantity_milli, int) or quantity_milli <= 0:
        raise DomainError("Quantity must be a positive integer in thousandths")
    _nonnegative_int(unit_cost_piasters, "unit_cost_piasters")
    if not isinstance(source_type, str) or not source_type.strip():
        raise DomainError("A valid source document is required")
    if stock_balance_milli(
        session, warehouse_id=from_warehouse_id, material_id=material_id
    ) < quantity_milli:
        raise DomainError("Insufficient stock for this transfer")
    for movement_type in ("transfer_out", "transfer_in"):
        exists = session.scalar(select(StockMovement.id).where(
            StockMovement.source_type == source_type,
            StockMovement.source_id == source_id,
            StockMovement.source_line == source_line,
            StockMovement.movement_type == movement_type,
        ))
        if exists is not None:
            raise DomainError("This source document transfer has already been posted")
    quantity = Decimal(quantity_milli) / Decimal(1000)
    outgoing = StockMovement(
        warehouse_id=from_warehouse_id, material_id=material_id,
        movement_type="transfer_out", quantity=quantity,
        unit_cost_piasters=unit_cost_piasters, source_type=source_type,
        source_id=source_id, source_line=source_line, created_by=created_by,
    )
    incoming = StockMovement(
        warehouse_id=to_warehouse_id, material_id=material_id,
        movement_type="transfer_in", quantity=quantity,
        unit_cost_piasters=unit_cost_piasters, source_type=source_type,
        source_id=source_id, source_line=source_line, created_by=created_by,
    )
    session.add_all([outgoing, incoming])
    session.flush()
    return outgoing, incoming
