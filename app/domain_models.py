"""Extensible SQLAlchemy domain schema for ERP v2.

This module defines the target operational entities separately from the legacy
pilot tables. It is a schema foundation; production migrations and workflows
must be completed before live use.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String,
    Text, UniqueConstraint, func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class ERPBase(DeclarativeBase):
    pass


class ERPUser(ERPBase):
    __tablename__ = "erp_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Warehouse(ERPBase):
    __tablename__ = "warehouses"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Material(ERPBase):
    __tablename__ = "materials"
    __table_args__ = (
        CheckConstraint("standard_cost_piasters >= 0", name="ck_material_cost_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    material_type: Mapped[str] = mapped_column(String(50))
    base_unit: Mapped[str] = mapped_column(String(20))
    width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thickness_microns: Mapped[int | None] = mapped_column(Integer, nullable=True)
    standard_cost_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Machine(ERPBase):
    __tablename__ = "machines"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(140))
    process_type: Mapped[str] = mapped_column(String(60))
    capacity_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 3), nullable=True)
    capacity_unit: Mapped[str] = mapped_column(String(20), default="ساعة")
    setup_cost_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    running_cost_piasters_per_hour: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Service(ERPBase):
    __tablename__ = "services"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(160))
    pricing_unit: Mapped[str] = mapped_column(String(30))
    default_sale_price_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class MachineMaterial(ERPBase):
    __tablename__ = "machine_materials"
    __table_args__ = (UniqueConstraint("machine_id", "material_id", name="uq_machine_material"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    machine_id: Mapped[int] = mapped_column(ForeignKey("machines.id", ondelete="RESTRICT"))
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"))
    is_preferred: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class WorkOrder(ERPBase):
    __tablename__ = "work_orders"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_work_order_quantity_positive"),
        CheckConstraint("agreed_total_piasters >= 0", name="ck_work_order_total_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    customer_id: Mapped[int] = mapped_column(Integer, index=True)
    description: Mapped[str] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3), default=Decimal("1"))
    agreed_total_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="new", index=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProductionOrder(ERPBase):
    __tablename__ = "production_orders"
    __table_args__ = (
        CheckConstraint("planned_quantity > 0", name="ck_production_planned_positive"),
        CheckConstraint("completed_quantity >= 0", name="ck_production_completed_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True)
    work_order_id: Mapped[int] = mapped_column(ForeignKey("work_orders.id", ondelete="RESTRICT"), index=True)
    service_id: Mapped[int] = mapped_column(ForeignKey("services.id", ondelete="RESTRICT"))
    machine_id: Mapped[int | None] = mapped_column(ForeignKey("machines.id", ondelete="RESTRICT"), nullable=True)
    planned_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    completed_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3), default=Decimal("0"))
    status: Mapped[str] = mapped_column(String(30), default="planned", index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProductionOutput(ERPBase):
    """Accepted and rejected quantities reported by a production completion."""
    __tablename__ = "production_outputs"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_production_output_line_positive"),
        CheckConstraint("accepted_quantity_milli >= 0", name="ck_production_output_accepted_nonnegative"),
        CheckConstraint("rejected_quantity_milli >= 0", name="ck_production_output_rejected_nonnegative"),
        CheckConstraint("accepted_quantity_milli + rejected_quantity_milli > 0", name="ck_production_output_total_positive"),
        UniqueConstraint("production_order_id", "line_number", name="uq_production_output_line"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    accepted_quantity_milli: Mapped[int] = mapped_column(Integer)
    rejected_quantity_milli: Mapped[int] = mapped_column(Integer)
    rejection_reason: Mapped[str | None] = mapped_column(String(250), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProductionTimeEntry(ERPBase):
    """Machine and labor time captured against a production order."""
    __tablename__ = "production_time_entries"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_production_time_line_positive"),
        CheckConstraint("machine_minutes >= 0", name="ck_production_time_machine_minutes_nonnegative"),
        CheckConstraint("labor_minutes >= 0", name="ck_production_time_labor_minutes_nonnegative"),
        CheckConstraint("machine_cost_per_hour_piasters >= 0", name="ck_production_time_machine_rate_nonnegative"),
        CheckConstraint("labor_cost_per_hour_piasters >= 0", name="ck_production_time_labor_rate_nonnegative"),
        CheckConstraint("machine_minutes + labor_minutes > 0", name="ck_production_time_minutes_positive"),
        CheckConstraint("machine_cost_piasters >= 0 AND labor_cost_piasters >= 0", name="ck_production_time_costs_nonnegative"),
        UniqueConstraint("production_order_id", "line_number", name="uq_production_time_line"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    machine_id: Mapped[int | None] = mapped_column(ForeignKey("machines.id", ondelete="RESTRICT"), nullable=True)
    machine_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    labor_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    machine_cost_per_hour_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    labor_cost_per_hour_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    machine_cost_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    labor_cost_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProductionMaterialConsumption(ERPBase):
    """Material quantity and cost issued from a warehouse to a production order."""
    __tablename__ = "production_material_consumptions"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_production_consumption_line_positive"),
        CheckConstraint("quantity_milli > 0", name="ck_production_consumption_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_production_consumption_cost_nonnegative"),
        UniqueConstraint("production_order_id", "line_number", name="uq_production_consumption_line"),
        UniqueConstraint("stock_movement_id", name="uq_production_consumption_movement"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), index=True)
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    total_cost_piasters: Mapped[int] = mapped_column(Integer)
    stock_movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movements.id", ondelete="RESTRICT"))


class ProductionMaterialReturn(ERPBase):
    """Material returned from production to its originating warehouse issue."""
    __tablename__ = "production_material_returns"
    __table_args__ = (
        CheckConstraint("quantity_milli > 0", name="ck_production_return_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_production_return_cost_nonnegative"),
        UniqueConstraint("production_order_id", "line_number", name="uq_production_return_line"),
        UniqueConstraint("stock_movement_id", name="uq_production_return_movement"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    consumption_id: Mapped[int] = mapped_column(ForeignKey("production_material_consumptions.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), index=True)
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    total_cost_piasters: Mapped[int] = mapped_column(Integer)
    stock_movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movements.id", ondelete="RESTRICT"))


class ProductionWaste(ERPBase):
    """Non-returnable material loss recorded against an issued production line."""
    __tablename__ = "production_waste"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_production_waste_line_positive"),
        CheckConstraint("quantity_milli > 0", name="ck_production_waste_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_production_waste_cost_nonnegative"),
        UniqueConstraint("production_order_id", "line_number", name="uq_production_waste_line"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    consumption_id: Mapped[int] = mapped_column(ForeignKey("production_material_consumptions.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    total_cost_piasters: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(250))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StockMovement(ERPBase):
    __tablename__ = "stock_movements"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_stock_movement_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_stock_movement_cost_nonnegative"),
        UniqueConstraint("source_type", "source_id", "source_line", "movement_type", name="uq_stock_source_movement"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), index=True)
    movement_type: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    unit_cost_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_type: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[int] = mapped_column(Integer)
    source_line: Mapped[int] = mapped_column(Integer, default=1)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[int | None] = mapped_column(ForeignKey("erp_users.id", ondelete="RESTRICT"), nullable=True)


class FinishedProduct(ERPBase):
    """Sellable finished-good SKU, kept separate from raw materials."""
    __tablename__ = "finished_products"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    base_unit: Mapped[str] = mapped_column(String(20))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class FinishedGoodsReceipt(ERPBase):
    """One posted finished-goods receipt per completed production order."""
    __tablename__ = "finished_goods_receipts"
    __table_args__ = (
        CheckConstraint("quantity_milli > 0", name="ck_fg_receipt_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_fg_receipt_cost_nonnegative"),
        UniqueConstraint("production_order_id", name="uq_fg_receipt_production_order"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(50), unique=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("finished_products.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    total_cost_piasters: Mapped[int] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FinishedGoodsMovement(ERPBase):
    """Immutable finished-product stock ledger, isolated from raw-material stock."""
    __tablename__ = "finished_goods_movements"
    __table_args__ = (
        CheckConstraint("quantity_milli > 0", name="ck_fg_movement_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_fg_movement_cost_nonnegative"),
        UniqueConstraint("source_type", "source_id", "movement_type", name="uq_fg_movement_source"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("finished_products.id", ondelete="RESTRICT"), index=True)
    movement_type: Mapped[str] = mapped_column(String(20))
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    source_type: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[int] = mapped_column(Integer)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BusinessPartner(ERPBase):
    """Customer/supplier master shared by sales and purchasing workflows."""
    __tablename__ = "business_partners"
    __table_args__ = (
        CheckConstraint(
            "partner_type IN ('customer','supplier','both')",
            name="ck_partner_type_valid",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(180), index=True)
    partner_type: Mapped[str] = mapped_column(String(20))
    phone: Mapped[str] = mapped_column(String(40), default="")
    tax_number: Mapped[str] = mapped_column(String(60), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class SalesInvoice(ERPBase):
    __tablename__ = "sales_invoices"
    __table_args__ = (
        CheckConstraint("subtotal_piasters > 0", name="ck_sales_subtotal_positive"),
        CheckConstraint("tax_piasters >= 0", name="ck_sales_tax_nonnegative"),
        CheckConstraint("total_piasters = subtotal_piasters + tax_piasters", name="ck_sales_total_matches"),
        UniqueConstraint("journal_entry_id", name="uq_sales_invoice_journal"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("business_partners.id", ondelete="RESTRICT"), index=True)
    invoice_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subtotal_piasters: Mapped[int] = mapped_column(Integer)
    tax_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_piasters: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="posted", nullable=False)
    journal_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True)


class SalesInvoiceLine(ERPBase):
    __tablename__ = "sales_invoice_lines"
    __table_args__ = (
        CheckConstraint("quantity_milli > 0", name="ck_sales_line_quantity_positive"),
        CheckConstraint("unit_price_piasters >= 0", name="ck_sales_line_price_nonnegative"),
        CheckConstraint("line_total_piasters >= 0", name="ck_sales_line_total_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("sales_invoices.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(250))
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_price_piasters: Mapped[int] = mapped_column(Integer)
    line_total_piasters: Mapped[int] = mapped_column(Integer)


class CustomerReceipt(ERPBase):
    """Posted customer money receipt; invoice allocations are recorded separately."""
    __tablename__ = "customer_receipts"
    __table_args__ = (
        CheckConstraint("amount_piasters > 0", name="ck_receipt_amount_positive"),
        UniqueConstraint("journal_entry_id", name="uq_receipt_journal"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("business_partners.id", ondelete="RESTRICT"), index=True)
    receipt_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    amount_piasters: Mapped[int] = mapped_column(Integer)
    payment_method: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str] = mapped_column(String(100), default="")
    journal_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True)


class ReceiptAllocation(ERPBase):
    __tablename__ = "receipt_allocations"
    __table_args__ = (
        CheckConstraint("amount_piasters > 0", name="ck_receipt_allocation_positive"),
        UniqueConstraint("receipt_id", "invoice_id", name="uq_receipt_invoice_allocation"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("customer_receipts.id", ondelete="RESTRICT"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("sales_invoices.id", ondelete="RESTRICT"), index=True)
    amount_piasters: Mapped[int] = mapped_column(Integer)


class SupplierBill(ERPBase):
    """Supplier invoice/bill posted to accounts payable."""
    __tablename__ = "supplier_bills"
    __table_args__ = (
        CheckConstraint("subtotal_piasters > 0", name="ck_supplier_bill_subtotal_positive"),
        CheckConstraint("tax_piasters >= 0", name="ck_supplier_bill_tax_nonnegative"),
        CheckConstraint("total_piasters = subtotal_piasters + tax_piasters", name="ck_supplier_bill_total_matches"),
        UniqueConstraint("journal_entry_id", name="uq_supplier_bill_journal"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("business_partners.id", ondelete="RESTRICT"), index=True)
    bill_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subtotal_piasters: Mapped[int] = mapped_column(Integer)
    tax_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_piasters: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="posted", nullable=False)
    journal_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True)


class SupplierBillLine(ERPBase):
    __tablename__ = "supplier_bill_lines"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_supplier_bill_line_number_positive"),
        CheckConstraint("line_total_piasters >= 0", name="ck_supplier_bill_line_total_nonnegative"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("supplier_bills.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(String(250))
    debit_account_code: Mapped[str] = mapped_column(ForeignKey("accounts.code", ondelete="RESTRICT"))
    line_total_piasters: Mapped[int] = mapped_column(Integer)


class PurchaseReceipt(ERPBase):
    """Physical receipt of purchased materials; separate from supplier financial bill."""
    __tablename__ = "purchase_receipts"
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("business_partners.id", ondelete="RESTRICT"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id", ondelete="RESTRICT"), index=True)
    receipt_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(20), default="posted", nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("erp_users.id", ondelete="RESTRICT"), nullable=True)


class PurchaseReceiptLine(ERPBase):
    __tablename__ = "purchase_receipt_lines"
    __table_args__ = (
        CheckConstraint("line_number > 0", name="ck_purchase_receipt_line_number_positive"),
        CheckConstraint("quantity_milli > 0", name="ck_purchase_receipt_quantity_positive"),
        CheckConstraint("unit_cost_piasters >= 0", name="ck_purchase_receipt_cost_nonnegative"),
        UniqueConstraint("receipt_id", "line_number", name="uq_purchase_receipt_line_number"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("purchase_receipts.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="RESTRICT"), index=True)
    quantity_milli: Mapped[int] = mapped_column(Integer)
    unit_cost_piasters: Mapped[int] = mapped_column(Integer)
    stock_movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movements.id", ondelete="RESTRICT"), unique=True)


class SupplierPayment(ERPBase):
    __tablename__ = "supplier_payments"
    __table_args__ = (
        CheckConstraint("amount_piasters > 0", name="ck_supplier_payment_amount_positive"),
        UniqueConstraint("journal_entry_id", name="uq_supplier_payment_journal"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("business_partners.id", ondelete="RESTRICT"), index=True)
    payment_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    amount_piasters: Mapped[int] = mapped_column(Integer)
    payment_method: Mapped[str] = mapped_column(String(20))
    reference: Mapped[str] = mapped_column(String(100), default="")
    journal_entry_id: Mapped[int | None] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), nullable=True)


class SupplierPaymentAllocation(ERPBase):
    __tablename__ = "supplier_payment_allocations"
    __table_args__ = (
        CheckConstraint("amount_piasters > 0", name="ck_supplier_payment_allocation_positive"),
        UniqueConstraint("payment_id", "bill_id", name="uq_supplier_payment_bill_allocation"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("supplier_payments.id", ondelete="RESTRICT"), index=True)
    bill_id: Mapped[int] = mapped_column(ForeignKey("supplier_bills.id", ondelete="RESTRICT"), index=True)
    amount_piasters: Mapped[int] = mapped_column(Integer)


class Account(ERPBase):
    """Chart-of-accounts master; only active posting accounts accept journal lines."""
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint(
            "account_type IN ('asset','liability','equity','revenue','expense')",
            name="ck_account_type_valid",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    account_type: Mapped[str] = mapped_column(String(20))
    parent_code: Mapped[str | None] = mapped_column(
        ForeignKey("accounts.code", ondelete="RESTRICT"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    allow_posting: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class JournalEntryRecord(ERPBase):
    __tablename__ = "journal_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_number: Mapped[str] = mapped_column(String(40), unique=True)
    entry_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    description: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("erp_users.id", ondelete="RESTRICT"), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JournalLineRecord(ERPBase):
    __tablename__ = "journal_lines"
    __table_args__ = (
        CheckConstraint("debit_piasters >= 0", name="ck_journal_debit_nonnegative"),
        CheckConstraint("credit_piasters >= 0", name="ck_journal_credit_nonnegative"),
        CheckConstraint(
            "(debit_piasters > 0 AND credit_piasters = 0) OR "
            "(credit_piasters > 0 AND debit_piasters = 0)",
            name="ck_journal_one_side_only",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_entry_id: Mapped[int] = mapped_column(ForeignKey("journal_entries.id", ondelete="RESTRICT"), index=True)
    line_number: Mapped[int] = mapped_column(Integer)
    account_code: Mapped[str] = mapped_column(ForeignKey("accounts.code", ondelete="RESTRICT"), index=True)
    debit_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    credit_piasters: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    description: Mapped[str] = mapped_column(String(250), default="")


class AuditEvent(ERPBase):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("erp_users.id", ondelete="RESTRICT"), nullable=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(80))
    entity_id: Mapped[str] = mapped_column(String(80))
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
