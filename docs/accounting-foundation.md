# ERP v2 — Accounting foundation

## Implemented in this milestone
- EGP amounts are represented internally as integer piastres.
- Decimal conversion uses explicit commercial rounding (ROUND_HALF_UP).
- Journal lines cannot have negative amounts, both debit and credit, or zero value.
- Journal entries require at least two lines, positive totals, unique account codes, and exact debit/credit equality.
- Pure accounting rules are isolated from the web/database layer for deterministic testing.

## Verification
Run from the repository root:

```bash
python -m unittest discover -s tests -v
```

## Important limitation
This is the first accounting core, not a completed general ledger. It is not yet connected to invoices, receipts, inventory movements, production orders, or financial reports. Do not use it for live bookkeeping until those workflows, permissions, audit controls, migrations, backup/restore, and end-to-end tests are implemented and accepted.
