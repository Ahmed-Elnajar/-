import unittest

from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain_models import (
    ERPBase, Machine, MachineMaterial, Material, Warehouse, StockMovement,
)


class DomainSchemaTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        ERPBase.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_schema_contains_expandable_erp_domains(self):
        names = set(inspect(self.engine).get_table_names())
        self.assertTrue({
            "erp_users", "warehouses", "materials", "machines", "services",
            "machine_materials", "work_orders", "production_orders",
            "stock_movements", "journal_entries", "journal_lines", "audit_events",
        }.issubset(names))

    def test_machine_material_pair_is_unique(self):
        with Session(self.engine) as session:
            warehouse = Warehouse(code="WH1", name="Main")
            material = Material(code="MAT1", name="Banner 380", material_type="banner", base_unit="m2")
            machine = Machine(code="PRN1", name="Outdoor printer", process_type="wide_format")
            session.add_all([warehouse, material, machine])
            session.flush()
            session.add(MachineMaterial(machine_id=machine.id, material_id=material.id))
            session.commit()
            session.add(MachineMaterial(machine_id=machine.id, material_id=material.id))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_stock_movement_rejects_zero_quantity(self):
        with Session(self.engine) as session:
            warehouse = Warehouse(code="WH1", name="Main")
            material = Material(code="MAT1", name="Banner", material_type="banner", base_unit="m2")
            session.add_all([warehouse, material])
            session.flush()
            session.add(StockMovement(
                warehouse_id=warehouse.id,
                material_id=material.id,
                movement_type="issue",
                quantity=0,
                unit_cost_piasters=100,
                source_type="production",
                source_id=1,
                source_line=1,
            ))
            with self.assertRaises(IntegrityError):
                session.commit()


if __name__ == "__main__":
    unittest.main()
