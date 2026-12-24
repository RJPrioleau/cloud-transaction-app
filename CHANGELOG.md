# Changelog

## Unreleased

- Hybrid projections count confirmed payoffs before allocating spare budget and avoid counting them again when matching Sheets payments arrive.

- Bill Pay Lab accepts optional extras for unsent linked debts in Current and Next as soon as they appear, including future billing months.

- Dashboard and Bill Pay Lab show separate Autopay and manual payment steps for linked debts. Matching Autopay preserves the manual reserve. Each withdrawal has its own clearance and Sheets receipt.

- Saved biweekly rollovers combine into one monthly target payment in Bill Pay Lab, debt planning and monthly setup. Voluntary extras remain separate.

- Previous cycle is available on the Dashboard and in Bill Pay Lab for read-only payment review.

- Dashboard and Bill Pay Lab share payment progress, account coverage and replenishment warnings. SoFi Savings (Bill Pay) includes a $100 cushion.

- Saved CSV reviews support opt-in duplicate learning, Manage Learned Patterns and a batch recheck.
- Subscriptions support six-month renewals and an optional out-of-pocket first charge before gradual savings begin.

- Saved CSV imports recognize unique duplicate transactions across bank type and amount formatting changes. The batch list flags potential duplicates for review.

- Monthly setup now compares app and worksheet balances and supports individual accounts and independent summary sections.

- Review payments from another account and optionally update the future payment account. Earlier open bills link directly to the Lab, where autopay and funding status appear separately.

- Confirmed statements carry through movement review, Sheets and Lab withdrawal matching. Dashboard and Bill Pay Lab show a compact completion message for cleared and posted cycles.

- CSV review can clear a bill before posting to Sheets. Bill Pay Lab shows expected and actual withdrawals with separate confirmation controls.

- Bill Pay Lab offers a different-amount Sheets withdrawal for explicit confirmation on sent and autopay bills.

- Saved CSV transfers recognize named SoFi Vault worksheet labels and reject ambiguous matches.

- Select all in the Post column checks or clears eligible rows on the current Sheets review page. Posting still requires a separate click.

- Added payoff order, budget and monthly bill choices to debt creation. Hybrid worksheet preview now assigns new debts to unused template slots.

- Linked unsent bills in Bill Pay Lab now use confirmed hybrid minimums less posted payments. Standalone one-time deposits can be labeled without a recurring source (migration 0043).

- Added monthly minimum review and automatic reallocation to the hybrid payoff plan and its Debt Snowball projection.

- The hybrid plan automatically counts posted Sheets payments against the monthly budget without deducting them again from recorded balances.

- The Hybrid plan shows monthly rollover by debt, added cash, payoff milestones, balance progress and projected savings over regular payments alone.

- Added a saved hybrid payoff plan with variable monthly extras, balance-based recalculation, posted-payment review and a reviewed Debt Snowball worksheet update. Migration 0042 adds the local plan table.

- Exclude the blocked cryptography 51.0.1 wheel on Windows ARM64 and report the Application Control import failure directly at startup.

- Payment review and monthly previews offer to remember a changed Sheets tracker category for a recurring bill or subscription. Approval updates the local default, including suggestions for linked pending Sheets posts, and preserves prior receipts.

- Saved CSV Imports suggests a three-day overlap through today for each account. The balance screen separates reviewed duplicates, posted rows awaiting review and pending bank rows.

- Closing balance confirmation is required before reviewing pending CSV transactions. Review them in any order afterward. Older exports can be confirmed for history without replacing newer balances.

- Correct an unlinked applied CSV transaction to a transfer with a preview. The original account keeps its recorded balance effect.

- Separate posted debits or credits on the same account with different dates and running balances no longer trigger seven-day transfer matching. Uncertain cross-date matches require an explicit selection.

- Saving a CSV or confirming its closing balance now skips unique exact matches to previously reviewed posted rows. Expand the skipped count to inspect original records.

- The CSV balance review shows the proposed closing balance, posted money in and out, unexplained differences and a suggested next export date. A unique matching date and running balance exclude overlap from the calculation only. You can still select a closing row manually.

- CSV reviews compare manual and imported transfer candidates by date, signed amount, source and destination. Missing counterparties stay unknown.

- Saved CSV reviews now compare the selected possible duplicate side by side with the current row. The comparison highlights matching, different and unknown values. You still choose the outcome.

- Added optional remembered Sheets categories for recurring bills and subscriptions. Future cleared payments reuse the schedule default, and a one-time override leaves it intact.

- Added Undo clearance for unposted bill payments, with restored set-asides, correction history, and protection against stale or uncertain Sheets posts. The sandbox includes two same-amount withdrawals for rehearsing a correction.

- Added a local Bill Pay Lab sandbox with a separate database and simulated worksheet, downloadable demo exports from before and after Adobe posts, and a confirmed sandbox-only reset.

- Added a durable Needs Sheets posting queue and posting receipts with workbook, worksheet, and category. Retrying after a failed local receipt save uses the worksheet duplicate check.

- Added a Sheets review for cleared bill payments. It targets the posted month, reuses the existing duplicate key, and requires confirmation before posting a row or correcting an existing category.

- Added manual matching of sent bill payments to eligible confirmed CSV withdrawals. A match marks the bill cleared and releases only its set-asides, with no additional balance posting.

- Added Bill Pay Lab payment tracking for funded bills, with amount, sent date, funding account, and a cross-cycle list awaiting clearance. Undo Sent allows corrections while preserving set-asides and payment history.

- Added Bill Pay Lab with current and next pay cycles, recorded balance review, grouped funding by destination, confirmed transfers, and persistent per-bill set-asides. Release and stale-state checks protect against reallocation and duplicate recording.

- Added manual income-source assignment for confirmed incoming external CSV movements, including historical deposits already included in balances. Source pages show received amounts and posted dates separately from projections. Migration `0016_income_deposits` adds links to existing movements. Optional editable Reimbursement and One-time tags distinguish individual deposits on the source page.

- The bill transfer checklist automatically plans for the first saved payday on or after today and includes funding deadlines through the following distinct saved payday, including that day. Both dates are required.

- Added a read-only bill transfer checklist through the next saved payday, with inclusive funding deadlines, explicit main-savings default, assigned-account grouping, selected-bill totals, separate past-due review, and stale-checklist detection. Missing recurring occurrences are previewed without persistence; linked debt baselines and estimate labels are preserved. No financial records, assignments, or Sheets data change.

- Added unsaved snowball/avalanche scenarios with editable hypothetical extra funding ($0 default), linked baseline prefills and temporary unlinked payment inputs. Same-envelope rollover, capped payments, monthly allocations, payoff months, and complete-only interest-savings comparison use an explicit APR/12 approximation. No affordability calculation, saved strategy, migration, financial-record changes, or Sheets writes.

- Added confirmed one-to-one debt/recurring-bill links and regular payment baselines (`0015_debt_bill_links`). Future planning stays at the baseline even if the lender minimum or a confirmed charge falls to zero. Explicit changes preserve audit history and refresh only future unconfirmed estimates; historical/confirmed charge amounts and debt facts remain unchanged. No extra-payment targets, payment reconciliation, fee splits, or Sheets writes.

- Added an unsaved fixed-payment credit-card payoff estimate, standalone or prefilled from debt inventory. Uses explicitly acknowledged unchanged-APR/no-new-purchases assumptions and APR/12 monthly interest with half-up cent rounding. Includes relative-month schedule, final-payment capping, non-amortization validation, and bounded incomplete results. No recorded financial facts, payments, pending activity, or Sheets data are changed.

- Added separate debt inventory and dated liability balance history (`0014_debt_inventory`). Supports optional terms, precise APRs, per-card purchase assumptions, unknown balances, source/reason and same-date correction links, stale/replay guards, atomic opening balances, and guarded populated downgrade. No payoff, payment, asset-balance, forecast, or Sheets behavior is changed.

- Review completion: nearby-date transfer warnings now cover re-exports from the same account as well as opposite-side exports. A changed posting date requires review or explicit confirmation of a separate real movement before another balance effect.

- Recognize roundup transfers from the bank's `ROUNDUP` Type even when Description is generic. Display bank Type alongside descriptions during export-balance confirmation. Positive roundup amounts still require review; routing remains effective-dated and explicit.

- Added confirmed export balance initialization/reconciliation with visible differences, latest-Posted evidence selection, ambiguous-order review, snapshot history, stale/replay guards, and protected-decrease acknowledgment. Covered file-account movements do not replay; vault/CD transfer legs retain separate starting-date coverage. No existing financial data is reset or inferred during migration.

- Added persistent CSV reviews, confirmed Posted balance effects, per-account historical/same-date decisions, explicit transfer/duplicate matching, protected-outflow acknowledgment, effective-dated roundup destinations, and pending-review visibility. Saving alone changes no balances. Uncertain and conflicting rows remain pending; cross-date transfer reconciliation remains unfinished. Added atomicity, replay, overlap, correction, migration preservation, and recovery tests. Legacy Sheets importing is unchanged.

- Added read-only CSV movement preview with filename-based source identification and explicit fallback selection, exact signed cents, reported balances, type/status review, transfer/vault/Roundup candidates, and exact manual-transfer suggestions. Pending/missing/unrecognized statuses are excluded; malformed values, sign conflicts, duplicate-looking rows, and uncertain identities remain visible. No upload persistence, schema change, local balance write, or Sheets write; existing importer behavior is preserved.

- Added confirmed From/To/Amount/Date transfers with paired absolute balance snapshots and preserved history. Protected sources require an explicit override without changing their policy. Rejects stale starting balances, ordinary replay, unknown/insufficient funds, invalid dates, same-account moves, and overflow. Later snapshots do not replay transfer history. Added atomic-failure, correction, migration, and backup recovery tests. No bank action or bill commitment is initiated.

- Added account-wide funding policies and a balance overview: vaults stay protected, ordinary accounts require explicit review, missing balances remain excluded, and every known balance is counted once. Confirmed policy changes retain history and leave balances unchanged; metadata/type edits cannot silently release protection. Added migration preservation, rollback/replay checks, and policy backup recovery coverage. These classifications precede bill commitments and are not spendable-balance calculations.

- Added Account/Vault type, vault purpose, and confirmed manual dated balance snapshots with correction history. Account renames retain financial references; unknown balances remain distinct from zero. New account/balance forms consume successful-submission tokens. Added migration preservation, exact-cent validation, same-date correction ordering, rollback, foreign-key, and backup recovery coverage. Transfers, commitments, protection enforcement, and spendable-balance calculations remain for the next slice.

- Added opt-in monthly Bills, starting-estimate fallback, and per-month accurate-amount confirmation. Estimates average only confirmed values from the previous three calendar months, using integer cents with half-up rounding. Confirmation updates future unconfirmed estimates atomically without altering other confirmed amounts or charges due today/earlier. Added explicit historical-entry linking, amount-basis labels, forecast integration, month uniqueness, shared date anchoring, migration/recovery and rollback coverage. Confirmation is separate from payment status; existing records remain unenrolled/unconfirmed.

- Added opt-in monthly/yearly subscription schedules, distinct saved charges within the selected 1–365 day forecast, month-end/leap-year anchoring, and schedule/date uniqueness. Amount/status changes affect only dates after today; inactive/covered schedules remain visible without future separate funding. Added external coverage labels and separate subscription sections, outgoing forecast totals, migration preservation, transactional SQLite table rebuilds, and recurrence/recovery tests. Existing subscriptions remain one-time until explicitly enabled.

- Added subscription Active/Inactive/Covered controls with explicit unpaid-charge responsibility, reference-only placeholders, coverage links, and confirmed amount/date on activation. Retains old unpaid occurrences when creating a newly confirmed charge; prevents repeated creation for the same next date. Added transactional status history, migration-preservation, and recovery coverage. Existing entries remain Active/owed until explicitly classified.

- Added editing for existing bills/subscriptions and optional named payment accounts. Accounts can be created and renamed; linked obligations retain their references. Edits preserve identity, update classification, and recalculate funding deadlines. Migration preserves existing records with unassigned accounts; added validation, foreign-key, migration, and backup recovery coverage. Subscription lifecycle controls remain separate.

- Added Bill/Subscription classification to obligation entry and separate sections with shared funding-deadline behavior. Migration preserves existing records as Bills; added classification validation, grouping/order, migration-preservation, and backup recovery coverage. No recurring generation is introduced.

- Added manual individual bill-planning records, with exact-cent amounts, due dates, default three-calendar-day funding buffers and per-occurrence overrides. Lists obligations by funding deadline; records do not reserve money or initiate payments. Added migration, validation, persistence, income-preservation, and backup recovery coverage. Real local bill planning approved.

- Made the projected-income horizon selectable from 1–365 days, defaulting to 90. Dates, known totals, and unknown-amount notices update together; invalid input displays an error without a misleading total. Selection is preserved in the URL without changing financial records.

- Added a read-only 90-day projected-income page across saved income sources. Uses per-payday overrides before defaults, lists dates chronologically, totals known amounts in integer cents, and flags missing amounts. No database migration or actual-income/balance changes.

- Added expected take-home pay defaults and per-payday overrides, stored as integer cents with nonnegative constraints. Blank amounts mean unknown/inherit; zero is explicit. Added amount forms, projected displays, migration preservation, validation, and backup recovery tests. User approved real local pay-calendar/expected-net planning data; shared deployment and other financial workflows remain gated.

- Added a yearly payday selector labeled with the income source and year. Users click dates and save them together as Draft; saved dates are marked and skipped on repeated submission. Includes leap-year, validation, persistence, source-isolation, and batch-rollback coverage. PDF calendar importing is deferred.

- Added the synthetic-data Draft Income Calendar interface: create/list sources, add/view chronological draft dates, optional periods/references, validation, session form tokens, and redirect-after-save behavior. Database access occurs only on calendar requests; importer behavior is preserved.

- Added the synthetic-development income-calendar persistence foundation using SQLAlchemy/Alembic: income sources, draft official pay dates, create/read operations, validation, database constraints, transaction rollback, and SQLite backup/recovery tests. Existing importer and Flask routes remain unchanged.
- Added an expandable MISC review in browser reports, grouped by exact description with separate added/duplicate counts and decimal totals; no automatic category changes.
- Added a browser Budget Name summary with separate added and duplicate counts and decimal amount totals above the detailed transaction tables.
- Added `Budget Name` to newly generated browser and CSV transaction reports for both added and duplicate entries; existing report files remain unchanged.
- Added a managed local start/restart/status/stop workflow with an exclusive localhost listener and startup source fingerprint, avoiding stale overlapping app processes. Updated the batch launcher to use it.
- Categorized descriptions beginning with `Roundup ` as `Round up Transfer`, matching the savings-summary label instead of falling back to `MISC`.
- Fixed upload read-quota exhaustion by finding the destination row from already-fetched worksheet values, eliminating per-cell reads and skipping the search for duplicate-only uploads.
- Added a confirmed TEST-only reset for imported constant values in H/I/K/O/P rows 69–383, preserving formulas, formatting, and other workbook content. Added boundary, live-month rejection, and one-use confirmation tests.
- Extracted missing-credentials and general upload-error pages into templates, preserving messages, return links, HTTP status codes, and legacy escaping behavior.
- Moved the results-page layout into `templates/report.html`, preserving summary formatting, transaction HTML, download links, styling, and legacy escaping behavior.
- Moved the home-page upload form into `templates/upload.html`, preserving its content, styling, and default month selection.
- Moved Google service-account authentication and workbook/month selection into `budget_sheet.py`; the Flask route retains configuration and its missing-credentials response.
- Extracted uploaded-file processing into `upload_processing.py`, preserving validation messages, file-save order, account detection, and combined transaction sorting.
- Consolidated worksheet duplicate checking and transaction writes in `budget_sheet.py`, preserving the row-69 start and writable columns.
- Moved upload-log file appending into `upload_report.py`, preserving existing entries and the header-on-file-creation behavior.
- Moved CSV report file writing into `upload_report.py`, preserving UTF-8 encoding, CSV formatting, and overwrite behavior; verified with report-file and upload-route tests.
- Added initial transaction processor characterization tests for CSV and XLSX parsing.
- Added project collaboration instructions and continuity workflow.
- Added roadmap for legacy triage, incremental restructuring, and later feature planning.
- Added a product baseline document for current behavior and open decisions.
- Documented future pay-calendar and paycheck-allocation requirements for later budgeting architecture design.
- Updated setup documentation to match the newer project workflow.

## 2026-09-29

- Stabilized transaction upload workflow in commit `45b66c0`.
- Cloned the GitHub-backed repository into the standard `Python-Projects` workspace.
