import unittest
from datetime import datetime, timezone
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.accounting import AccountingError, JournalLine
from app.domain_models import Account, ERPBase, Material, Warehouse, StockMovement, JournalLineRecord
from app.domain_services import (
    DomainError, calculate_production_cost, line_cost_piasters,
    record_stock_movement, record_stock_transfer, stock_balance_milli, post_journal_entry,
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
        self.material = Material(code="MAT1", name="Banner", material_type="banner", base_unit="m2")
        self.session.add_all([
            self.warehouse, self.material,
            Account(code="1110", name="Cash", account_type="asset"),
            Account(code="4110", name="Sales", account_type="revenue"),
        ])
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
        inactive = Account(code="1120", name="Closed cash", account_type="asset", is_active=False)
        header = Account(code="4000", name="Revenue group", account_type="revenue", allow_posting=False)
        self.session.add_all([inactive, header])
        self.session.commit()
        with self.assertRaisesRegex(DomainError, "inactive"):
            post_journal_entry(
                self.session, entry_number="JV-INACTIVE", description="Inactive account",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("1120", debit_piasters=100),
                       JournalLine("4110", credit_piasters=100)],
            )
        with self.assertRaisesRegex(DomainError, "header account"):
            post_journal_entry(
                self.session, entry_number="JV-HEADER", description="Header account",
                entry_date=datetime.now(timezone.utc),
                lines=[JournalLine("4000", debit_piasters=100),
                       JournalLine("1110", credit_piasters=100)],
            )



if __name__ == "__main__":
    unittest.main()
