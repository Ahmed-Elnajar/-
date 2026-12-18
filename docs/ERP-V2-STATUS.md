# ERP v2 — engineering status and acceptance boundary

## Implemented foundation
- Monetary primitives: integer EGP piastres, Decimal conversion and balanced journal validation.
- Extensible SQLAlchemy domain tables for users, warehouses, materials, machines, services, machine/material compatibility, work orders, production orders, stock movements, chart of accounts, journal headers/lines and audit events.
- Domain services for physical purchase receipts into warehouse stock, immutable stock movement creation, duplicate-source prevention, strict quantity/identifier validation, negative-stock prevention, paired warehouse transfers, journal persistence with active/postable account validation, and sales invoice posting with integer-piastre line totals, optional tax liability and an automatically balanced receivable/revenue journal.
- Unit tests for monetary conversion, journal balance, schema constraints, stock ledger behaviour, costing arithmetic, customer receipts, supplier bills/payments and partner statements.
- GitHub Actions workflow definition for the unit-test suite.

## Not production-ready
The existing FastAPI application remains the legacy single-device pilot and does not yet use the new ERP v2 domain tables in its screens or document workflows. There is no completed authentication/authorization, LAN deployment, database migration framework, Arabic UI integration, accounting-period close, costing method policy (FIFO/weighted average), configurable tax rules, data import/reconciliation, automated backup/restore, or Windows installer for ERP v2. Sales invoice posting, customer receipt posting, supplier bill posting and allocated supplier payments are implemented as tested domain services but are not yet exposed through the Arabic UI. Receipts and supplier payments support partial or full allocation to posted invoices/bills for one customer/supplier, with overpayment and cross-party allocation rejected. Supplier bills support a separate input-tax account when tax is applied. Unallocated customer advances are not yet supported.

The stock ledger service assumes a caller-managed transaction. The transfer service writes paired transfer-out/transfer-in rows in that transaction; callers must commit or roll back the transaction as a unit. Concurrency-safe stock reservation/locking and database-level transfer-pair enforcement remain unimplemented. Production costing is a calculation foundation, not a full routing/work-center costing engine.

## Required release gates
1. Run all tests in CI and retain successful run evidence.
2. Add migration scripts and verify upgrade from a copy of the legacy database.
3. Implement login, password hashing, role/permission checks, CSRF protection for browser forms, and audit logging.
4. Integrate master data, stock, production, sales, purchasing, receipts/payments and double-entry posting through atomic document transactions. Sales invoices, customer receipts, supplier bills and supplier payments now have tested domain-service foundations; UI integration, customer advances and report export remain outstanding. Chronological customer and supplier statement domain helpers have now been added and tested; opening balances and brought-forward balances are not yet supported.
5. Add account master and validate posted journal lines against active accounts.
6. Add stock valuation policy, returns, adjustments, transfers and period-end reconciliation.
7. Add Arabic reports: trial balance, income statement, balance sheet, cash flow, customer/supplier statements, inventory valuation and job profitability.
8. Add LAN deployment, PostgreSQL configuration, backup/restore and concurrency tests.
9. Import legacy Excel data into a staging area, produce exception reports, and reconcile opening balances before approval.
10. Build and test the Windows installer on a clean Windows machine and publish a versioned release.

## Safe use
Do not use the current branch for live financial books or opening balances. Treat all records as test data until the release gates above are completed and the user approves the reconciled opening balances.


## Branding and tenant identity
- Bundled the user's supplied Roya Brand logo artwork as the default program identity. The committed WebP is a reduced-resolution copy for efficient display; the artwork, colors, Arabic and English wordmarks, and composition are retained.
- Added persistent company profile settings to the Windows/local pilot: company name, phone, address, tax number, and logo upload (PNG/JPG/WEBP up to 3 MB).
- Added visible ownership/development notice: "حقوق الحفظ والتطوير محفوظة لشركة رؤية براند" and technical administration contact "م. أحمد النجار — 01062167763".
- Tenant logo and contact details are stored in the local app data directory and displayed in the application header. The default Roya Brand identity remains the program attribution.
- This is an initial branding/settings implementation only. Printing the tenant logo on every invoice/report, role-protected settings, and a formal commercial license/ownership agreement are not yet implemented.


## Partner statements foundation
- Added chronological customer statement helper: posted sales invoices increase the receivable balance; posted receipt allocations reduce it.
- Added chronological supplier statement helper: posted supplier bills increase payable; posted payment allocations reduce it.
- Both helpers support optional inclusive date bounds and exclude unposted receipts/payments.
- These are domain helpers only. They do not yet include opening balances, unallocated advances/credits, brought-forward balance calculation for a date-filtered view, or Arabic UI/report export.


## Physical purchasing and goods receipt
- Added a distinct purchase goods-received note (GRN) with supplier, destination warehouse, receipt date and numbered material lines.
- Posting a goods receipt creates matching immutable stock-ledger receipt movements in the same caller-managed transaction.
- Goods receipt does not create a supplier payable or accounting journal. The supplier's financial invoice remains a separate supplier-bill document, preventing double booking.
- Tests cover stock quantity changes, receipt-line persistence, duplicate document rejection and inactive-material rejection.
- This first version does not yet match goods receipts to supplier bills, support partial deliveries/returns, or enforce concurrency-safe stock reservations.


## Production material issue foundation
- Added a production material consumption record linked to a production order, warehouse, material and immutable stock movement.
- The issue service accepts multiple numbered issue lines per production order, rejects duplicate line numbers, closed/missing production orders, inactive warehouses/materials and insufficient stock.
- Posting an issue reduces warehouse on-hand quantity and stores the issued quantity, unit-cost snapshot and extended cost in integer piastres.
- The unit cost is explicitly supplied by the caller for now. FIFO/weighted-average valuation, automatic valuation-layer selection, material returns, waste/scrap capture and full WIP/general-ledger posting are not implemented yet.
- Caller must commit or roll back the consumption row and stock movement together; concurrent stock issue protection remains outstanding.


## Production material returns
- Added a production material return document linked to the originating material-consumption line.
- Returned quantity is posted back into the same warehouse and material at the original issue cost snapshot, with an immutable stock-ledger receipt movement.
- Cumulative returns are validated against the original issue quantity; cross-order references and duplicate return line numbers are rejected.
- Tests cover stock restoration, cost reversal amount, over-return rejection and invalid issue references.
- Returns remain caller-transaction-managed. Waste/scrap capture, work-in-progress accounting and automatic valuation-layer costing are still outstanding.


## Production waste capture
- Added a waste record linked to the originating production material issue.
- Waste is costed at the original issue cost snapshot and does not create a stock receipt/issue movement because the material was already issued to production.
- Cumulative material returns plus recorded waste cannot exceed the originating issue quantity; duplicate lines, invalid order links and missing/oversized reasons are rejected.
- Tests cover cost calculation, unchanged warehouse stock and quantity validation after prior returns.
- Waste capture is not yet posted to a WIP/production variance general-ledger account; transaction commit/rollback remains caller-managed.


## Finished goods receipt foundation
- Added a separate finished-product master, receipt document and immutable finished-goods stock ledger. Finished products are not stored as raw materials and do not alter raw-material balances.
- A receipt is allowed only for a completed production order with accepted output, active product and active warehouse. One receipt per production order is enforced by a unique database constraint; duplicate receipt numbers are rejected.
- Receipt quantity and unit cost are snapshotted from accepted production output and the production cost summary. Receipt header and stock movement must be committed or rolled back in the caller's transaction.
- Tests cover completed-order requirement, receipt quantity, duplicate prevention and isolation from raw-material stock.
- Finished-goods issues/sales, returns, valuation layers, WIP/GL posting and database-level concurrency locking are not yet implemented.

## Production output reporting
- Added production time entries for machine runtime and labor minutes, linked to production orders. Machine hourly rates are read from the machine master and both machine/labor rates are snapshotted on each entry; costs use minute-based half-up rounding. Duplicate lines, inactive/mismatched machines, zero-duration entries and closed orders are rejected.
- Added production output records with separate accepted and rejected quantities.
- Rejected quantity requires a reason and is not counted as completed good production.
- Accepted quantities accumulate against the production order's planned quantity; the order moves to in-progress on first report and completed when the planned good quantity is reached.
- Tests cover partial output, rejection reasons, overproduction prevention and automatic completion.
- Added a read-only actual-cost summary per production order: issued materials less unused-material returns, plus snapshotted machine and labor costs. Recorded material waste remains included in consumed material cost.
- Added a production cost summary showing accepted/rejected quantities and rounded cost per accepted unit; rejected output is excluded from the good-unit denominator, and unit cost remains undefined until accepted output exists.
- These summaries do not yet post WIP, production variance or finished goods to accounting/inventory. Finished-goods receipt must use a separate product ledger rather than the raw-material stock ledger. Concurrent completion posting still requires database-level locking.
