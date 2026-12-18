import unittest
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.accounting import AccountingError, JournalLine
from app.domain_models import Account, BusinessPartner, CustomerReceipt, ERPBase, Material, Warehouse, StockMovement, JournalEntryRecord, JournalLineRecord, ReceiptAllocation, SalesInvoiceLine, SupplierBillLine, SupplierPaymentAllocation, PurchaseReceiptLine, PurchaseReceipt, ProductionOrder, ProductionMaterialConsumption, ProductionTimeEntry, Machine, WorkOrder, Service, FinishedProduct, FinishedGoodsReceipt
from app.domain_services import (
    DomainError, calculate_production_cost, line_cost_piasters,
    record_stock_movement, record_stock_transfer, stock_balance_milli, post_journal_entry,
    SalesLineInput, post_sales_invoice, post_customer_receipt,
    invoice_outstanding_piasters, SupplierBillLineInput, post_supplier_bill,
    post_supplier_payment, supplier_bill_outstanding_piasters,
    customer_statement, supplier_statement, PurchaseReceiptLineInput, post_purchase_receipt,
    ProductionMaterialIssueInput, issue_material_to_production_order,
    ProductionMaterialReturnInput, return_material_from_production,
    ProductionWaste, ProductionWasteInput, record_production_waste,
    ProductionOutput, ProductionOutputInput, record_production_output,
    ProductionTimeEntryInput, record_production_time, production_order_actual_cost, production_order_cost_summary,
    receive_finished_goods, finished_goods_balance_milli,
)


class CostingTests(unittest.TestCase):
    def test_quantity_cost_rounds_to_piaster(self):
        self.assertEqual(line_cost_piasters(1500, 101), 152)

    def test_time_cost_uses_half_up_rounding(self):
        cost = calculate_production_cost(
            material_lines=[], machine_minutes=30,
            machine_cost_per_hour_piasters=1,
            labor_minutes=0, labor_cost_per_hour_piasters=0,
        )
        self.assertEqual(cost.machine_piasters, 1)

    def test_production_cost_breakdown(self):
        cost = calculate_production_cost(
            material_lines=[(2000, 2500), (500, 1000)],
            machine_minutes=30, machine_cost_per_hour_piasters=6000,
            labor_minutes=15, labor_cost_per_hour_piasters=2400,
            other_cost_piasters=125,
        )
        self.assertEqual(cost.material_piasters, 5500)
        self.assertEqual(cost.machine_piasters, 3000)
        self.assertEqual(cost.labor_piasters, 600)
        self.assertEqual(cost.total_piasters, 9225)


class LedgerServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        ERPBase.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.warehouse = Warehouse(code="WH1", name="Main")
        self.service = Service(code="PRINT", name="Printing", pricing_unit="m2")
        self.work_order = WorkOrder(number="WO-TEST", customer_id=1, description="Test job", quantity=1, agreed_total_piasters=1000)
        self.material = Material(code="MAT1", name="Banner", material_type="banner", base_unit="m2")
        self.session.add_all([
            self.warehouse, self.material, self.service, self.work_order,
            Account(code="1110", name="Receivables", account_type="asset"),
            Account(code="1120", name="Bank", account_type="asset"),
            Account(code="4110", name="Sales", account_type="revenue"),
            Account(code="2140", name="VAT payable", account_type="liability"),
            Account(code="2110", name="Accounts payable", account_type="liability"),
            Account(code="1150", name="Input VAT", account_type="asset"),
            Account(code="5100", name="Materials expense", account_type="expense"),
            BusinessPartner(code="C001", name="Test Customer", partner_type="customer"),
            BusinessPartner(code="S001", name="Test Supplier", partner_type="supplier"),
        ])
        self.session.flush()
        self.production_order = ProductionOrder(number="PO-TEST", work_order_id=self.work_order.id, service_id=self.service.id, planned_quantity=1, completed_quantity=0, status="planned")
        self.session.add(self.production_order)
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_stock_receipt_issue_and_no_negative_balance(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=5000, unit_cost_piasters=1000,
            source_type="purchase", source_id=1,
        )
        self.session.commit()
        self.assertEqual(stock_balance_milli(self.session, warehouse_id=self.warehouse.id, material_id=self.material.id), 5000)
        with self.assertRaises(DomainError):
            record_stock_movement(
                self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
                movement_type="issue", quantity_milli=5001, unit_cost_piasters=1000,
                source_type="production", source_id=2,
            )

    def test_duplicate_source_movement_rejected(self):
        args = dict(
            warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=1000, unit_cost_piasters=100,
            source_type="purchase", source_id=77,
        )
        record_stock_movement(self.session, **args)
        self.session.commit()
        with self.assertRaises(DomainError):
            record_stock_movement(self.session, **args)

    def test_journal_posting_balances_and_persists(self):
        record = post_journal_entry(
            self.session, entry_number="JV-1", description="Cash sale",
            entry_date=datetime.now(timezone.utc),
            lines=[JournalLine("1110", debit_piasters=1000), JournalLine("4110", credit_piasters=1000)],
        )
        self.session.commit()
        rows = self.session.scalars(select(JournalLineRecord).where(JournalLineRecord.journal_entry_id == record.id)).all()
        self.assertEqual(sum(x.debit_piasters for x in rows), sum(x.credit_piasters for x in rows))
        with self.assertRaises(DomainError):
            post_journal_entry(
                self.session, entry_number="JV-2", description="Bad",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("1110", debit_piasters=1001), JournalLine("4110", credit_piasters=1000)],
            )


    def test_transfer_posts_balanced_pair_and_updates_both_warehouses(self):
        destination = Warehouse(code="WH2", name="Secondary")
        self.session.add(destination)
        self.session.commit()
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=7000, unit_cost_piasters=250,
            source_type="purchase", source_id=91,
        )
        self.session.commit()
        outgoing, incoming = record_stock_transfer(
            self.session, from_warehouse_id=self.warehouse.id,
            to_warehouse_id=destination.id, material_id=self.material.id,
            quantity_milli=2500, unit_cost_piasters=250,
            source_type="transfer", source_id=92,
        )
        self.session.commit()
        self.assertEqual(outgoing.movement_type, "transfer_out")
        self.assertEqual(incoming.movement_type, "transfer_in")
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), 4500)
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=destination.id, material_id=self.material.id
        ), 2500)

    def test_transfer_rejects_insufficient_stock_and_same_warehouse(self):
        with self.assertRaises(DomainError):
            record_stock_transfer(
                self.session, from_warehouse_id=self.warehouse.id,
                to_warehouse_id=self.warehouse.id, material_id=self.material.id,
                quantity_milli=1, unit_cost_piasters=0,
                source_type="transfer", source_id=93,
            )
        destination = Warehouse(code="WH3", name="Third")
        self.session.add(destination)
        self.session.commit()
        with self.assertRaises(DomainError):
            record_stock_transfer(
                self.session, from_warehouse_id=self.warehouse.id,
                to_warehouse_id=destination.id, material_id=self.material.id,
                quantity_milli=1, unit_cost_piasters=0,
                source_type="transfer", source_id=94,
            )

    def test_stock_movement_rejects_boolean_or_fractional_quantity(self):
        for invalid in (True, 1.5, 0):
            with self.subTest(quantity=invalid), self.assertRaises(DomainError):
                record_stock_movement(
                    self.session, warehouse_id=self.warehouse.id,
                    material_id=self.material.id, movement_type="receipt",
                    quantity_milli=invalid, unit_cost_piasters=0,
                    source_type="purchase", source_id=95,
                )


    def test_journal_rejects_unknown_inactive_and_header_accounts(self):
        with self.assertRaisesRegex(DomainError, "Unknown account"):
            post_journal_entry(
                self.session, entry_number="JV-UNKNOWN", description="Unknown account",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("9999", debit_piasters=100),
                       JournalLine("4110", credit_piasters=100)],
            )
        inactive = Account(code="1130", name="Closed cash", account_type="asset", is_active=False)
        header = Account(code="4000", name="Revenue group", account_type="revenue", allow_posting=False)
        self.session.add_all([inactive, header])
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "inactive"):
            post_journal_entry(
                self.session, entry_number="JV-INACTIVE", description="Inactive account",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("1130", debit_piasters=100),
                       JournalLine("4110", credit_piasters=100)],
            )
        with self.assertRaisesRegex(DomainError, "header account"):
            post_journal_entry(
                self.session, entry_number="JV-HEADER", description="Header account",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("4000", debit_piasters=100),
                       JournalLine("1110", credit_piasters=100)],
            )



    def test_sales_invoice_posts_lines_and_balanced_journal_atomically(self):
        customer = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "C001"))
        invoice = post_sales_invoice(
            self.session, invoice_number="INV-001", customer_id=customer.id,
            invoice_date=datetime.now(timezone.utc),
            lines=[
                SalesLineInput("طباعة بنر", 2000, 1500),
                SalesLineInput("تغليف", 1000, 500),
            ],
            receivable_account="1110", revenue_account="4110",
            tax_account="2140", tax_piasters=300,
        )
        self.session.commit()
        self.assertEqual(invoice.subtotal_piasters, 3500)
        self.assertEqual(invoice.total_piasters, 3800)
        self.assertIsNotNone(invoice.journal_entry_id)
        invoice_lines = self.session.scalars(
            select(SalesInvoiceLine).where(SalesInvoiceLine.invoice_id == invoice.id)
        ).all()
        self.assertEqual(len(invoice_lines), 2)
        journal = self.session.get(JournalEntryRecord, invoice.journal_entry_id)
        self.assertEqual(journal.status, "posted")
        journal_lines = self.session.scalars(
            select(JournalLineRecord).where(JournalLineRecord.journal_entry_id == journal.id)
        ).all()
        self.assertEqual(sum(x.debit_piasters for x in journal_lines), 3800)
        self.assertEqual(sum(x.credit_piasters for x in journal_lines), 3800)

    def test_sales_invoice_rejects_duplicate_number_and_invalid_customer(self):
        customer = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "C001"))
        args = dict(
            invoice_number="INV-DUP", customer_id=customer.id,
            invoice_date=datetime.now(timezone.utc),
            lines=[SalesLineInput("طباعة", 1000, 1000)],
            receivable_account="1110", revenue_account="4110",
        )
        post_sales_invoice(self.session, **args)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "already exists"):
            post_sales_invoice(self.session, **args)
        supplier = BusinessPartner(code="S999", name="Test Supplier", partner_type="supplier")
        self.session.add(supplier)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "not a customer"):
            post_sales_invoice(
                self.session, **{**args, "invoice_number": "INV-BAD",
                                 "customer_id": supplier.id}
            )

    def test_sales_invoice_requires_tax_account_when_tax_is_added(self):
        customer = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "C001"))
        with self.assertRaisesRegex(DomainError, "tax account"):
            post_sales_invoice(
                self.session, invoice_number="INV-NOTAX", customer_id=customer.id,
                invoice_date=datetime.now(timezone.utc),
                lines=[SalesLineInput("طباعة", 1000, 1000)],
                receivable_account="1110", revenue_account="4110",
                tax_piasters=100,
            )
        self.session.rollback()



    def _make_invoice(self, number="INV-REC", total_price=10000):
        customer = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "C001"))
        return post_sales_invoice(
            self.session, invoice_number=number, customer_id=customer.id,
            invoice_date=datetime.now(timezone.utc),
            lines=[SalesLineInput("طباعة", 1000, total_price)],
            receivable_account="1110", revenue_account="4110",
        )

    def test_customer_receipt_partial_then_full_payment(self):
        invoice = self._make_invoice()
        self.session.commit()
        self.assertEqual(invoice_outstanding_piasters(self.session, invoice_id=invoice.id), 10000)
        customer = self.session.get(BusinessPartner, invoice.customer_id)
        receipt1 = post_customer_receipt(
            self.session, receipt_number="RC-001", customer_id=customer.id,
            receipt_date=datetime.now(timezone.utc),
            allocations=[(invoice.id, 4000)],
            cash_or_bank_account="1120", receivable_account="1110",
            payment_method="bank", reference="DEP-1",
        )
        self.session.commit()
        self.assertEqual(receipt1.amount_piasters, 4000)
        self.assertEqual(invoice_outstanding_piasters(self.session, invoice_id=invoice.id), 6000)
        receipt2 = post_customer_receipt(
            self.session, receipt_number="RC-002", customer_id=customer.id,
            receipt_date=datetime.now(timezone.utc),
            allocations=[(invoice.id, 6000)],
            cash_or_bank_account="1120", receivable_account="1110",
        )
        self.session.commit()
        self.assertEqual(invoice_outstanding_piasters(self.session, invoice_id=invoice.id), 0)
        journal = self.session.get(JournalEntryRecord, receipt2.journal_entry_id)
        lines = self.session.scalars(
            select(JournalLineRecord).where(JournalLineRecord.journal_entry_id == journal.id)
        ).all()
        self.assertEqual(sum(x.debit_piasters for x in lines), 6000)
        self.assertEqual(sum(x.credit_piasters for x in lines), 6000)

    def test_receipt_rejects_overpayment_duplicate_allocation_and_wrong_customer(self):
        invoice = self._make_invoice("INV-REC-2", 5000)
        self.session.commit()
        customer = self.session.get(BusinessPartner, invoice.customer_id)
        with self.assertRaisesRegex(DomainError, "exceeds"):
            post_customer_receipt(
                self.session, receipt_number="RC-OVER", customer_id=customer.id,
                receipt_date=datetime.now(timezone.utc),
                allocations=[(invoice.id, 5001)],
                cash_or_bank_account="1120", receivable_account="1110",
            )
        self.session.rollback()
        with self.assertRaisesRegex(DomainError, "once per receipt"):
            post_customer_receipt(
                self.session, receipt_number="RC-DUP-LINE", customer_id=customer.id,
                receipt_date=datetime.now(timezone.utc),
                allocations=[(invoice.id, 1000), (invoice.id, 1000)],
                cash_or_bank_account="1120", receivable_account="1110",
            )
        self.session.rollback()
        other = BusinessPartner(code="C002", name="Other Customer", partner_type="customer")
        self.session.add(other)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "different customer"):
            post_customer_receipt(
                self.session, receipt_number="RC-WRONG", customer_id=other.id,
                receipt_date=datetime.now(timezone.utc),
                allocations=[(invoice.id, 1000)],
                cash_or_bank_account="1120", receivable_account="1110",
            )
        self.session.rollback()

    def test_receipt_requires_allocations_and_supported_payment_method(self):
        invoice = self._make_invoice("INV-REC-3", 1000)
        self.session.commit()
        customer = self.session.get(BusinessPartner, invoice.customer_id)
        with self.assertRaisesRegex(DomainError, "At least one"):
            post_customer_receipt(
                self.session, receipt_number="RC-EMPTY", customer_id=customer.id,
                receipt_date=datetime.now(timezone.utc), allocations=[],
                cash_or_bank_account="1120", receivable_account="1110",
            )
        with self.assertRaisesRegex(DomainError, "Unsupported"):
            post_customer_receipt(
                self.session, receipt_number="RC-METHOD", customer_id=customer.id,
                receipt_date=datetime.now(timezone.utc),
                allocations=[(invoice.id, 1000)],
                cash_or_bank_account="1120", receivable_account="1110",
                payment_method="crypto",
            )
        self.session.rollback()



    def _make_supplier_bill(self, number="BILL-001", amount=10000):
        supplier = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "S001"))
        return post_supplier_bill(
            self.session, bill_number=number, supplier_id=supplier.id,
            bill_date=datetime.now(timezone.utc),
            lines=[SupplierBillLineInput("خامات طباعة", "5100", amount)],
            payable_account="2110",
        )

    def test_supplier_bill_posts_balanced_journal_and_tax(self):
        supplier = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "S001"))
        bill = post_supplier_bill(
            self.session, bill_number="BILL-TAX", supplier_id=supplier.id,
            bill_date=datetime.now(timezone.utc),
            lines=[
                SupplierBillLineInput("خامات", "5100", 9000),
                SupplierBillLineInput("خدمة نقل", "5100", 1000),
            ],
            payable_account="2110", input_tax_account="1150", tax_piasters=1500,
        )
        self.session.commit()
        self.assertEqual(bill.subtotal_piasters, 10000)
        self.assertEqual(bill.total_piasters, 11500)
        self.assertEqual(len(self.session.scalars(
            select(SupplierBillLine).where(SupplierBillLine.bill_id == bill.id)
        ).all()), 2)
        journal = self.session.get(JournalEntryRecord, bill.journal_entry_id)
        lines = self.session.scalars(
            select(JournalLineRecord).where(JournalLineRecord.journal_entry_id == journal.id)
        ).all()
        self.assertEqual(sum(x.debit_piasters for x in lines), 11500)
        self.assertEqual(sum(x.credit_piasters for x in lines), 11500)

    def test_supplier_payment_partial_then_full_and_balance(self):
        bill = self._make_supplier_bill()
        self.session.commit()
        supplier = self.session.get(BusinessPartner, bill.supplier_id)
        self.assertEqual(supplier_bill_outstanding_piasters(self.session, bill_id=bill.id), 10000)
        payment1 = post_supplier_payment(
            self.session, payment_number="SPAY-001", supplier_id=supplier.id,
            payment_date=datetime.now(timezone.utc), allocations=[(bill.id, 3500)],
            payable_account="2110", cash_or_bank_account="1120", payment_method="bank",
        )
        self.session.commit()
        self.assertEqual(payment1.amount_piasters, 3500)
        self.assertEqual(supplier_bill_outstanding_piasters(self.session, bill_id=bill.id), 6500)
        payment2 = post_supplier_payment(
            self.session, payment_number="SPAY-002", supplier_id=supplier.id,
            payment_date=datetime.now(timezone.utc), allocations=[(bill.id, 6500)],
            payable_account="2110", cash_or_bank_account="1120",
        )
        self.session.commit()
        self.assertEqual(supplier_bill_outstanding_piasters(self.session, bill_id=bill.id), 0)
        journal = self.session.get(JournalEntryRecord, payment2.journal_entry_id)
        lines = self.session.scalars(
            select(JournalLineRecord).where(JournalLineRecord.journal_entry_id == journal.id)
        ).all()
        self.assertEqual(sum(x.debit_piasters for x in lines), 6500)
        self.assertEqual(sum(x.credit_piasters for x in lines), 6500)

    def test_supplier_payment_rejects_overpayment_and_other_supplier_bill(self):
        bill = self._make_supplier_bill("BILL-OVER", 2000)
        self.session.commit()
        supplier = self.session.get(BusinessPartner, bill.supplier_id)
        with self.assertRaisesRegex(DomainError, "exceeds"):
            post_supplier_payment(
                self.session, payment_number="SPAY-OVER", supplier_id=supplier.id,
                payment_date=datetime.now(timezone.utc), allocations=[(bill.id, 2001)],
                payable_account="2110", cash_or_bank_account="1120",
            )
        self.session.rollback()
        other = BusinessPartner(code="S002", name="Other Supplier", partner_type="supplier")
        self.session.add(other)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "different supplier"):
            post_supplier_payment(
                self.session, payment_number="SPAY-WRONG", supplier_id=other.id,
                payment_date=datetime.now(timezone.utc), allocations=[(bill.id, 1000)],
                payable_account="2110", cash_or_bank_account="1120",
            )
        self.session.rollback()


    def test_customer_statement_tracks_invoice_and_partial_receipts(self):
        invoice = self._make_invoice("INV-STMT", 9000)
        self.session.commit()
        customer = self.session.get(BusinessPartner, invoice.customer_id)
        post_customer_receipt(
            self.session, receipt_number="RC-STMT", customer_id=customer.id,
            receipt_date=datetime.now(timezone.utc),
            allocations=[(invoice.id, 3500)],
            cash_or_bank_account="1120", receivable_account="1110",
        )
        self.session.commit()
        statement = customer_statement(self.session, customer_id=customer.id)
        self.assertEqual(len(statement), 2)
        self.assertEqual(statement[0].document_type, "فاتورة مبيعات")
        self.assertEqual(statement[0].balance_piasters, 9000)
        self.assertEqual(statement[1].document_type, "سند قبض")
        self.assertEqual(statement[1].credit_piasters, 3500)
        self.assertEqual(statement[1].balance_piasters, 5500)

    def test_supplier_statement_tracks_bill_and_partial_payment(self):
        bill = self._make_supplier_bill("BILL-STMT", 8000)
        self.session.commit()
        supplier = self.session.get(BusinessPartner, bill.supplier_id)
        post_supplier_payment(
            self.session, payment_number="SPAY-STMT", supplier_id=supplier.id,
            payment_date=datetime.now(timezone.utc), allocations=[(bill.id, 3000)],
            payable_account="2110", cash_or_bank_account="1120",
        )
        self.session.commit()
        statement = supplier_statement(self.session, supplier_id=supplier.id)
        self.assertEqual(len(statement), 2)
        self.assertEqual(statement[0].document_type, "فاتورة مشتريات")
        self.assertEqual(statement[0].balance_piasters, 8000)
        self.assertEqual(statement[1].document_type, "سند صرف")
        self.assertEqual(statement[1].debit_piasters, 3000)
        self.assertEqual(statement[1].balance_piasters, 5000)

    def test_partner_statements_reject_wrong_partner_type(self):
        customer = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "C001"))
        supplier = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "S001"))
        with self.assertRaisesRegex(DomainError, "Supplier"):
            supplier_statement(self.session, supplier_id=customer.id)
        with self.assertRaisesRegex(DomainError, "Customer"):
            customer_statement(self.session, customer_id=supplier.id)


    def test_purchase_receipt_posts_stock_without_posting_supplier_bill(self):
        supplier = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "S001"))
        receipt = post_purchase_receipt(
            self.session, receipt_number="GRN-001", supplier_id=supplier.id,
            warehouse_id=self.warehouse.id, receipt_date=datetime.now(timezone.utc),
            lines=[PurchaseReceiptLineInput(self.material.id, 2750, 420)],
        )
        self.session.commit()
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), 2750)
        rows = self.session.scalars(
            select(PurchaseReceiptLine).where(PurchaseReceiptLine.receipt_id == receipt.id)
        ).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].unit_cost_piasters, 420)
        self.assertEqual(receipt.status, "posted")
        self.assertIsNone(getattr(receipt, "journal_entry_id", None))

    def test_purchase_receipt_rejects_duplicate_number_and_inactive_material(self):
        supplier = self.session.scalar(select(BusinessPartner).where(BusinessPartner.code == "S001"))
        args = dict(
            supplier_id=supplier.id, warehouse_id=self.warehouse.id,
            receipt_date=datetime.now(timezone.utc),
            lines=[PurchaseReceiptLineInput(self.material.id, 1000, 100)],
        )
        post_purchase_receipt(self.session, receipt_number="GRN-DUP", **args)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "already exists"):
            post_purchase_receipt(self.session, receipt_number="GRN-DUP", **args)
        self.session.rollback()
        self.material.is_active = False
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "inactive"):
            post_purchase_receipt(self.session, receipt_number="GRN-INACTIVE", **args)
        self.session.rollback()


    def test_production_material_issue_reduces_stock_and_records_cost(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=5000, unit_cost_piasters=200,
            source_type="purchase", source_id=900,
        )
        self.session.commit()
        consumption = issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id,
            issue=ProductionMaterialIssueInput(
                line_number=1, warehouse_id=self.warehouse.id,
                material_id=self.material.id, quantity_milli=1500,
                unit_cost_piasters=200,
            ),
        )
        self.session.commit()
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), 3500)
        self.assertEqual(consumption.total_cost_piasters, 300)
        self.assertEqual(consumption.quantity_milli, 1500)
        self.assertGreater(consumption.stock_movement_id, 0)

    def test_production_issue_rejects_duplicate_line_and_insufficient_stock(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=1000, unit_cost_piasters=100,
            source_type="purchase", source_id=901,
        )
        self.session.commit()
        issue = ProductionMaterialIssueInput(
            line_number=1, warehouse_id=self.warehouse.id,
            material_id=self.material.id, quantity_milli=500,
            unit_cost_piasters=100,
        )
        issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id, issue=issue,
        )
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "already exists"):
            issue_material_to_production_order(
                self.session, production_order_id=self.production_order.id, issue=issue,
            )
        self.session.rollback()
        with self.assertRaisesRegex(DomainError, "Insufficient stock"):
            issue_material_to_production_order(
                self.session, production_order_id=self.production_order.id,
                issue=ProductionMaterialIssueInput(
                    line_number=2, warehouse_id=self.warehouse.id,
                    material_id=self.material.id, quantity_milli=1000,
                    unit_cost_piasters=100,
                ),
            )
        self.session.rollback()


    def test_production_material_return_restores_stock_at_original_cost(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=5000, unit_cost_piasters=200,
            source_type="purchase", source_id=990,
        )
        self.session.commit()
        issue = issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id,
            issue=ProductionMaterialIssueInput(
                line_number=1, warehouse_id=self.warehouse.id,
                material_id=self.material.id, quantity_milli=2000,
                unit_cost_piasters=200,
            ),
        )
        self.session.commit()
        returned = return_material_from_production(
            self.session, production_order_id=self.production_order.id,
            returned=ProductionMaterialReturnInput(
                line_number=1, consumption_id=issue.id, quantity_milli=750,
            ),
        )
        self.session.commit()
        self.assertEqual(returned.total_cost_piasters, 150)
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), 3750)

    def test_production_return_cannot_exceed_issue_or_reference_other_order(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=2000, unit_cost_piasters=100,
            source_type="purchase", source_id=991,
        )
        self.session.commit()
        issue = issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id,
            issue=ProductionMaterialIssueInput(
                line_number=1, warehouse_id=self.warehouse.id,
                material_id=self.material.id, quantity_milli=1000,
                unit_cost_piasters=100,
            ),
        )
        self.session.commit()
        other_order = ProductionOrder(
            number="PO-OTHER", work_order_id=self.work_order.id,
            service_id=self.service.id, planned_quantity=1,
            completed_quantity=0, status="planned",
        )
        self.session.add(other_order)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "exceeds"):
            return_material_from_production(
                self.session, production_order_id=self.production_order.id,
                returned=ProductionMaterialReturnInput(
                    line_number=1, consumption_id=issue.id, quantity_milli=1001,
                ),
            )
        self.session.rollback()
        with self.assertRaisesRegex(DomainError, "does not belong"):
            return_material_from_production(
                self.session, production_order_id=other_order.id,
                returned=ProductionMaterialReturnInput(
                    line_number=1, consumption_id=issue.id, quantity_milli=1,
                ),
            )
        self.session.rollback()


    def test_production_waste_records_cost_without_changing_stock(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=3000, unit_cost_piasters=200,
            source_type="purchase", source_id=992,
        )
        self.session.commit()
        issue = issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id,
            issue=ProductionMaterialIssueInput(
                line_number=1, warehouse_id=self.warehouse.id,
                material_id=self.material.id, quantity_milli=2000,
                unit_cost_piasters=200,
            ),
        )
        self.session.commit()
        before = stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        )
        waste = record_production_waste(
            self.session, production_order_id=self.production_order.id,
            waste=ProductionWasteInput(
                line_number=1, consumption_id=issue.id,
                quantity_milli=250, reason="قص زائد",
            ),
        )
        self.session.commit()
        self.assertEqual(waste.total_cost_piasters, 50)
        self.assertEqual(waste.reason, "قص زائد")
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), before)

    def test_production_waste_cannot_exceed_remaining_after_returns(self):
        record_stock_movement(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id,
            movement_type="receipt", quantity_milli=2000, unit_cost_piasters=100,
            source_type="purchase", source_id=993,
        )
        self.session.commit()
        issue = issue_material_to_production_order(
            self.session, production_order_id=self.production_order.id,
            issue=ProductionMaterialIssueInput(
                line_number=1, warehouse_id=self.warehouse.id,
                material_id=self.material.id, quantity_milli=1000,
                unit_cost_piasters=100,
            ),
        )
        self.session.commit()
        returned = return_material_from_production(
            self.session, production_order_id=self.production_order.id,
            returned=ProductionMaterialReturnInput(
                line_number=1, consumption_id=issue.id, quantity_milli=400,
            ),
        )
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "exceeds"):
            record_production_waste(
                self.session, production_order_id=self.production_order.id,
                waste=ProductionWasteInput(
                    line_number=1, consumption_id=issue.id,
                    quantity_milli=601, reason="هالك",
                ),
            )
        self.session.rollback()


    def test_production_time_captures_machine_and_labor_cost_snapshots(self):
        machine = Machine(
            code="M-TIME", name="Outdoor printer", process_type="print",
            running_cost_piasters_per_hour=6000,
        )
        self.session.add(machine)
        self.session.flush()
        self.production_order.machine_id = machine.id
        entry = record_production_time(
            self.session, production_order_id=self.production_order.id,
            entry=ProductionTimeEntryInput(
                line_number=1, machine_minutes=30, labor_minutes=15,
                labor_cost_per_hour_piasters=2400,
            ),
        )
        self.session.commit()
        self.assertEqual(entry.machine_cost_piasters, 3000)
        self.assertEqual(entry.labor_cost_piasters, 600)
        self.assertEqual(entry.machine_cost_per_hour_piasters, 6000)
        machine.running_cost_piasters_per_hour = 12000
        self.session.commit()
        self.assertEqual(entry.machine_cost_piasters, 3000)
        self.assertEqual(entry.machine_cost_per_hour_piasters, 6000)

    def test_production_order_actual_cost_aggregates_time_entries(self):
        machine = Machine(
            code="M-COST", name="Indoor printer", process_type="print",
            running_cost_piasters_per_hour=6000,
        )
        self.session.add(machine)
        self.session.flush()
        self.production_order.machine_id = machine.id
        record_production_time(
            self.session, production_order_id=self.production_order.id,
            entry=ProductionTimeEntryInput(
                line_number=1, machine_minutes=30, labor_minutes=30,
                labor_cost_per_hour_piasters=3000,
            ),
        )
        self.session.commit()
        cost = production_order_actual_cost(
            self.session, production_order_id=self.production_order.id
        )
        self.assertEqual(cost.material_piasters, 0)
        self.assertEqual(cost.machine_piasters, 3000)
        self.assertEqual(cost.labor_piasters, 1500)
        self.assertEqual(cost.total_piasters, 4500)

    def test_production_cost_summary_uses_only_accepted_output_for_unit_cost(self):
        machine = Machine(
            code="M-SUM", name="Printer", process_type="print",
            running_cost_piasters_per_hour=6000,
        )
        self.session.add(machine)
        self.session.flush()
        self.production_order.machine_id = machine.id
        record_production_time(
            self.session, production_order_id=self.production_order.id,
            entry=ProductionTimeEntryInput(
                line_number=1, machine_minutes=30, labor_minutes=30,
                labor_cost_per_hour_piasters=3000,
            ),
        )
        record_production_output(
            self.session, production_order_id=self.production_order.id,
            output=ProductionOutputInput(
                line_number=1, accepted_quantity_milli=800,
                rejected_quantity_milli=200, rejection_reason="عيب جودة",
            ),
        )
        self.session.commit()
        summary = production_order_cost_summary(
            self.session, production_order_id=self.production_order.id
        )
        self.assertEqual(summary.accepted_quantity_milli, 800)
        self.assertEqual(summary.rejected_quantity_milli, 200)
        self.assertEqual(summary.cost.total_piasters, 4500)
        self.assertEqual(summary.unit_cost_piasters, 5625)

    def test_production_cost_summary_has_no_unit_cost_without_good_output(self):
        summary = production_order_cost_summary(
            self.session, production_order_id=self.production_order.id
        )
        self.assertEqual(summary.accepted_quantity_milli, 0)
        self.assertIsNone(summary.unit_cost_piasters)

    def test_production_order_actual_cost_rejects_unknown_order(self):
        with self.assertRaisesRegex(DomainError, "not found"):
            production_order_actual_cost(self.session, production_order_id=99999)

    def test_production_time_rejects_duplicate_lines_and_closed_orders(self):
        first = record_production_time(
            self.session, production_order_id=self.production_order.id,
            entry=ProductionTimeEntryInput(line_number=1, labor_minutes=10),
        )
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "already exists"):
            record_production_time(
                self.session, production_order_id=self.production_order.id,
                entry=ProductionTimeEntryInput(line_number=1, labor_minutes=5),
            )
        self.session.rollback()
        self.production_order.status = "completed"
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "not open"):
            record_production_time(
                self.session, production_order_id=self.production_order.id,
                entry=ProductionTimeEntryInput(line_number=2, labor_minutes=5),
            )
        self.session.rollback()

    def test_partial_production_output_tracks_good_and_rejected_separately(self):
        output = record_production_output(
            self.session, production_order_id=self.production_order.id,
            output=ProductionOutputInput(
                line_number=1, accepted_quantity_milli=600,
                rejected_quantity_milli=50, rejection_reason="عيب طباعة",
            ),
        )
        self.session.commit()
        self.assertEqual(output.accepted_quantity_milli, 600)
        self.assertEqual(output.rejected_quantity_milli, 50)
        self.assertEqual(self.production_order.completed_quantity, Decimal("0.600"))
        self.assertEqual(self.production_order.status, "in_progress")

    def test_production_output_closes_order_at_planned_good_quantity(self):
        record_production_output(
            self.session, production_order_id=self.production_order.id,
            output=ProductionOutputInput(line_number=1, accepted_quantity_milli=700),
        )
        self.session.commit()
        record_production_output(
            self.session, production_order_id=self.production_order.id,
            output=ProductionOutputInput(line_number=2, accepted_quantity_milli=300),
        )
        self.session.commit()
        self.assertEqual(self.production_order.completed_quantity, Decimal("1.000"))
        self.assertEqual(self.production_order.status, "completed")
        with self.assertRaisesRegex(DomainError, "not open"):
            record_production_output(
                self.session, production_order_id=self.production_order.id,
                output=ProductionOutputInput(line_number=3, accepted_quantity_milli=1),
            )

    def test_rejected_output_requires_reason_and_good_quantity_cannot_exceed_plan(self):
        with self.assertRaisesRegex(DomainError, "reason"):
            record_production_output(
                self.session, production_order_id=self.production_order.id,
                output=ProductionOutputInput(
                    line_number=1, accepted_quantity_milli=0,
                    rejected_quantity_milli=10,
                ),
            )
        self.session.rollback()
        with self.assertRaisesRegex(DomainError, "exceeds"):
            record_production_output(
                self.session, production_order_id=self.production_order.id,
                output=ProductionOutputInput(line_number=1, accepted_quantity_milli=1001),
            )
        self.session.rollback()


    def test_finished_goods_receipt_is_separate_and_prevents_duplicate(self):
        product = FinishedProduct(code="FG1", name="Banner print", base_unit="m2")
        self.session.add(product)
        self.session.flush()
        record_production_output(
            self.session, production_order_id=self.production_order.id,
            output=ProductionOutputInput(line_number=1, accepted_quantity_milli=1000),
        )
        self.session.commit()
        receipt = receive_finished_goods(
            self.session, number="FGR-001",
            production_order_id=self.production_order.id,
            product_id=product.id, warehouse_id=self.warehouse.id,
        )
        self.session.commit()
        self.assertEqual(receipt.quantity_milli, 1000)
        self.assertEqual(finished_goods_balance_milli(
            self.session, warehouse_id=self.warehouse.id, product_id=product.id
        ), 1000)
        self.assertEqual(stock_balance_milli(
            self.session, warehouse_id=self.warehouse.id, material_id=self.material.id
        ), 0)
        with self.assertRaisesRegex(DomainError, "already received"):
            receive_finished_goods(
                self.session, number="FGR-002",
                production_order_id=self.production_order.id,
                product_id=product.id, warehouse_id=self.warehouse.id,
            )
        self.session.rollback()

    def test_finished_goods_cannot_be_received_before_order_completed(self):
        product = FinishedProduct(code="FG2", name="Poster", base_unit="piece")
        self.session.add(product)
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "completed"):
            receive_finished_goods(
                self.session, number="FGR-003",
                production_order_id=self.production_order.id,
                product_id=product.id, warehouse_id=self.warehouse.id,
            )
        self.session.rollback()


if __name__ == "__main__":
    unittest.main()
