# Roadmap

## Debt And Expense Phase — Approved Slice 1

- [x] Add reusable expense categories and monthly targets, three-month actual-spending suggestions, and confirmed Expenses Summary updates through the existing workbook routing.
- [x] Create a new expense category from upload review with a $0 starting budget. Verified in the Google Sheets test workbook that the December summary had blank Planned and $17.35 Actual, and that re-uploading the same CSV left exactly one matching transaction and the same Actual total.

- [x] Add Bill Pay Lab for current and next cycles, displayed balances, destination grouping, confirmed transfers, and saved and releasable bill set-asides.
- [x] Plan monthly set-asides for yearly bills and subscriptions in main savings, with catch-up targets and one renewal payment.
- [x] Count annual monthly set-asides in paycheck and debt payoff forecasts, and count only the remaining funding need at renewal.
- [x] Prefill an editable one-payment review in Bill Pay Lab from the selected debt strategy.
- [x] Show cleared payment history and separate fees on the linked debt's detail page.
- [x] Stop funding recurring regular bills after their last owed month or annual renewal while retaining history and existing set-asides.
- [x] Review and confirm several unconfirmed recurring bill amounts together from the selected Lab pay cycle.
- [x] Verify payday bill confirmation in the sandbox. Confirming a demo bill at $55.00 against its $40.00 estimate raised the funding total from $65.00 to $80.00. The other bill stayed pending and its $25.00 estimate remained in the total.
- [x] Verify Bill Pay Lab posting against the Google Sheets test workbook. A synthetic $20.00 Adobe withdrawal posted to DEC row 69 under Adobe. Resubmitting returned “No duplicate was added,” and a scan of all 12 month tabs found exactly one matching row. The run used a separate synthetic database.
- [x] Add a reusable Sheets test launcher with its own demo data and CSV review, pinned to a Google test workbook. User verified the browser walkthrough produced one post across repeated submissions.
- [x] Route budget uploads and cleared Lab payments by posted workbook year and month. Check every upload destination before writing. Annual workbook IDs are configured per installation.
- [x] Match posted deposits to scheduled paydays, forecast separate project-based wages and weekly per diem, and optionally use income left after bills in a debt scenario.
- [x] Estimate federal withholding separately using the pay stub and an editable traditional 401(k) rate.
- [x] Separately approved read-only bill transfer checklist: automatic next-paycheck window through the following distinct saved payday, inclusive, funding deadlines, per-destination totals with main-savings default, unsaved deselection and recurrence previews. No commitment/transfer/payment writes or affordability claim. Visual acceptance pending.

- [x] Explicit recurring bill/debt links and user-controlled regular monthly baselines, with audit/replay/stale safeguards. Future unconfirmed estimates use the baseline; confirmed and historical amounts are preserved. See `docs/PRODUCT.md`.
- [x] Plan lender-reported remaining due and optional extra per linked debt billing month. Fund and clear the combined payment in the Lab, with explicit release of excess set-asides.
- [x] Set default payment fees per bill, override them for one payment, and retain the fee in the Lab while matching one bank withdrawal and posting one Sheets row.
- [x] Link app debts to the existing Debt Snowball worksheet and preview input updates before a confirmed write.
- [x] Confirm payoff with a lender-reported zero balance and stop planning payments for the linked bill while preserving history.

- [x] Debt inventory and dated balance history: separate liabilities, optional terms, explicit status, per-card purchase assumptions, confirmed absolute balances, and preserved corrections. See `docs/PRODUCT.md`. Visual acceptance pending.
- [x] Separately approved fixed-payment single-card estimate: unchanged APR/12 monthly approximation, no new purchases, editable unsaved scenario and schedule. Visual acceptance pending. Issuer-specific accrual/minimum-payment formulas remain unsupported.
- [x] Separately approved unsaved multi-debt snowball/avalanche scenarios, $0 hypothetical extra default, same-envelope rollover and monthly allocation comparison. Generic APR/12 model only; no affordability claim or saved strategy. Visual acceptance pending.
- [ ] Separately scope lender-specific calculations, persistent strategy selection, or verified available-money integration. No comprehensive paycheck allocation, expense recommendation, or Sheets redesign is included in the comparison.

This roadmap records approved project direction and implementation milestones. The importer/refactor baseline is verified through `22d38f3` with 45 tests. Monthly/yearly subscription recurrence, externally labeled coverage, and subscription controls are implemented, verified, and accepted by the user, as specified in `docs/PRODUCT.md`. Obligation editing/account support is also implemented. Older phase entries below retain context; they are not an accurate summary of completed refactoring.

- [x] Implement approved monthly/yearly subscriptions within the selected forecast horizon, separate charge history, future-only amount changes, inactive/covered suppression, and visible externally covered subscriptions. Existing entries opt in explicitly. User visual acceptance recorded on 2026-10-29; see `docs/PRODUCT.md` for the durable contract.

Product direction: expected incoming/outgoing amounts and timing, with later APR/APY-informed money placement. Rate behavior is not yet scoped. Separate user logins are outside product scope; deployment access protection remains a separate decision.

## Current Milestone - Income Calendar Persistence Foundation

- [x] Add confirmed checking/savings export balances with difference review and separate vault/CD baseline coverage. Preserve history and prevent replay; ambiguous ordering requires selection. User approved the revised first-use workflow; visual acceptance remains pending.

- [x] Add saved CSV reviews, confirmed Posted account balance effects, exact transfer/manual matching, explicit duplicate decisions, and effective-dated roundup destinations. Unresolved identities, differing posting dates, and balance conflicts remain pending. User visual acceptance remains pending; see `docs/PRODUCT.md` for boundaries.

- [x] Add account/vault names, types, purposes, confirmed dated balance snapshots, corrections/history, and migration preservation. User approved this focused setup slice before session end; real data stays local/ignored.
- [x] Add account-wide funding protection, explicit ordinary-account eligibility review, policy history, and partitioned known-balance totals with missing balances/date ranges. Vault protection survives metadata/type edits. User visual acceptance recorded on 2026-11-05. This does not implement transfers, bill commitments, or spendable balances.
- [x] Track bill set-asides and explicit releases in the Lab. Show recorded balances, set-asides, and uncommitted amounts in Accounts, with a separate bill breakdown.
- [x] Record confirmed manual transfers atomically with paired balance snapshots, protected-source overrides, stale-form and replay safeguards, and preserved history. Later absolute snapshots replace balances without reapplying prior transfers. Bill commitments/releases remain unfinished; see `docs/PRODUCT.md` for date/as-of limits.
- [x] Add approved CSV movement preview: source detection/fallback, signed amounts/reported balances, Posted-only review, likely transfer/Roundup recognition, exact manual-match suggestions, and uncertainty/duplicate flags. Review only; confirmed application and persistent matching remain unfinished. User verified the preview with their export and approved the commit on 2026-11-08.
- [x] Add a read-only all-income paycheck preview using funding deadlines, a $100 split trigger, and shortfalls for review. See `docs/PRODUCT.md`.

- [x] Add approved monthly Bill recurrence and estimates based on confirmed amounts from the previous three calendar months, with a manual starting-estimate fallback, per-month confirmation, and recalculation of future unconfirmed charges. Existing entries opt in explicitly. Implemented and approved for commit on 2026-10-29; 129 tests and live-response checks passed. Explicit user visual acceptance is not yet recorded. See `docs/PRODUCT.md`.

- [x] Add approved obligation editing and named payment-account creation/renaming, optional account assignment, identity preservation, and migration/recovery coverage.
- [x] Add approved subscription inactive/covered behavior, explicit owed-versus-placeholder decisions, coverage links, confirmed reactivation, retained unpaid occurrences, and private confirmation history.

- [x] Add approved Bill/Subscription classification and separate deadline-sorted sections while preserving existing obligations as Bills. Recurrence remains deferred; editing is implemented in the following slice.

- [x] Approved individual manual bill occurrences: exact-cent amounts, due dates, default/override funding buffers, deadline-sorted listing, persistence/migration/recovery tests. Real local bill-planning data approved; recurring schedules, reservations, and payments remain separate future slices.

- [x] Add approved 1–365 day forecast selection, defaulting to 90, with validated URL input and no database changes.

- [x] Add the approved read-only 90-day projected-income view across sources, with exact-cent known totals and explicit unknown amounts. No database migration or received-income behavior.

The approved yearly-selection slice adds a source/year-labeled calendar, batch Draft creation, and skipping already-saved dates. Manual selection replaces PDF importing for the current workflow. Visual browser acceptance remains pending.

Architecture approved: retain Flask and Google Sheets; use SQLAlchemy/Alembic; design toward one central PostgreSQL-backed financial dataset accessed from both computers. The user approved real local pay dates, expected-net projections, and individual bill-planning records as a limited prototype exception to synthetic-only development. Local records do not synchronize. Deployment, purchases, and existing bank-data migration are not approved.

- [x] Add nullable expected-net source defaults and per-payday overrides in integer cents, editable through the source page, with migration preservation and synthetic recovery coverage.

- [x] Define income sources and draft official pay dates with stable IDs and source relationships.
- [x] Add explicit database sessions and an initial Alembic migration; importing modules creates no database.
- [x] Add create/read operations, input validation, database constraints, and whole-operation rollback.
- [x] Verify migrations, repeat upgrades, persistence across reopen, and synthetic backup recovery.
- [x] Run all 45 baseline tests alongside persistence acceptance tests (58 total passing); committed as `ff0b6a5`.
- [x] Approved browser creation/viewing of sources and draft pay dates, with validation and redirect after saving. Interface acceptance tests added; browser visual review remains pending.
- [ ] Test PostgreSQL migrations and transactional behavior before real financial use.

## Approved Development Direction - Dependency Gates

1. Finish this persistence slice, then the small draft calendar interface.
2. Use manual yearly payday selection instead of PDF extraction for now; add occurrence exceptions, recurring schedules, and a configurable 90-day forecast in separately approved slices. Expected money is never treated as received money.
3. Connect the existing importer to shared transaction/account identity before actual-income reconciliation; preserve positive-magnitude Sheets output while retaining explicit bank movement in new records.
4. Add bill candidates/instances, funding deadlines, recommendations, and shortfall views. Bring verified balances and commitment accounting forward before confirming reservations.
5. Add payment attempts, partial payments, autopay tracking, transfers, and risk; bill-payment clearance requires user confirmation even when other matching can be automatic.
6. Complete balance/pending reconciliation, then category budgets and discipline, rollover/closing, manual splits and rule management, and the nightly check-in/dashboard. Each requires a separately approved slice.

Hosting, authentication, backup/recovery, operating costs, and shared deployment require a separate review. The external nightly reminder is not an app integration to rebuild. Detailed business decisions such as matching thresholds, holiday rules, and closing/review policies must be resolved before their respective implementations.

## Phase 0 - Repository Foundation

Status: In progress

- [x] Clone the GitHub repository under `C:\Users\Jaypr\Python-Projects`.
- [x] Confirm the repository is connected to `origin/main`.
- [x] Create a local `.venv` for development.
- [x] Record current runtime dependencies in `requirements.txt`.
- [x] Add reusable AI collaboration documentation.
- [x] Add project roadmap and changelog files.
- [ ] Review and commit the foundation updates after user approval.

## Phase 1 - Legacy App Triage

Status: In progress

Identify the current bugs and pain points before restructuring application code.

- [ ] List known bugs from user experience.
- [ ] Identify which current bugs will become obsolete because of planned features.
- [ ] Confirm the smallest set of fixes needed before restructuring.
- [x] Establish a repeatable local verification command beyond syntax checks.

## Phase 2 - Incremental Restructure

Status: Planned

Restructure the current Flask script into clearer project boundaries while preserving behavior unless a behavior change is explicitly approved.

Candidate boundaries to discuss before implementation:

- Flask routes and web UI
- Transaction parsing
- Categorization rules
- Duplicate detection
- Google Sheets access
- Reporting and logs
- Tests and sample fixtures

## Phase 3 - Feature Planning

Status: Planned

After current problems and restructuring direction are understood, define the next feature set.

- [ ] Capture the user's feature idea.
- [ ] Decide which planned features replace current buggy behavior.
- [ ] Document approved requirements before implementation.
- [ ] Build features as small verified slices.

### Reset TEST - approved slice

- [x] Add a TEST-only reset with explicit confirmation for imported constants in H, I, K, O, and P, rows 69–383.
- [x] Preserve formulas, formatting, live months, and local reports/logs; verify boundaries and confirmation with mocked tests.
- [x] User verification through the local app against TEST; a read-only follow-up confirmed no constant values remain in the reset columns within rows 69–383.
- [ ] Decide how future transaction-section row expansion is represented and how imports are prevented from overflowing into the following section. Current reset deliberately leaves rows below 383 untouched.

## Phase 4 - Budgeting Architecture Design

Status: Planned

After the current characterization-test and legacy-restructure work is complete, revisit the target budgeting architecture before implementing budgeting features. The architecture must account for the difference between the monthly budget view and paycheck-based funding decisions.

Approved future responsibilities to design before implementation:

- Recurring bill templates and period-specific bill instances.
- Pay-calendar import/parsing from employer-provided source files.
- User review, correction, and confirmation of detected pay dates.
- Pay-schedule storage that preserves historical schedules and supports future schedule changes.
- Fund-by date calculation using configurable safety buffers.
- Paycheck-to-bill allocation across calendar-month and calendar-year boundaries.
- Automatic split-funding recommendations across multiple paychecks.
- Manual allocation overrides that preserve the distinction between recommended and user-selected allocations.
- Paycheck-oriented funding views and optional Google Sheets output.

Do not implement these modules during the current characterization-test work. Use the requirements in `docs/PRODUCT.md` when architecture design resumes.

## Approved Future Updates

- [ ] Add a single **Sync to Google Sheets** button in the app. Show a preview of proposed changes grouped by worksheet and publish only after confirmation. Keep routine updates in the app and preserve the workbook’s charts and formatting for visual review.

## Maintenance Backlog

- Revisit matching both sides of a transfer when they post on different dates if it becomes a recurring reconciliation issue. The current workflow prioritizes forecasting and setting aside bill money at least three days before it is due.

## Parking Lot

These ideas are not approved requirements yet.

- Enhanced budgeting analytics
- Spending trend visualization
- User authentication
- Cloud deployment
- Improved UI/UX
- Budget forecasting tools
