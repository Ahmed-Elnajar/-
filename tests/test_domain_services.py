import unittest
from datetime import datetime, timezone
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.accounting import AccountingError, JournalLine
from app.domain_models import ERPBase, Material, Warehouse, StockMovement, JournalLineRecord
from app.domain_services import (
    DomainError, calculate_production_cost, line_cost_piasters,
    record_stock_movement, stock_balance_milli, post_journal_entry,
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
        self.session.add_all([self.warehouse, self.material])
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


if __name__ == "__main__":
    unittest.main()
