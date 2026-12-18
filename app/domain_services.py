"""Transactional domain services for stock, production costing and journal posting.

Quantities are stored as integer thousandths of the base unit; money as integer
piastres. These functions intentionally require a caller-managed SQLAlchemy
transaction so a document and its ledger effects can commit atomically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.accounting import AccountingError, JournalEntry, JournalLine, build_journal_entry
from app.domain_models import (
    Account, BusinessPartner, ERPUser, JournalEntryRecord, JournalLineRecord,
    CustomerReceipt, ReceiptAllocation, SalesInvoice, SalesInvoiceLine, StockMovement,
    SupplierBill, SupplierBillLine, SupplierPayment, SupplierPaymentAllocation, ProductionMaterialReturn, ProductionWaste, ProductionOutput,
    PurchaseReceipt, PurchaseReceiptLine, Material, Warehouse,
    ProductionOrder, ProductionMaterialConsumption, ProductionTimeEntry, Machine,
    FinishedProduct, FinishedGoodsReceipt, FinishedGoodsMovement,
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


def production_order_actual_cost(session: Session, *, production_order_id: int) -> ProductionCost:
    """Return actual accumulated production cost from immutable source records.

    Net material cost equals issued material less returned unused material.
    Recorded waste remains part of consumed material cost. Machine/labor
    costs come from their time-entry snapshots. This is a read-only summary;
    it does not post WIP or finished goods to the general ledger.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    order = session.get(ProductionOrder, production_order_id)
    if order is None:
        raise DomainError("Production order was not found")

    issued = session.scalar(select(func.coalesce(func.sum(
        ProductionMaterialConsumption.total_cost_piasters
    ), 0)).where(
        ProductionMaterialConsumption.production_order_id == production_order_id
    )) or 0
    returned = session.scalar(select(func.coalesce(func.sum(
        ProductionMaterialReturn.total_cost_piasters
    ), 0)).where(
        ProductionMaterialReturn.production_order_id == production_order_id
    )) or 0
    machine = session.scalar(select(func.coalesce(func.sum(
        ProductionTimeEntry.machine_cost_piasters
    ), 0)).where(
        ProductionTimeEntry.production_order_id == production_order_id
    )) or 0
    labor = session.scalar(select(func.coalesce(func.sum(
        ProductionTimeEntry.labor_cost_piasters
    ), 0)).where(
        ProductionTimeEntry.production_order_id == production_order_id
    )) or 0
    if returned > issued:
        raise DomainError("Returned material cost exceeds issued material cost")
    return ProductionCost(
        material_piasters=int(issued - returned),
        machine_piasters=int(machine),
        labor_piasters=int(labor),
        other_piasters=0,
    )


@dataclass(frozen=True)
class ProductionOrderCostSummary:
    cost: ProductionCost
    accepted_quantity_milli: int
    rejected_quantity_milli: int
    unit_cost_piasters: int | None


def production_order_cost_summary(
    session: Session, *, production_order_id: int
) -> ProductionOrderCostSummary:
    """Summarize actual cost and cost per accepted good unit.

    Rejected quantities are disclosed separately and excluded from the
    denominator. If no accepted output exists, unit cost is None.
    """
    cost = production_order_actual_cost(
        session, production_order_id=production_order_id
    )
    accepted = session.scalar(select(func.coalesce(func.sum(
        ProductionOutput.accepted_quantity_milli
    ), 0)).where(
        ProductionOutput.production_order_id == production_order_id
    )) or 0
    rejected = session.scalar(select(func.coalesce(func.sum(
        ProductionOutput.rejected_quantity_milli
    ), 0)).where(
        ProductionOutput.production_order_id == production_order_id
    )) or 0
    unit_cost = None
    if accepted:
        unit_cost = int((
            Decimal(cost.total_piasters) * Decimal(1000) / Decimal(accepted)
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return ProductionOrderCostSummary(
        cost=cost,
        accepted_quantity_milli=int(accepted),
        rejected_quantity_milli=int(rejected),
        unit_cost_piasters=unit_cost,
    )

 
def finished_goods_balance_milli(
    session: Session, *, warehouse_id: int, product_id: int
) -> int:
    """Return finished-product on-hand quantity in thousandths."""
    rows = session.execute(
        select(FinishedGoodsMovement.movement_type, func.sum(FinishedGoodsMovement.quantity_milli))
        .where(
            FinishedGoodsMovement.warehouse_id == warehouse_id,
            FinishedGoodsMovement.product_id == product_id,
        )
        .group_by(FinishedGoodsMovement.movement_type)
    ).all()
    balance = 0
    for movement_type, quantity in rows:
        if movement_type == "receipt":
            balance += int(quantity or 0)
        elif movement_type == "issue":
            balance -= int(quantity or 0)
        else:
            raise DomainError(f"Unsupported finished-goods movement type: {movement_type}")
    return balance


def receive_finished_goods(
    session: Session, *, number: str, production_order_id: int,
    product_id: int, warehouse_id: int,
) -> FinishedGoodsReceipt:
    """Receive all accepted output from a completed order into finished stock.

    Exactly one receipt is allowed per production order. Caller owns the
    transaction; receipt header and immutable stock movement commit together.
    """
    if not isinstance(number, str) or not number.strip() or len(number.strip()) > 50:
        raise DomainError("A valid finished-goods receipt number is required")
    for value, label in ((production_order_id, "production_order_id"),
                         (product_id, "product_id"), (warehouse_id, "warehouse_id")):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise DomainError(f"{label} must be a positive integer")
    order = session.get(ProductionOrder, production_order_id)
    product = session.get(FinishedProduct, product_id)
    warehouse = session.get(Warehouse, warehouse_id)
    if order is None or order.status != "completed":
        raise DomainError("Finished goods can only be received from a completed production order")
    if product is None or not product.is_active:
        raise DomainError("Finished product was not found or is inactive")
    if warehouse is None or not warehouse.is_active:
        raise DomainError("Warehouse was not found or is inactive")
    if session.scalar(select(FinishedGoodsReceipt.id).where(
        FinishedGoodsReceipt.production_order_id == production_order_id
    )) is not None:
        raise DomainError("Finished goods were already received for this production order")
    if session.scalar(select(FinishedGoodsReceipt.id).where(
        FinishedGoodsReceipt.number == number.strip()
    )) is not None:
        raise DomainError("Finished-goods receipt number already exists")
    summary = production_order_cost_summary(
        session, production_order_id=production_order_id
    )
    quantity = summary.accepted_quantity_milli
    if quantity <= 0 or summary.unit_cost_piasters is None:
        raise DomainError("Production order has no accepted quantity to receive")
    total_cost = summary.cost.total_piasters
    receipt = FinishedGoodsReceipt(
        number=number.strip(), production_order_id=production_order_id,
        product_id=product_id, warehouse_id=warehouse_id,
        quantity_milli=quantity, unit_cost_piasters=summary.unit_cost_piasters,
        total_cost_piasters=total_cost,
    )
    session.add(receipt)
    session.flush()
    session.add(FinishedGoodsMovement(
        warehouse_id=warehouse_id, product_id=product_id,
        movement_type="receipt", quantity_milli=quantity,
        unit_cost_piasters=summary.unit_cost_piasters,
        source_type="production_receipt", source_id=receipt.id,
    ))
    session.flush()
    return receipt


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


@dataclass(frozen=True)
class SalesLineInput:
    description: str
    quantity_milli: int
    unit_price_piasters: int


def post_sales_invoice(
    session: Session, *, invoice_number: str, customer_id: int,
    invoice_date, lines: list[SalesLineInput], receivable_account: str,
    revenue_account: str, tax_account: str | None = None,
    tax_piasters: int = 0, due_date=None, created_by: int | None = None,
) -> SalesInvoice:
    """Create a posted sales invoice and its balanced journal in one DB transaction.

    The caller owns commit/rollback. Amounts are integer piastres and quantities
    are integer thousandths. No cash receipt is implied by issuing the invoice.
    """
    if not isinstance(invoice_number, str) or not invoice_number.strip():
        raise DomainError("Invoice number is required")
    if isinstance(customer_id, bool) or not isinstance(customer_id, int) or customer_id <= 0:
        raise DomainError("A valid customer is required")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    if isinstance(tax_piasters, bool) or not isinstance(tax_piasters, int) or tax_piasters < 0:
        raise DomainError("Tax must be a non-negative integer in piastres")
    if not lines:
        raise DomainError("A sales invoice requires at least one line")
    customer = session.get(BusinessPartner, customer_id)
    if customer is None or not customer.is_active or customer.partner_type not in {"customer", "both"}:
        raise DomainError("Customer does not exist, is inactive, or is not a customer")
    if session.scalar(select(SalesInvoice.id).where(
        SalesInvoice.number == invoice_number.strip()
    )) is not None:
        raise DomainError("Sales invoice number already exists")
    normalized: list[tuple[SalesLineInput, int]] = []
    subtotal = 0
    for line in lines:
        if not isinstance(line.description, str) or not line.description.strip():
            raise DomainError("Every invoice line requires a description")
        if isinstance(line.quantity_milli, bool) or not isinstance(line.quantity_milli, int) or line.quantity_milli <= 0:
            raise DomainError("Invoice line quantity must be a positive integer in thousandths")
        _nonnegative_int(line.unit_price_piasters, "unit_price_piasters")
        amount = line_cost_piasters(line.quantity_milli, line.unit_price_piasters)
        subtotal += amount
        normalized.append((line, amount))
    if subtotal <= 0:
        raise DomainError("Sales invoice subtotal must be greater than zero")
    if tax_piasters and not tax_account:
        raise DomainError("A tax account is required when invoice tax is non-zero")
    invoice = SalesInvoice(
        number=invoice_number.strip(), customer_id=customer_id,
        invoice_date=invoice_date, due_date=due_date,
        subtotal_piasters=subtotal, tax_piasters=tax_piasters,
        total_piasters=subtotal + tax_piasters, status="posted",
    )
    session.add(invoice)
    session.flush()
    for index, (line, amount) in enumerate(normalized, start=1):
        session.add(SalesInvoiceLine(
            invoice_id=invoice.id, line_number=index,
            description=line.description.strip(), quantity_milli=line.quantity_milli,
            unit_price_piasters=line.unit_price_piasters, line_total_piasters=amount,
        ))
    journal_lines = [
        JournalLine(receivable_account, debit_piasters=subtotal + tax_piasters,
                    description=f"ذمم العميل - فاتورة {invoice.number}"),
        JournalLine(revenue_account, credit_piasters=subtotal,
                    description=f"إيراد المبيعات - فاتورة {invoice.number}"),
    ]
    if tax_piasters:
        journal_lines.append(JournalLine(
            tax_account, credit_piasters=tax_piasters,
            description=f"ضريبة مستحقة - فاتورة {invoice.number}",
        ))
    journal = post_journal_entry(
        session, entry_number=f"SI-{invoice.number}",
        description=f"ترحيل فاتورة مبيعات {invoice.number}",
        entry_date=invoice_date, lines=journal_lines,
        created_by=created_by, source_type="sales_invoice", source_id=invoice.id,
    )
    invoice.journal_entry_id = journal.id
    session.flush()
    return invoice



def invoice_outstanding_piasters(session: Session, *, invoice_id: int) -> int:
    """Return invoice total less all posted receipt allocations."""
    invoice = session.get(SalesInvoice, invoice_id)
    if invoice is None or invoice.status != "posted":
        raise DomainError("Posted sales invoice was not found")
    allocated = session.scalar(
        select(func.coalesce(func.sum(ReceiptAllocation.amount_piasters), 0))
        .join(CustomerReceipt, ReceiptAllocation.receipt_id == CustomerReceipt.id)
        .where(
            ReceiptAllocation.invoice_id == invoice_id,
            CustomerReceipt.journal_entry_id.is_not(None),
        )
    )
    return invoice.total_piasters - int(allocated or 0)


def post_customer_receipt(
    session: Session, *, receipt_number: str, customer_id: int,
    receipt_date, allocations: list[tuple[int, int]],
    cash_or_bank_account: str, receivable_account: str,
    payment_method: str = "cash", reference: str = "",
    created_by: int | None = None,
) -> CustomerReceipt:
    """Post a receipt allocated to one or more customer invoices.

    Each allocation is (invoice_id, amount_piasters). The total receipt must
    equal its allocations; overpayments/unallocated cash are intentionally
    rejected until customer-credit handling is implemented. Caller commits or
    rolls back the receipt, allocations and journal as one transaction.
    """
    if not isinstance(receipt_number, str) or not receipt_number.strip():
        raise DomainError("Receipt number is required")
    if isinstance(customer_id, bool) or not isinstance(customer_id, int) or customer_id <= 0:
        raise DomainError("A valid customer is required")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    if not isinstance(payment_method, str) or payment_method not in {"cash", "bank", "instapay", "cheque"}:
        raise DomainError("Unsupported receipt payment method")
    if not isinstance(reference, str):
        raise DomainError("Receipt reference must be text")
    if not allocations:
        raise DomainError("At least one invoice allocation is required")
    customer = session.get(BusinessPartner, customer_id)
    if customer is None or not customer.is_active or customer.partner_type not in {"customer", "both"}:
        raise DomainError("Customer does not exist, is inactive, or is not a customer")
    if session.scalar(select(CustomerReceipt.id).where(
        CustomerReceipt.number == receipt_number.strip()
    )) is not None:
        raise DomainError("Receipt number already exists")
    seen: set[int] = set()
    normalized: list[tuple[SalesInvoice, int]] = []
    total = 0
    for invoice_id, amount in allocations:
        if isinstance(invoice_id, bool) or not isinstance(invoice_id, int) or invoice_id <= 0:
            raise DomainError("Invoice id must be a positive integer")
        if invoice_id in seen:
            raise DomainError("An invoice can only be allocated once per receipt")
        seen.add(invoice_id)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise DomainError("Allocation must be a positive integer in piastres")
        invoice = session.get(SalesInvoice, invoice_id)
        if invoice is None or invoice.status != "posted":
            raise DomainError("Allocated invoice does not exist or is not posted")
        if invoice.customer_id != customer_id:
            raise DomainError("Invoice belongs to a different customer")
        outstanding = invoice_outstanding_piasters(session, invoice_id=invoice_id)
        if amount > outstanding:
            raise DomainError("Allocation exceeds the invoice outstanding balance")
        normalized.append((invoice, amount))
        total += amount
    if total <= 0:
        raise DomainError("Receipt total must be greater than zero")
    receipt = CustomerReceipt(
        number=receipt_number.strip(), customer_id=customer_id,
        receipt_date=receipt_date, amount_piasters=total,
        payment_method=payment_method, reference=reference.strip(),
    )
    session.add(receipt)
    session.flush()
    for invoice, amount in normalized:
        session.add(ReceiptAllocation(
            receipt_id=receipt.id, invoice_id=invoice.id,
            amount_piasters=amount,
        ))
    journal = post_journal_entry(
        session, entry_number=f"CR-{receipt.number}",
        description=f"تحصيل من العميل - سند قبض {receipt.number}",
        entry_date=receipt_date,
        lines=[
            JournalLine(cash_or_bank_account, debit_piasters=total,
                        description=f"تحصيل {payment_method}"),
            JournalLine(receivable_account, credit_piasters=total,
                        description=f"تخفيض مديونية العميل"),
        ],
        created_by=created_by, source_type="customer_receipt",
        source_id=receipt.id,
    )
    receipt.journal_entry_id = journal.id
    session.flush()
    return receipt



@dataclass(frozen=True)
class SupplierBillLineInput:
    description: str
    debit_account_code: str
    line_total_piasters: int


def supplier_bill_outstanding_piasters(session: Session, *, bill_id: int) -> int:
    bill = session.get(SupplierBill, bill_id)
    if bill is None or bill.status != "posted":
        raise DomainError("Posted supplier bill was not found")
    allocated = session.scalar(
        select(func.coalesce(func.sum(SupplierPaymentAllocation.amount_piasters), 0))
        .join(SupplierPayment, SupplierPaymentAllocation.payment_id == SupplierPayment.id)
        .where(
            SupplierPaymentAllocation.bill_id == bill_id,
            SupplierPayment.journal_entry_id.is_not(None),
        )
    )
    return bill.total_piasters - int(allocated or 0)


def post_supplier_bill(
    session: Session, *, bill_number: str, supplier_id: int, bill_date,
    lines: list[SupplierBillLineInput], payable_account: str,
    input_tax_account: str | None = None, tax_piasters: int = 0,
    due_date=None, created_by: int | None = None,
) -> SupplierBill:
    """Post supplier bill to specified expense/asset debit accounts and AP credit.

    This records the financial bill. It does not receive stock quantities; the
    separate purchase-receipt workflow must be implemented before inventory
    quantities can be posted from a supplier bill.
    """
    if not isinstance(bill_number, str) or not bill_number.strip():
        raise DomainError("Supplier bill number is required")
    if isinstance(supplier_id, bool) or not isinstance(supplier_id, int) or supplier_id <= 0:
        raise DomainError("A valid supplier is required")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    _nonnegative_int(tax_piasters, "tax_piasters")
    if not lines:
        raise DomainError("A supplier bill requires at least one line")
    supplier = session.get(BusinessPartner, supplier_id)
    if supplier is None or not supplier.is_active or supplier.partner_type not in {"supplier", "both"}:
        raise DomainError("Supplier does not exist, is inactive, or is not a supplier")
    if session.scalar(select(SupplierBill.id).where(
        SupplierBill.number == bill_number.strip()
    )) is not None:
        raise DomainError("Supplier bill number already exists")
    subtotal = 0
    normalized: list[SupplierBillLineInput] = []
    for line in lines:
        if not isinstance(line.description, str) or not line.description.strip():
            raise DomainError("Every supplier bill line requires a description")
        if not isinstance(line.debit_account_code, str) or not line.debit_account_code.strip():
            raise DomainError("Every supplier bill line requires a debit account")
        _nonnegative_int(line.line_total_piasters, "line_total_piasters")
        subtotal += line.line_total_piasters
        normalized.append(line)
    if subtotal <= 0:
        raise DomainError("Supplier bill subtotal must be greater than zero")
    if tax_piasters and not input_tax_account:
        raise DomainError("An input tax account is required when supplier tax is non-zero")
    bill = SupplierBill(
        number=bill_number.strip(), supplier_id=supplier_id, bill_date=bill_date,
        due_date=due_date, subtotal_piasters=subtotal, tax_piasters=tax_piasters,
        total_piasters=subtotal + tax_piasters, status="posted",
    )
    session.add(bill)
    session.flush()
    debit_totals: dict[str, int] = {}
    debit_descriptions: dict[str, list[str]] = {}
    for index, line in enumerate(normalized, start=1):
        account_code = line.debit_account_code.strip()
        session.add(SupplierBillLine(
            bill_id=bill.id, line_number=index,
            description=line.description.strip(),
            debit_account_code=account_code,
            line_total_piasters=line.line_total_piasters,
        ))
        debit_totals[account_code] = debit_totals.get(account_code, 0) + line.line_total_piasters
        debit_descriptions.setdefault(account_code, []).append(line.description.strip())
    journal_lines = [
        JournalLine(
            account_code, debit_piasters=amount,
            description=f"{' + '.join(debit_descriptions[account_code])} - فاتورة مورد {bill.number}",
        )
        for account_code, amount in debit_totals.items()
    ]
    if tax_piasters:
        if input_tax_account in debit_totals or input_tax_account == payable_account:
            raise DomainError("Input tax, bill debit and payable accounts must be distinct")
        journal_lines.append(JournalLine(
            input_tax_account, debit_piasters=tax_piasters,
            description=f"ضريبة مدخلات - فاتورة مورد {bill.number}",
        ))
    if payable_account in debit_totals:
        raise DomainError("Payable account must be different from supplier bill debit accounts")
    journal_lines.append(JournalLine(
        payable_account, credit_piasters=subtotal + tax_piasters,
        description=f"مستحق للمورد - فاتورة {bill.number}",
    ))
    journal = post_journal_entry(
        session, entry_number=f"PB-{bill.number}",
        description=f"ترحيل فاتورة مشتريات {bill.number}",
        entry_date=bill_date, lines=journal_lines,
        created_by=created_by, source_type="supplier_bill", source_id=bill.id,
    )
    bill.journal_entry_id = journal.id
    session.flush()
    return bill


def post_supplier_payment(
    session: Session, *, payment_number: str, supplier_id: int,
    payment_date, allocations: list[tuple[int, int]],
    payable_account: str, cash_or_bank_account: str,
    payment_method: str = "cash", reference: str = "",
    created_by: int | None = None,
) -> SupplierPayment:
    """Post a supplier payment allocated to one or more bills for that supplier."""
    if not isinstance(payment_number, str) or not payment_number.strip():
        raise DomainError("Supplier payment number is required")
    if isinstance(supplier_id, bool) or not isinstance(supplier_id, int) or supplier_id <= 0:
        raise DomainError("A valid supplier is required")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    if not isinstance(payment_method, str) or payment_method not in {"cash", "bank", "instapay", "cheque"}:
        raise DomainError("Unsupported payment method")
    if not isinstance(reference, str):
        raise DomainError("Payment reference must be text")
    if not allocations:
        raise DomainError("At least one supplier bill allocation is required")
    supplier = session.get(BusinessPartner, supplier_id)
    if supplier is None or not supplier.is_active or supplier.partner_type not in {"supplier", "both"}:
        raise DomainError("Supplier does not exist, is inactive, or is not a supplier")
    if session.scalar(select(SupplierPayment.id).where(
        SupplierPayment.number == payment_number.strip()
    )) is not None:
        raise DomainError("Supplier payment number already exists")
    seen: set[int] = set()
    total = 0
    normalized: list[tuple[SupplierBill, int]] = []
    for bill_id, amount in allocations:
        if isinstance(bill_id, bool) or not isinstance(bill_id, int) or bill_id <= 0:
            raise DomainError("Supplier bill id must be a positive integer")
        if bill_id in seen:
            raise DomainError("A supplier bill can only be allocated once per payment")
        seen.add(bill_id)
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise DomainError("Payment allocation must be a positive integer in piastres")
        bill = session.get(SupplierBill, bill_id)
        if bill is None or bill.status != "posted":
            raise DomainError("Allocated supplier bill does not exist or is not posted")
        if bill.supplier_id != supplier_id:
            raise DomainError("Supplier bill belongs to a different supplier")
        outstanding = supplier_bill_outstanding_piasters(session, bill_id=bill_id)
        if amount > outstanding:
            raise DomainError("Payment allocation exceeds supplier bill outstanding balance")
        normalized.append((bill, amount))
        total += amount
    payment = SupplierPayment(
        number=payment_number.strip(), supplier_id=supplier_id,
        payment_date=payment_date, amount_piasters=total,
        payment_method=payment_method, reference=reference.strip(),
    )
    session.add(payment)
    session.flush()
    for bill, amount in normalized:
        session.add(SupplierPaymentAllocation(
            payment_id=payment.id, bill_id=bill.id, amount_piasters=amount,
        ))
    journal = post_journal_entry(
        session, entry_number=f"SP-{payment.number}",
        description=f"سداد للمورد - سند صرف {payment.number}",
        entry_date=payment_date,
        lines=[
            JournalLine(payable_account, debit_piasters=total,
                        description=f"تخفيض مديونية المورد"),
            JournalLine(cash_or_bank_account, credit_piasters=total,
                        description=f"سداد {payment_method}"),
        ],
        created_by=created_by, source_type="supplier_payment",
        source_id=payment.id,
    )
    payment.journal_entry_id = journal.id
    session.flush()
    return payment


@dataclass(frozen=True)
class PartnerStatementLine:
    """One posted document movement in a customer or supplier subledger."""
    date: object
    document_type: str
    document_number: str
    debit_piasters: int
    credit_piasters: int
    balance_piasters: int


def _statement_date_key(value):
    return (value.date() if hasattr(value, "date") else value,)


def customer_statement(
    session: Session, *, customer_id: int,
    start_date=None, end_date=None,
) -> list[PartnerStatementLine]:
    """Return a chronological customer statement; debit increases receivable."""
    partner = session.get(BusinessPartner, customer_id)
    if partner is None or partner.partner_type not in {"customer", "both"}:
        raise DomainError("Customer was not found")
    invoices = session.scalars(select(SalesInvoice).where(
        SalesInvoice.customer_id == customer_id, SalesInvoice.status == "posted",
    )).all()
    receipts = session.execute(
        select(CustomerReceipt, ReceiptAllocation)
        .join(ReceiptAllocation, ReceiptAllocation.receipt_id == CustomerReceipt.id)
        .where(CustomerReceipt.customer_id == customer_id,
               CustomerReceipt.journal_entry_id.is_not(None))
    ).all()
    events = []
    for invoice in invoices:
        if (start_date is None or invoice.invoice_date >= start_date) and (end_date is None or invoice.invoice_date <= end_date):
            events.append((invoice.invoice_date, 0, invoice.id, "فاتورة مبيعات", invoice.number, invoice.total_piasters, 0))
    for receipt, allocation in receipts:
        if (start_date is None or receipt.receipt_date >= start_date) and (end_date is None or receipt.receipt_date <= end_date):
            events.append((receipt.receipt_date, 1, receipt.id, "سند قبض", receipt.number, 0, allocation.amount_piasters))
    events.sort(key=lambda row: (row[0], row[1], row[2]))
    balance = 0
    result = []
    for date, _, _, kind, number, debit, credit in events:
        balance += debit - credit
        result.append(PartnerStatementLine(date, kind, number, debit, credit, balance))
    return result


def supplier_statement(
    session: Session, *, supplier_id: int,
    start_date=None, end_date=None,
) -> list[PartnerStatementLine]:
    """Return a chronological supplier statement; credit increases payable."""
    partner = session.get(BusinessPartner, supplier_id)
    if partner is None or partner.partner_type not in {"supplier", "both"}:
        raise DomainError("Supplier was not found")
    bills = session.scalars(select(SupplierBill).where(
        SupplierBill.supplier_id == supplier_id, SupplierBill.status == "posted",
    )).all()
    payments = session.execute(
        select(SupplierPayment, SupplierPaymentAllocation)
        .join(SupplierPaymentAllocation, SupplierPaymentAllocation.payment_id == SupplierPayment.id)
        .where(SupplierPayment.supplier_id == supplier_id,
               SupplierPayment.journal_entry_id.is_not(None))
    ).all()
    events = []
    for bill in bills:
        if (start_date is None or bill.bill_date >= start_date) and (end_date is None or bill.bill_date <= end_date):
            events.append((bill.bill_date, 0, bill.id, "فاتورة مشتريات", bill.number, 0, bill.total_piasters))
    for payment, allocation in payments:
        if (start_date is None or payment.payment_date >= start_date) and (end_date is None or payment.payment_date <= end_date):
            events.append((payment.payment_date, 1, payment.id, "سند صرف", payment.number, allocation.amount_piasters, 0))
    events.sort(key=lambda row: (row[0], row[1], row[2]))
    balance = 0
    result = []
    for date, _, _, kind, number, debit, credit in events:
        balance += credit - debit
        result.append(PartnerStatementLine(date, kind, number, debit, credit, balance))
    return result


@dataclass(frozen=True)
class PurchaseReceiptLineInput:
    material_id: int
    quantity_milli: int
    unit_cost_piasters: int


def post_purchase_receipt(
    session: Session, *, receipt_number: str, supplier_id: int,
    warehouse_id: int, receipt_date, lines: list[PurchaseReceiptLineInput],
    created_by: int | None = None,
) -> PurchaseReceipt:
    """Post physical stock receipt only; supplier bill/AP posting is a separate document.

    The caller must commit or roll back the header, lines and stock ledger rows
    together. No accounts-payable journal is created by a goods-received note.
    """
    if not isinstance(receipt_number, str) or not receipt_number.strip():
        raise DomainError("Purchase receipt number is required")
    if isinstance(supplier_id, bool) or not isinstance(supplier_id, int) or supplier_id <= 0:
        raise DomainError("A valid supplier is required")
    if isinstance(warehouse_id, bool) or not isinstance(warehouse_id, int) or warehouse_id <= 0:
        raise DomainError("A valid warehouse is required")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    if not lines:
        raise DomainError("A purchase receipt requires at least one line")
    supplier = session.get(BusinessPartner, supplier_id)
    if supplier is None or not supplier.is_active or supplier.partner_type not in {"supplier", "both"}:
        raise DomainError("Supplier does not exist, is inactive, or is not a supplier")
    warehouse = session.get(Warehouse, warehouse_id)
    if warehouse is None or not warehouse.is_active:
        raise DomainError("Warehouse does not exist or is inactive")
    if session.scalar(select(PurchaseReceipt.id).where(
        PurchaseReceipt.number == receipt_number.strip()
    )) is not None:
        raise DomainError("Purchase receipt number already exists")
    normalized = []
    for line in lines:
        if not isinstance(line, PurchaseReceiptLineInput):
            raise DomainError("Invalid purchase receipt line")
        _nonnegative_int(line.material_id, "material_id")
        if line.material_id == 0:
            raise DomainError("material_id must be positive")
        if isinstance(line.quantity_milli, bool) or not isinstance(line.quantity_milli, int) or line.quantity_milli <= 0:
            raise DomainError("Receipt quantity must be a positive integer in thousandths")
        _nonnegative_int(line.unit_cost_piasters, "unit_cost_piasters")
        material = session.get(Material, line.material_id)
        if material is None or not material.is_active:
            raise DomainError("Material does not exist or is inactive")
        normalized.append(line)
    receipt = PurchaseReceipt(
        number=receipt_number.strip(), supplier_id=supplier_id,
        warehouse_id=warehouse_id, receipt_date=receipt_date,
        created_by=created_by, status="posted",
    )
    session.add(receipt)
    session.flush()
    for line_number, line in enumerate(normalized, start=1):
        movement = record_stock_movement(
            session, warehouse_id=warehouse_id, material_id=line.material_id,
            movement_type="receipt", quantity_milli=line.quantity_milli,
            unit_cost_piasters=line.unit_cost_piasters,
            source_type="purchase_receipt", source_id=receipt.id,
            source_line=line_number, created_by=created_by,
        )
        session.add(PurchaseReceiptLine(
            receipt_id=receipt.id, line_number=line_number,
            material_id=line.material_id, quantity_milli=line.quantity_milli,
            unit_cost_piasters=line.unit_cost_piasters,
            stock_movement_id=movement.id,
        ))
    session.flush()
    return receipt


@dataclass(frozen=True)
class ProductionMaterialIssueInput:
    line_number: int
    warehouse_id: int
    material_id: int
    quantity_milli: int
    unit_cost_piasters: int


def issue_material_to_production_order(
    session: Session, *, production_order_id: int,
    issue: ProductionMaterialIssueInput, created_by: int | None = None,
) -> ProductionMaterialConsumption:
    """Issue one material line to production and reduce warehouse stock.

    Unit cost is an explicit snapshot supplied by the caller until a formal
    FIFO/weighted-average valuation policy is implemented. Caller owns the
    transaction for the consumption record and stock movement.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    if not isinstance(issue, ProductionMaterialIssueInput):
        raise DomainError("Invalid production material issue")
    if isinstance(issue.line_number, bool) or not isinstance(issue.line_number, int) or issue.line_number <= 0:
        raise DomainError("Production issue line number must be positive")
    if isinstance(issue.quantity_milli, bool) or not isinstance(issue.quantity_milli, int) or issue.quantity_milli <= 0:
        raise DomainError("Production issue quantity must be a positive integer in thousandths")
    _nonnegative_int(issue.unit_cost_piasters, "unit_cost_piasters")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    order = session.get(ProductionOrder, production_order_id)
    if order is None or order.status not in {"planned", "in_progress"}:
        raise DomainError("Production order was not found or is not open for material issue")
    warehouse = session.get(Warehouse, issue.warehouse_id)
    material = session.get(Material, issue.material_id)
    if warehouse is None or not warehouse.is_active:
        raise DomainError("Warehouse does not exist or is inactive")
    if material is None or not material.is_active:
        raise DomainError("Material does not exist or is inactive")
    if session.scalar(select(ProductionMaterialConsumption.id).where(
        ProductionMaterialConsumption.production_order_id == production_order_id,
        ProductionMaterialConsumption.line_number == issue.line_number,
    )) is not None:
        raise DomainError("Production material issue line already exists")
    total_cost = line_cost_piasters(issue.quantity_milli, issue.unit_cost_piasters)
    movement = record_stock_movement(
        session, warehouse_id=issue.warehouse_id, material_id=issue.material_id,
        movement_type="issue", quantity_milli=issue.quantity_milli,
        unit_cost_piasters=issue.unit_cost_piasters,
        source_type="production_order", source_id=production_order_id,
        source_line=issue.line_number, created_by=created_by,
    )
    consumption = ProductionMaterialConsumption(
        production_order_id=production_order_id, line_number=issue.line_number,
        warehouse_id=issue.warehouse_id, material_id=issue.material_id,
        quantity_milli=issue.quantity_milli,
        unit_cost_piasters=issue.unit_cost_piasters,
        total_cost_piasters=total_cost, stock_movement_id=movement.id,
    )
    session.add(consumption)
    session.flush()
    return consumption


@dataclass(frozen=True)
class ProductionMaterialReturnInput:
    line_number: int
    consumption_id: int
    quantity_milli: int


def return_material_from_production(
    session: Session, *, production_order_id: int,
    returned: ProductionMaterialReturnInput, created_by: int | None = None,
) -> ProductionMaterialReturn:
    """Return unused issued material to the original warehouse at its issue cost.

    Cumulative returns cannot exceed the originating issue. Caller owns the
    transaction containing the return document and its stock-in movement.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    if not isinstance(returned, ProductionMaterialReturnInput):
        raise DomainError("Invalid production material return")
    for value, label in (
        (returned.line_number, "line_number"),
        (returned.consumption_id, "consumption_id"),
        (returned.quantity_milli, "quantity_milli"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise DomainError(f"{label} must be a positive integer")
    if created_by is not None and (
        isinstance(created_by, bool) or not isinstance(created_by, int) or created_by <= 0
    ):
        raise DomainError("created_by must be a positive integer")
    order = session.get(ProductionOrder, production_order_id)
    if order is None or order.status not in {"planned", "in_progress", "completed"}:
        raise DomainError("Production order was not found or cannot accept material returns")
    consumption = session.get(ProductionMaterialConsumption, returned.consumption_id)
    if consumption is None or consumption.production_order_id != production_order_id:
        raise DomainError("The issue line does not belong to this production order")
    if session.scalar(select(ProductionMaterialReturn.id).where(
        ProductionMaterialReturn.production_order_id == production_order_id,
        ProductionMaterialReturn.line_number == returned.line_number,
    )) is not None:
        raise DomainError("Production material return line already exists")
    already_returned = session.scalar(select(func.coalesce(func.sum(
        ProductionMaterialReturn.quantity_milli
    ), 0)).where(
        ProductionMaterialReturn.consumption_id == consumption.id
    ))
    remaining = consumption.quantity_milli - int(already_returned or 0)
    if returned.quantity_milli > remaining:
        raise DomainError("Returned quantity exceeds the unreturned issued quantity")
    total_cost = line_cost_piasters(returned.quantity_milli, consumption.unit_cost_piasters)
    movement = record_stock_movement(
        session, warehouse_id=consumption.warehouse_id,
        material_id=consumption.material_id, movement_type="receipt",
        quantity_milli=returned.quantity_milli,
        unit_cost_piasters=consumption.unit_cost_piasters,
        source_type="production_return", source_id=production_order_id,
        source_line=returned.line_number, created_by=created_by,
    )
    record = ProductionMaterialReturn(
        production_order_id=production_order_id,
        consumption_id=consumption.id, line_number=returned.line_number,
        warehouse_id=consumption.warehouse_id, material_id=consumption.material_id,
        quantity_milli=returned.quantity_milli,
        unit_cost_piasters=consumption.unit_cost_piasters,
        total_cost_piasters=total_cost, stock_movement_id=movement.id,
    )
    session.add(record)
    session.flush()
    return record


@dataclass(frozen=True)
class ProductionWasteInput:
    line_number: int
    consumption_id: int
    quantity_milli: int
    reason: str


def record_production_waste(
    session: Session, *, production_order_id: int,
    waste: ProductionWasteInput,
) -> ProductionWaste:
    """Record material lost during production; it does not return stock.

    Waste is charged at the originating issue cost. Cumulative returns plus
    waste may not exceed the original issue quantity. Caller owns transaction.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    if not isinstance(waste, ProductionWasteInput):
        raise DomainError("Invalid production waste")
    for value, label in (
        (waste.line_number, "line_number"),
        (waste.consumption_id, "consumption_id"),
        (waste.quantity_milli, "quantity_milli"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise DomainError(f"{label} must be a positive integer")
    reason = waste.reason.strip() if isinstance(waste.reason, str) else ""
    if not reason or len(reason) > 250:
        raise DomainError("A waste reason of 1 to 250 characters is required")
    order = session.get(ProductionOrder, production_order_id)
    if order is None or order.status not in {"planned", "in_progress", "completed"}:
        raise DomainError("Production order was not found or cannot accept waste")
    consumption = session.get(ProductionMaterialConsumption, waste.consumption_id)
    if consumption is None or consumption.production_order_id != production_order_id:
        raise DomainError("The issue line does not belong to this production order")
    if session.scalar(select(ProductionWaste.id).where(
        ProductionWaste.production_order_id == production_order_id,
        ProductionWaste.line_number == waste.line_number,
    )) is not None:
        raise DomainError("Production waste line already exists")
    returned = session.scalar(select(func.coalesce(func.sum(
        ProductionMaterialReturn.quantity_milli
    ), 0)).where(ProductionMaterialReturn.consumption_id == consumption.id))
    wasted = session.scalar(select(func.coalesce(func.sum(
        ProductionWaste.quantity_milli
    ), 0)).where(ProductionWaste.consumption_id == consumption.id))
    remaining = consumption.quantity_milli - int(returned or 0) - int(wasted or 0)
    if waste.quantity_milli > remaining:
        raise DomainError("Waste quantity exceeds the unreturned and unwasted issued quantity")
    total_cost = line_cost_piasters(waste.quantity_milli, consumption.unit_cost_piasters)
    record = ProductionWaste(
        production_order_id=production_order_id,
        consumption_id=consumption.id, line_number=waste.line_number,
        quantity_milli=waste.quantity_milli,
        unit_cost_piasters=consumption.unit_cost_piasters,
        total_cost_piasters=total_cost, reason=reason,
    )
    session.add(record)
    session.flush()
    return record


@dataclass(frozen=True)
class ProductionTimeEntryInput:
    line_number: int
    machine_minutes: int = 0
    labor_minutes: int = 0
    labor_cost_per_hour_piasters: int = 0
    machine_id: int | None = None


def record_production_time(
    session: Session, *, production_order_id: int,
    entry: ProductionTimeEntryInput,
) -> ProductionTimeEntry:
    """Capture machine/labor time with immutable hourly-rate snapshots.

    Machine hourly cost comes from the selected machine master record;
    labor hourly cost is supplied for the employee/team rate in effect.
    Caller owns the transaction.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    if not isinstance(entry, ProductionTimeEntryInput):
        raise DomainError("Invalid production time entry")
    if isinstance(entry.line_number, bool) or not isinstance(entry.line_number, int) or entry.line_number <= 0:
        raise DomainError("Production time line number must be positive")
    _nonnegative_int(entry.machine_minutes, "machine_minutes")
    _nonnegative_int(entry.labor_minutes, "labor_minutes")
    _nonnegative_int(entry.labor_cost_per_hour_piasters, "labor_cost_per_hour_piasters")
    if entry.machine_minutes + entry.labor_minutes <= 0:
        raise DomainError("At least one machine or labor minute is required")
    order = session.get(ProductionOrder, production_order_id)
    if order is None or order.status not in {"planned", "in_progress"}:
        raise DomainError("Production order was not found or is not open for time entry")
    if session.scalar(select(ProductionTimeEntry.id).where(
        ProductionTimeEntry.production_order_id == production_order_id,
        ProductionTimeEntry.line_number == entry.line_number,
    )) is not None:
        raise DomainError("Production time line already exists")
    machine_id = entry.machine_id if entry.machine_id is not None else order.machine_id
    if order.machine_id is not None and machine_id != order.machine_id:
        raise DomainError("Machine does not match the production order")
    machine = session.get(Machine, machine_id) if machine_id is not None else None
    if machine_id is not None and (machine is None or not machine.is_active):
        raise DomainError("Machine was not found or is inactive")
    machine_rate = machine.running_cost_piasters_per_hour if machine is not None else 0
    costs = calculate_production_cost(
        material_lines=[], machine_minutes=entry.machine_minutes,
        machine_cost_per_hour_piasters=machine_rate,
        labor_minutes=entry.labor_minutes,
        labor_cost_per_hour_piasters=entry.labor_cost_per_hour_piasters,
    )
    record = ProductionTimeEntry(
        production_order_id=production_order_id, line_number=entry.line_number,
        machine_id=machine.id if machine is not None else None,
        machine_minutes=entry.machine_minutes, labor_minutes=entry.labor_minutes,
        machine_cost_per_hour_piasters=machine_rate,
        labor_cost_per_hour_piasters=entry.labor_cost_per_hour_piasters,
        machine_cost_piasters=costs.machine_piasters,
        labor_cost_piasters=costs.labor_piasters,
    )
    session.add(record)
    session.flush()
    return record


@dataclass(frozen=True)
class ProductionOutputInput:
    line_number: int
    accepted_quantity_milli: int
    rejected_quantity_milli: int = 0
    rejection_reason: str | None = None


def record_production_output(
    session: Session, *, production_order_id: int,
    output: ProductionOutputInput,
) -> ProductionOutput:
    """Record partial accepted/rejected output and update order completion quantity.

    Rejected units are tracked separately and do not count toward completed
    good quantity. Caller owns the database transaction.
    """
    if isinstance(production_order_id, bool) or not isinstance(production_order_id, int) or production_order_id <= 0:
        raise DomainError("A valid production order is required")
    if not isinstance(output, ProductionOutputInput):
        raise DomainError("Invalid production output")
    if isinstance(output.line_number, bool) or not isinstance(output.line_number, int) or output.line_number <= 0:
        raise DomainError("Production output line number must be positive")
    _nonnegative_int(output.accepted_quantity_milli, "accepted_quantity_milli")
    _nonnegative_int(output.rejected_quantity_milli, "rejected_quantity_milli")
    if output.accepted_quantity_milli + output.rejected_quantity_milli <= 0:
        raise DomainError("Production output must contain accepted or rejected quantity")
    reason = output.rejection_reason.strip() if isinstance(output.rejection_reason, str) else None
    if output.rejected_quantity_milli and not reason:
        raise DomainError("A rejection reason is required when rejected quantity is recorded")
    if reason is not None and len(reason) > 250:
        raise DomainError("Rejection reason cannot exceed 250 characters")
    order = session.get(ProductionOrder, production_order_id)
    if order is None or order.status not in {"planned", "in_progress"}:
        raise DomainError("Production order was not found or is not open for output")
    if session.scalar(select(ProductionOutput.id).where(
        ProductionOutput.production_order_id == production_order_id,
        ProductionOutput.line_number == output.line_number,
    )) is not None:
        raise DomainError("Production output line already exists")
    current_good = int((Decimal(str(order.completed_quantity)) * Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    planned = int((Decimal(str(order.planned_quantity)) * Decimal(1000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if current_good + output.accepted_quantity_milli > planned:
        raise DomainError("Accepted production quantity exceeds the remaining planned quantity")
    record = ProductionOutput(
        production_order_id=production_order_id, line_number=output.line_number,
        accepted_quantity_milli=output.accepted_quantity_milli,
        rejected_quantity_milli=output.rejected_quantity_milli,
        rejection_reason=reason,
    )
    session.add(record)
    order.completed_quantity = Decimal(current_good + output.accepted_quantity_milli) / Decimal(1000)
    if current_good + output.accepted_quantity_milli == planned:
        order.status = "completed"
        order.completed_at = datetime.now(timezone.utc)
    else:
        order.status = "in_progress"
        if order.started_at is None:
            order.started_at = datetime.now(timezone.utc)
    session.flush()
    return record
