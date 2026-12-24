# Product Baseline

## Current Purpose

### Annual Sheets routing

The posted date picks the annual budget workbook and its month tab. A December 2026 transaction uploaded in January goes to DEC in the 2026 workbook. A December bill whose withdrawal posts on January 2 goes to JAN in the next workbook while its December due date still drives funding. Mixed uploads group transactions by destination and preflight all required workbook tabs and their transaction data before writing. The browser report shows outcomes by destination. If a write fails after preflight, review the reported destination before retrying; earlier successful writes are checked for duplicates on retry.

Annual workbook IDs are supplied by year through `BUDGET_SPREADSHEET_ID_YYYY`. The configured 2026 workbook name is a fallback for 2026. Other years require an explicit ID. Legacy TEST imports and both sandbox modes use their existing worksheet destinations. A cleared payment retains its resolved workbook ID across retries; its posting receipt still records the workbook, month, and category.

### Project wages, per diem, and actual paychecks

From the income source, enter dated project assumptions for two weeks of wages at a flat hourly rate and expected weekly hours. The app reconciles one pay stub's gross wages, taxes, benefits, other deductions, and net pay before using its effective tax-withholding rate for an estimate. The estimated taxes and entered per-check deductions are subtracted from gross. A saved payday override takes precedence. Dated assumptions take effect on the applicable saved payday, without prorating a transition check.

The optional federal calculation uses federal taxable wages and federal tax withheld from the same stub. Projected federal taxable wages subtract the federal-exempt portion of fixed deductions and an editable traditional 401(k) contribution calculated as a percentage of gross. Leave that contribution out of expected fixed deductions when using the percentage. The remaining taxes use their combined effective rate from the stub, including any state withholding. This method estimates withholding and does not model state-specific rules or payroll tax limits.

Per diem is a separate weekly income line, with its own daily rate, days per week, and first scheduled deposit. When the deposit date is unknown, the amount is visible in project settings and excluded from dated funding. The full weekly amount enters the paycheck funding preview once the schedule is entered.

An assigned regular posted deposit can be matched to one unused payday for its source. Wednesday suggests Friday when that date exists. The operator confirms or chooses another known date. The match saves the expected amount at confirmation alongside the actual deposit, while preserving the official payday and future assumptions. A matched check is no longer projected as new money in the paycheck funding preview.

The paycheck preview feeds an optional, unsaved debt comparison for a selected month. Bill funding comes first, and uncovered regular debt payments reduce the estimate available for extra debt. A bill funding gap blocks a positive forecast-based extra payment. The operator chooses the amount, which the comparison uses once in its first month. No debt payment or set-aside is saved.

Each strategy can open the first suggested extra payment in a Bill Pay Lab review. The handoff preselects the recommended linked debt and the portion of new extra money applied to it, after using any freed regular payments. It applies to one billing month. The operator can select and review a different editable linked debt, change the extra, and confirm the lender's remaining due. Opening or changing the draft creates no allocation. Saving updates the cycle's payment plan, and setting aside money remains a separate confirmation in the Lab.

### Local Bill Pay Lab Sandbox

The sandbox launcher serves the same local planning and saved-import routes on port 5001, with its own browser session and SQLite database under ignored `instance/sandbox/`. It has a local simulated worksheet and blocks the legacy upload and TEST reset routes that connect to the real workbook. The production and regular local app do not register the sandbox controls. The confirmed sandbox reset clears all sandbox business records and simulated worksheet rows without touching the regular database. Reloading the demo after reset creates a new scenario dated for the current day.

The demo includes synthetic balances, current/next pay cycles, and four bills. The first bank-format CSV has two Posted expenses and omits Adobe while its payment is awaiting clearance in the Lab. The second export includes the Posted Adobe withdrawal. An imported Posted row may still be pending the operator's review. The sandbox exercises the same confirmation, matching, and Sheets receipt workflow, including the duplicate-key check, against local simulated rows.

The regular app and sandbox share navigation for Bill Pay Lab, Saved CSV Imports, Accounts, Bills, and Income on workflow pages. Sandbox navigation includes a link back to the demo and simulated worksheet.

The Sheets test workspace uses port 5002, its own database per test workbook, and a separate browser session. It uses the same demo, saved CSV review, and explicit posting confirmation as the sandbox. Saved CSV Imports accepts only exports generated in that workspace, and each demo run includes a distinct Adobe withdrawal description. Confirmed posts use the explicitly configured Google test workbook ID. Reset affects the local demo database only.

### Autopay followed by a manual debt payment

When a linked Autopay debt has both a regular amount and a rollover or optional extra, one funding target covers both. The regular withdrawal includes the payment fee. Confirm a reviewed posted withdrawal before recording any manual payment. The regular payment saves the manual amount at confirmation. Its separate payment key shares the original funding key for reserve accounting. Only the regular share is released, including when a single set-aside spans both payments. The remainder stays locked until the second clearance. The Lab carries an open manual payment across pay cycles.

The second payment can be marked Sent after the first posts or matched directly to a separate reviewed CSV withdrawal. Each bank movement is used once and has an independent Sheets receipt. The cycle counts the obligation once. Both withdrawals must clear before the obligation counts as posted, and both need receipts for cycle completion. Undo the manual step before correcting the Autopay match. Existing combined payment records are unchanged.

### Directed debt rollover

A confirmed payoff saved in the Hybrid plan counts against its payment month’s budget when the debt balance is zero. A matching Sheets payment for the same debt, month and amount replaces that entry in the calculation, even if the posting day differs.

An explicitly saved biweekly rollover in Hybrid settings continues a paid debt's released amount every 14 days from its first rollover date, independent of the original final installment. Group dates by calendar month into the linked target's single payment. The target's lender minimum stays separate. Count posted amounts toward the minimum then rollover, and keep voluntary Lab extras separate. The projection reserves the directed amount before allocating surplus and reports any gap against the unchanged budget. General projected surplus is never automatically committed in the Lab. Paid-off targets stop receiving future payments. Monthly setup preserves existing populated worksheet values.

### Account coverage and cycle progress

Previous cycle uses the latest two distinct saved paydays on or before today. Funding deadlines must be after the older payday and on or before the newer payday. The Dashboard links to a read-only Bill Pay Lab list using saved schedules and latest payment statuses. No historical balance snapshot is inferred. Current and Next retain their funding controls.

Dashboard and Bill Pay Lab share the selected cycle's payment status bar and dated account coverage. Committed includes active set-asides across all cycles plus the portion of each uncleared Sent payment exceeding its own same-account reserves. Cleared and voided payments add nothing. Still to fund uses the remaining selected-cycle amounts, including monthly renewal targets. Earlier open amounts are shown separately and included in required balances. Unassigned amounts are flagged outside the totals. Money reserved elsewhere counts at its holding account and is flagged for review before payment.

Only the account named SoFi Savings (Bill Pay) has a $100 coverage cushion. Underfunded means obligations exceed the recorded balance. Cushion depleted means obligations are covered but the cushion is incomplete. Replenishment is the positive gap to obligations plus cushion. Missing balances or an incomplete payday window give Unknown. Next cycle is a preview using today's recorded balances. Coverage does not reserve funds, make transfers, project the holding vault or establish spendable cash.

### Bill Pay Lab Funding

The Dashboard shows Current and Next pay cycles using Bill Pay Lab funding deadlines. The current view counts unpaid, sent, and bank-matched payments once each. Open items from earlier deadlines visible in the Lab are listed separately. Monthly savings targets for later annual renewals are outside the payment count. The next view previews how many planned payments still need funding. Viewing either cycle does not save funding, payment, or Sheets changes.

#### Annual bill savings

Choose **Yearly** for annual bills such as registration. Yearly subscriptions use the same funding workflow. Select the main savings account in Bill Pay Lab's **Annual bill savings** settings to see monthly targets for annual renewals alongside regular bills. Historical due dates and recorded payments stay available. A regular yearly bill uses its last confirmed renewal amount or the starting estimate.

Use **Already funded elsewhere** on an annual renewal to reserve its remaining amount in another account with enough uncommitted money. Protected money requires an explicit override. The reservation is for the selected renewal and counts in the Lab and paycheck forecast. It leaves the recorded balance and annual savings setting intact. Release that set-aside and reserve the money in the payment account after moving it there, then record the payment.

The Lab divides the amount still needed at the start of a month by the remaining funding months, up to 12, rounding up to the cent. A partially funded monthly target carries across that month's pay cycles. At a new month, a shortfall raises the target for the remaining months. When the funding deadline is in the displayed pay cycle, the Lab shows the full amount still needed. Confirm all or part of the target as a set-aside. Each set-aside belongs to the renewal, and only a fully funded renewal can be recorded as one payment. The next renewal has a separate target. No transfers or reservations are created by a preview.

With main savings selected, the paycheck preview uses the same monthly targets before showing income left after bills. It plans monthly contributions from checks in that month and recalculates later targets based on contributions actually recommended by the preview. At the renewal's funding deadline, only the amount left after saved and projected set-asides is required. The debt comparison uses those same after-bill amounts and blocks a forecast-based extra while the selected month still has a funding gap.

Accounts shows the recorded balance, active bill set-asides, and uncommitted amount per account. Uncommitted equals the recorded balance less active set-asides, with a floor of zero and a visible shortfall if commitments exceed the balance. Missing balances stay unknown. General bill funding totals only uncommitted amounts from accounts marked Available. Click the overall set-aside total or an account's total to see its bill breakdown. Multiple active allocations for the same bill occurrence in an account are grouped into one row. The breakdown is read-only.

#### Approved debt payment planning scope

- For a linked debt bill, enter the lender-reported remaining amount due for the current billing cycle. An explicit zero means the cycle needs no required funding.
- Enter an optional extra amount for the same cycle, including when the remaining due is zero. Show the required and optional amounts separately and allow confirmed set-asides before the payment is sent.
- Track a single withdrawal unless the linked Autopay debt has a separate manual extra as described above. Preserve earlier payment history and the regular baseline.
- Use **Plan this payment** on unsent linked debts visible in Current or Next, including later billing months. Change the optional extra or enter zero until payment tracking starts. Previous is read-only. The saved total drives Lab funding, the checklist, and the paycheck preview for that occurrence. Migration `0024_debt_cycle_plans` adds an empty table keyed by debt link and billing month.
- Lowering the plan leaves the allocation in place. **Release excess** frees only the amount above the plan and leaves account balances and transfers intact. If excess is kept through clearance, it remains active and can be released from **Active set-asides**. Undo clearance restores the portion released when the payment cleared.

#### Approved payment fee scope

- Save a default fee per bill, including zero, and allow a one-payment override without changing the default. Include the fee in the amount to fund before sending the payment.
- Match the combined amount to one posted bank withdrawal. Retain the payment and fee amounts separately in app history and preserve the regular payment baseline.
- Post one Sheets row for the full withdrawal under the bill's category.
- Open **Payment fee settings** from Bills to save a default. Recurring bills and subscriptions share the default across occurrences. In Bill Pay Lab, enter a one-payment fee override or leave it blank to use the default. An explicit zero waives the fee. The fee applies only when the planned payment amount is positive, including when a lender shows zero due and the user chooses to pay extra.
- The Lab, checklist, and paycheck preview include an applicable fee in the funding amount. Sent records retain the fee alongside the full amount so later settings changes leave payment history intact. Migration `0025_bill_payment_fees` starts saved defaults and historical payment fees at zero and creates an empty override table.

Bill Pay Lab at `/bills/lab` is the workflow for reviewing recorded balances and funding a pay cycle. Current cycle begins with the latest saved payday on or before today. Next cycle begins with the first saved payday after today. Each uses the following distinct payday as its inclusive funding-deadline cutoff. Earlier deadlines still due during the current cycle and past-due rows shown in that cycle are unchecked for review. The Lab uses confirmed charge amounts where available, otherwise planning amounts and projected occurrences. Unassigned bills use an explicitly chosen destination. Existing set-asides retain their destination until released.

Cleared payment review uses the same workbook and month routing as saved CSV posting, including the December cutover. A completed CSV posting receipt for the same movement and destination preselects its category.

The Lab shows one funding action per destination with a bill breakdown. The amount still needed subtracts set-asides for those specific bills. Existing balances reduce the move only when the operator explicitly chooses to keep part of the destination balance for those bills. That portion is assigned in funding-deadline order. Confirming a completed transfer uses the selected source, approved balance review, and existing transfer protection rules. A transfer and its set-asides save or roll back together. Set-asides alone never change balances. Active set-asides across cycles limit use of both source and destination balances inside the Lab. Older or external account activity may leave a shortfall, which the Lab flags.

Reopening the Lab shows funded and remaining amounts. Releasing an allocation retains its history and leaves the transfer and snapshot balances intact. A saved commitment never expires merely because its cycle ends. Account pages opened from the Lab link back to the same cycle and destination selection and return there automatically after recording a balance.

For a funded bill, record a payment already sent from its funding destination with the actual date and amount, up to the amount set aside. The Lab shows payments awaiting clearance across cycles and retains the whole set-aside while the payment is Sent. One payment may be marked Sent per bill occurrence. Undo Sent retains the old entry in history and allows a correction while leaving funding and balances intact.

After reviewing a Posted external withdrawal in Saved CSV Imports, find it under the sent payment in the Lab. Eligible withdrawals are confirmed (including already-included history), unused, and match the payment account and exact amount, with a posted date on or after the date sent. The operator confirms the match using the bank description. A confirmed match marks the bill Cleared, links the withdrawal once, and releases the bill's set-asides in the same transaction. Confirming the match has no further effect on balances. An ordinary bill or subscription without a Sent entry can also be cleared from multiple withdrawals already posted to the same worksheet under the bill name. Candidates share the payment account and billing month. Confirming that the selected charges fully settled the bill releases its set-aside and records clearance locally without writing to Sheets again. A subscription configured for two withdrawals requires exactly two selected charges and explicit confirmation. The Lab shows progress while it waits for both.

Undo clearance is available before Sheets posting. It records the old match in correction history, returns the payment to Sent, restores exactly the set-asides released by that clearance, and makes the withdrawal eligible for matching again. Balances and confirmed import rows stay intact. A posting receipt or an unresolved Sheets posting attempt blocks the correction. A Sheets form opened before rematching must be refreshed to review the replacement withdrawal.

Every cleared payment without a local posting receipt appears in Needs Sheets posting, including older payments. Review for Sheets previews the original withdrawal, configured workbook, and worksheet for the posted month. Confirm the workbook, posted year, worksheet, and exact budget category. Existing description rules suggest categories when known. The legacy date/amount/account/description key prevents creating a duplicate in that worksheet, and the regular transaction columns carry the expense as a positive magnitude. A single matching row with another category requires explicit confirmation before changing only its category cell. Multiple matching rows and category formulas require direct review in Sheets.

The Lab saves a receipt when Sheets adds the row, updates its category, or confirms an existing matching row in the requested category. Posted to Sheets shows the 20 most recent cleared payments with receipts, including their workbook, worksheet, and last confirmed category. A failed or uncertain first posting remains in the queue. If Sheets wrote the row and saving the receipt failed, retry the same payment so the duplicate check can find the row and record the receipt without writing it twice. Existing cleared payments start without receipts so they can be verified against Sheets. Clearing a payment never posts it automatically, and review does not adjust balances or run a normal CSV upload.

For a recurring bill or subscription, optionally remember the confirmed category when posting to Sheets. The default belongs to the schedule, so the next matched payment is prefilled even if the bank changes a reference number or description. An unchecked override affects only the payment being reviewed. The saved category and posting receipt are written together after Sheets confirms the category. Existing description rules can suggest the first category, and if they yield MISC a whole bill-name keyword can suggest a known category with the same label. A suggestion still requires review and has no effect on matching withdrawals or the legacy CSV uploader.

### Assign Received Deposits to Income Sources

Open a confirmed incoming external movement in Saved CSV Imports and choose its income source. A deposit already covered by a recorded balance is eligible. Pending rows, duplicate rows, withdrawals, and transfers between tracked accounts are excluded. Each movement can be assigned once, with its posted date and amount shown under Received deposits on the income source page. The assignment has no balance effects and leaves expected pay and the payday calendar intact. An income source can receive a deposit without a scheduled payday. The optional Reimbursement and One-time tags can be used independently or together and edited from the saved import row. They are labels for received deposits and do not change projections or savings balances. Description rules, scheduled-payday reconciliation, and assignment corrections are deferred.

### Read-Only Bill Transfer Checklist for the Next Paycheck

User approved `/bills/funding`: total selected bill funding requirements by destination, automatically planning for the earliest saved payday on or after today across income sources. The next distinct saved payday is the inclusive funding-deadline cutoff, so a bill due on that day is covered by the earlier check. Multiple sources on the same date count as one date for the window. A bill due after payday qualifies when its funding buffer places its deadline within the window. The user explicitly chooses their existing main-savings account as the default for unassigned bills; existing payment-account assignments take precedence. No account is inferred from its name. The default and selections apply to this calculation only, without changing assignments or saving preferences.

Upcoming obligations, including those with a missed funding deadline but a due date today or later, are checked initially. Saved past-due records are shown separately and unchecked because payment status is unavailable; the user can include only those still needing money. Deselecting a paid/already-funded item affects this calculation only. No missing historical recurring charges are invented. The checklist requires both a planned payday and a later saved payday to calculate totals. Unknown/missing default destinations block totals. Reference-only charges are excluded; zero-dollar obligations remain explicit. Funding totals are full selected planning amounts, not verified remaining-due amounts or confirmed transfer orders. No current account balance is subtracted or treated as available, particularly unassigned main-savings money.

The read-only builder reuses anchored recurrence dates and monthly estimate rules to preview missing future monthly bills/active subscriptions, without materializing records. Stored occurrences take precedence by canonical schedule/month or schedule/date identity. Each schedule is previewed far enough beyond payday to include buffered deadlines; up to 2,000 eligible occurrences are supported, with explicit errors rather than truncated totals. Linked upcoming debt bills (including today's due date) use their regular planning baseline and show a differing confirmed charge separately. This is checklist planning arithmetic; existing Bills/forecast historical and today-boundary behavior is unchanged. Estimates and unsaved preview occurrences are labeled.

The form calculates one exact-cent subtotal per destination and a combined total with bill breakdowns. A fingerprint of the cutoff and bill evidence prevents submitting a changed checklist without renewed review. GET/POST perform reads and arithmetic only; no bills, balances, payments, transfers, reservations, income, assignments, or Sheets cells are written. No migration/new dependency is introduced. Available-money calculations, funded/paid status, commitments, persistent selections, transfer confirmation, and paycheck smoothing remain later slices. User visual acceptance remains pending.

### Unsaved Snowball / Avalanche Comparison

User approved `/debts/compare` as a hypothetical comparison with $0 additional monthly funding by default and an editable extra amount. This is not an affordability recommendation and does not implement available-money calculations or paycheck smoothing. All active debts are presented; marked-paid-off debts are visibly excluded. Linked regular payment baselines prefill monthly contributions. An unlinked debt uses its recorded minimum only as a temporary scenario input, without creating a baseline or modifying a bill. The user approved including the currently unlinked card on that basis while waiting for more statements; no personal values or card-specific rules are embedded in source code.

Inputs are editable unsaved scenarios. Missing balances, APRs, or payments block results instead of silently omitting debts or guessing values. Recorded balance dates are displayed for review, and changed/missing debts on submission require their inputs. Explicit acknowledgment covers simplified unchanged APR/12 monthly interest (half-up cents), fixed regular payments, no purchases/fees/promotions/pending payments, and unverified lender methods. This same hypothetical model is applied to all selected debt types; it is not contractual loan amortization, precomputed-interest modeling, or a lender payoff quote. Promotional/card-purchase metadata is flagged when present, never silently modeled.

Both strategies use exactly the sum of opening positive-balance debts' regular scenario contributions plus the hypothetical extra. Zero-balance debts add no phantom payment to that envelope. Each month first accrues interest, pays each debt up to its regular contribution, and directs the remaining envelope in strategy priority order. Capped final payments release unused money within the same month. Former regular contributions roll into remaining debts exactly once, without increasing the envelope or being treated as spendable money. Snowball order uses ascending opening balance, ties by higher APR; avalanche uses descending APR, ties by smaller opening balance; remaining ties use stable debt identity. Priority stays fixed until targets are eliminated, while other debts can finish through regular payments.

Results compare interest, total payments, relative months to payoff, per-debt priority/payoff month, monthly allocations, and eliminated/rolled regular contributions. No calendar payoff dates are invented without an approved payment-date model. An incomplete scenario (nonprogress, range limits, or the 1,200-month limit) shows remaining debt and window-only totals; lifetime interest-savings differences are suppressed unless both scenarios reach payoff. At most 50 debt scenarios are supported. No chosen strategy, inputs, allocations, balances, bill amounts, or payments are saved. No migration, new dependency, or Sheets change is introduced. Persistent strategy selection, verified lender models, income/commitment integration, and automatic available-money recommendations remain later slices.

### Explicit Debt / Bill Links And Regular Payment Baselines

#### Monthly setup selection

Monthly setup defaults to opening balances only. Selected accounts can replace numeric opening balances. Formula cells remain protected. Other selected sections fill gaps while preserving populated planned amounts. The preview fingerprint includes the workbook, month, section selection and opening balance evidence.

#### Statement coverage and cycle status

Use stored statement confirmations and existing balance effects to identify covered file-account rows. Recheck coverage on submission. Keep the counterpart, duplicate, protected outflow and stale balance checks independent. Current-cycle completion requires a valid pay period, at least one payment, all current obligations cleared with successful CSV or bill payment receipts, and no earlier open items in the cycle view. Future annual saving targets are excluded.

#### Account exceptions

An exact-amount withdrawal in the due month can be matched across accounts with explicit confirmation. Lab suggestions require a matching posted CSV receipt and category. Reuse the receipt and record the actual account without reapplying the bank movement. Future schedule changes are opt-in and preserve prior occurrences, sent payments and existing reservations.

#### CSV bill clearance before posting

Saved CSV Sheets review offers an optional collapsed bill selector for eligible reviewed external withdrawals. The current Lab provides same-account bills in the withdrawal month and outstanding Sent payments from the sent date forward. Revalidate the Lab version, available movement and bill at confirmation. A full settlement uses the actual withdrawal, releases eligible reservations and sets the suggested Budget Name without another account movement or a Sheets write. Category learning and inclusion in monthly estimates require separate selections. Annual and split payments keep dedicated Lab reviews. Fee-bearing and linked debt obligations require exact amounts.

#### Standalone one-time income

A reviewed positive external deposit may be assigned without a source when tagged one-time. Store a label on its income deposit record and list it on Income. Source-free deposits cannot be matched to a payday or used as scheduled income. No source, payday or new balance movement is created.

#### Adding debts

Creating a debt updates the existing saved hybrid order in the same transaction. Default to last priority and add the entered monthly minimum once to the saved base budget. The user may specify a position, keep the existing base and link or create a monthly schedule. New schedules use the regular minimum and the standard three-day buffer. Payment accounts are configured via Bills. Hybrid publication may extend consecutive links into intact, unused template slots after preview. Monthly tabs remain separately reviewed.

#### Saved hybrid projection

Monthly rollover shows how the remaining base budget and added cash reach each debt. It attributes base money first, counts only dollars used and shows unused money separately. Savings compare the hybrid schedule against scheduled regular payments alone with identical posted payment choices. Balance progress uses the first recorded balance, while payoff milestones are projections.

The Hybrid payoff plan stores one local scenario by stable debt ID with a starting month, a fixed base budget, a default monthly extra and dated overrides. Reloading uses the latest balance per debt and advances the first projection month if a newer snapshot requires it. It projects monthly APR/12 interest rounded to cents, reserves linked regular baselines or debt minimums and counts scheduled biweekly installments through their end date. It then distributes surplus in priority order, caps each payment at the amount owed and rolls the remainder forward immediately. A shortfall shows required payments above budget. No projection creates a payment or changes lender balances.

Hybrid minimums are stored by debt and projection month. A confirmed full minimum overrides the automatic estimate for that month only. Posted cash counts once toward both the budget and minimum. Only the unpaid portion reduces the recorded balance. Required payments consume base and then extra cash before priority rollover. Shortfalls are flagged. Linked confirmed bill amounts are references because fees may be included. Bill Pay Lab reads the confirmed minimum for each linked, unsent billing month, subtracts posted amounts for that month (floor zero), then adds the Lab optional extra and applicable fee before crediting existing set-asides. Hybrid rollover is a projection and does not commit extra funds. Clearing the confirmation restores the Lab calculation. Sent and cleared bills are unchanged. Unlinked debts have no Lab funding target. Reviewed worksheet publication uses the same minimums.

Refreshing Sheets reads first-month DEBT tracker entries with unique matching debt names. Posted amounts are always treated as included in recorded balances regardless of snapshot date. Their sum replaces the regular estimate for that month. Biweekly installments retain any scheduled remainder. Included payments use budget without reducing the snapshot again or adding a second month's interest. Next months retain regular terms.

The reviewed Debt Snowball update requires consecutive linked slots, checks the saved plan and sheet version, backs up the worksheet values/formulas and links privately and reorders linked inputs on the existing tab. It updates payment, interest, balance and summary formulas while preserving styles and charts. D22 holds the default extra and column E holds differences from that default. A confirmed publish replaces any direct worksheet adjustments. Google Sheets and SQLite cannot commit atomically. Check both before retrying a failed write.

User approved one explicit link between a debt and an existing recurring monthly Bill, with a regular monthly planning baseline. `/debts/<id>/bill` creates the link or confirms a baseline change with a source/reason, consumed form token, database-unique submission key, stale revision check after the local write lock, and before/after UTC decision history. Debt and bill identities are unique on both sides. Names never create links automatically. No duplicate bill or second outgoing debt obligation is generated. Relinking/unlinking and automated paid-off handling remain outside this slice.

The baseline is initially selected by the user from the regular lender payment, then changes only by explicit baseline confirmation. It is neither a preferred extra-payment target nor a remaining-due field. Lender minimum changes, extra payments, and reduced/zero confirmed charges never automatically reduce it. Extra contributions belong to the later payoff plan. Future linked estimates use the baseline instead of the three-month average. Linking/changing a baseline refreshes only unconfirmed charges due after today; earlier, today's, and confirmed charge records remain unchanged, as do original schedule metadata and debt facts.

Debt details shows the latest cleared payment near the recorded lender balance and the history of cleared payments from the linked bill below. The history is ordered by bank posted date and shows the amount toward the debt, separate fee, and total withdrawal. The latest lender balance still determines the outstanding amount.

For future linked occurrences, Bills/forecast funding amounts use the baseline even if the confirmed charge differs; forecast displays a differing confirmed charge separately for review. A higher confirmed charge also does not silently change the user-controlled baseline. This is a planned contribution, not a claim that the lender currently requires that amount. Past/today's funding figures retain their recorded charge behavior. Current remaining-due/payment tracking, actual principal/interest allocation, payment/fee splits, fee-method rules, reservations, payoff strategy calculations, and Sheets writes are deferred. A combined bank withdrawal must eventually reconcile into components totaling the withdrawal; a payment fee must not reduce debt principal. No fee is included automatically in this regular-payment baseline.

Migration `0015_debt_bill_links` adds two empty tables (`debt_bill_links`, `debt_bill_changes`) and infers no links or amounts. It changes no existing records; populated downgrade is refused. Initial user-approved links are applied separately to the private local data after verified backup, migration rehearsal, and pre-existing-record comparisons. Real names/values are not committed as seed data. Existing single-machine/concurrency limitations remain.

Cloud Transaction App is a personal financial workflow tool. It imports transaction exports, detects duplicates against a Google Sheets budget workbook, adds new transactions to the selected month sheet, and generates report/log files after each upload.

## Fixed-Payment Credit-Card Estimate

User approved a first single-card scenario with one unchanged APR, a fixed monthly payment, no new purchases/fees/extra payments, and pending payments excluded until posted. `/debts/projection` provides a standalone unsaved calculator; credit-card detail pages link to `/debts/<id>/projection`, prefilling the latest dated debt balance, recorded APR, and current minimum as editable scenario values. Unknown inputs remain blank and block calculation. The balance date is shown for review; stale facts are not silently updated. An explicit scenario acknowledgment is required, including when the saved card's new-purchase assumption is Yes or Unknown. No personal scenario values are embedded in code or documentation.

`debt_calculations.py` uses beginning-of-period balance times APR/12, rounds monthly interest half up to cents using integer arithmetic, and then applies the fixed payment. This is a planning approximation, not a reproduction of issuer daily accrual, billing dates, future minimums, or payment-posting rules. Results show relative month numbers, estimated interest/total payments/time to payoff, and a reconciled schedule with a capped final payment. No calendar payoff date is invented without an agreed start/payment-date model. Zero-interest and already-zero balances are supported; missing/negative/overflow inputs and payments that cannot reduce the balance are rejected. Calculations stop at 1,200 months; unfinished results show remaining balance and window-only totals, never a fabricated payoff or lifetime total.

Calculating neither saves scenario inputs nor changes debt metadata/history, asset balances, bills, allocations, pending payments, or Sheets. No migration or new dependency is required. Fixed monthly payment remains an estimate; issuer-specific minimum formulas, interest methods, promotions, multi-debt comparisons, and scenario persistence are later slices. User visual acceptance remains pending.

## Debt Inventory And Dated Balance History (2026-11-16)

User approved Development Slice 1 only: debt creation, viewing, and dated balance/correction history. `/debts` creates and lists credit cards, vehicle loans, personal loans, other installment debts, and other revolving debts; `/debts/<id>` shows facts and records absolute outstanding balances. Debt liabilities are stored separately from asset accounts/vaults and never participate in asset funding totals. No debts are inferred from existing bills, workbook cells, or account names.

Each debt records name, type, explicit Active/Paid-off status, optional APR, minimum monthly payment, next due date, original loan amount, remaining term in whole months, promotional APR/expiration, reported interest method, and prepayment restrictions/penalties. Financial blanks mean unknown, including opening balance; zero is explicit. APR is stored as integer units of 0.0001 percentage point, with no rounding of excessive input precision. Money uses nonnegative integer cents. Partial promotional information is retained without inventing its missing terms. An absent restriction does not mean unrestricted prepayment. Metadata is captured at creation; metadata/status editing and revision history are subsequent work.

Credit cards independently store whether new purchases are expected (No/Yes/Unknown). The user confirmed that no cards currently receive new purchases, so No is the creation-form default; other debt types store no card assumption. Later projections must be able to use a changed per-card assumption, but no assumption-editing or calculation workflow is introduced here. Interest methods are recorded as descriptive evidence, not validated calculation models.

`DebtBalance` entries contain an absolute outstanding amount, as-of date, source/correction reason, UTC entry timestamp, and database-unique submission key. The latest as-of date wins; later entry IDs correct the same date and explicitly link to the preceding entry for that date. Backdating does not replace a newer-date balance. Prior amounts/reasons are preserved, with no update/delete history UI. There is no inferred payment or inferred status change, including for zero balances. A source/reason is required for every known balance; future dates, negative/overflow amounts, fractional cents, missing confirmation, stale browser versions, and ordinary replay are rejected. Initial debt and opening balance commit or roll back together. Forms consume successful tokens; balance version checks occur after acquiring the local write lock.

On an active debt, check **Mark paid off** when recording a lender-confirmed zero balance. The balance must be dated on or after the latest recorded balance. Saving commits the balance and status together. Linked bills leave the Lab, funding checklist, paycheck preview, and outgoing forecast. The forecast stops generating recurring charges for the linked schedule. Bills and Monthly history retain saved occurrences, and the Lab retains payment history, pending clearance, and active set-asides. The regular baseline is preserved. The payoff action does not post to Sheets.

Migration `0014_debt_inventory` adds only `debt_accounts` and `debt_balances`, initially empty. Existing financial fields and records are preserved; populated downgrade is refused. No payoff projections, snowball/avalanche, debt-payment allocation, bill linkage, spending recommendations, bank action, or Sheets modification is included. SQLite remains the local prototype; PostgreSQL/shared concurrency is unverified. Financial data/backups remain ignored and local. User visual acceptance of the debt interface remains pending.

The approved product direction expands this importer into a financial planning system, beginning with Pay Calendar and Bill Funding. Expected income, actual bank movement, budget allocations, recommendations, confirmed reservations, and payment/transfer states must remain distinct. The existing importer is preserved during this expansion.

The user clarified the purpose on 2026-10-29: understand how much money is expected to come in and when, and how much is expected to go out and when. The broader direction includes tracking APRs and APYs to help decide where money is best placed. Rate inputs, calculations, comparisons, and recommendation behavior are not yet defined or approved for implementation. Separate user logins are outside the product scope; shared hosting access protection remains a separate deployment decision.

## Approved Next Slice - Manual Balances, Vaults, And Confirmed Set-Asides

Product baseline and implementation approach approved on 2026-10-29. The user narrowed today's implementation to account/vault names, types, purposes, and manual dated balances, then requested a commit/push and continuation next session. Transfers, set-asides, releases, overrides, and availability calculations remain approved unfinished foundation work. The user explicitly approved entering real local balances/vault planning records within the existing single-machine prototype. This does not approve bank connectivity, shared deployment, or production readiness.

- Enter dated balances for named accounts and vaults. Vault balances are separate from the other account balances: moving money into a vault removes it from the other balance. Do not assume the bank's main account balance includes vault funds. Account renaming must retain financial links and history. The user mentioned a possible bank limit of ten vaults but did not establish that as an app requirement.
- Record each vault's intended purpose (for example savings or a specific bill) and protect its money from unrelated funding recommendations. Money dedicated to a bill can cover that bill without being treated as generally available. The user can explicitly override protection and move money elsewhere.
- Record confirmed transfers with From, To, Amount, and Date. These record user actions; the app never initiates bank transfers. Preserve action history and prevent replay/double counting.
- Allow setting aside part of an account balance for a specific bill without transferring funds. This reduces generally available money, not the account's recorded balance. Explicit releases or overrides are supported; do not count the same money as both available and protected.
- Recommendations alone never reserve funds or make money unavailable. Only user-confirmed transfers/set-asides change recorded balances or commitments. Actual account movement and an in-account commitment remain distinct. Preserve the ability to use already-on-hand money before the next expected income date.
- Display recorded balance, protected/set-aside money, and generally available money distinctly; expected income and funding recommendations are not actual balances. No importer/bank reconciliation, payment clearance, automatic allocation, login, or APR/APY implementation is included in this foundation.

Approved implementation direction: retain account IDs and renaming; add account/vault type and purpose; preserve dated balance/correction history; record transfers atomically across both accounts; store commitments separately from balances; distinguish recorded/protected/available money without double subtraction; require confirmed protected-fund overrides; reject actions exceeding recorded funds. Use integer cents, consumed form tokens, transaction rollback, and verified backup/migration preservation. No new dependencies. Confirmed transfer storage and UI are implemented below; the detailed bill-commitment storage and UI remain to be designed within that approved direction.

### Implemented Account/Vault Setup Slice

`PaymentAccount` adds `kind` (account/vault) and optional purpose, required for a vault. Existing accounts retain identity/name/creation time and remain ordinary accounts with unknown balances until explicitly configured. `AccountBalance` records absolute nonnegative integer-cent amounts with as-of date, optional note, stable per-entry integer ID, and UTC creation time. No balance entry means unknown, not zero. Each vault's balance is separate; the app never adds it to a parent account's balance. Balance records are manual snapshots, not transfers, income, debits, or available-to-spend figures.

`/accounts` lists names, type, purpose, newest recorded balance/date, and detail links; creation can include an optional confirmed balance. `/accounts/<id>` edits details and records confirmed balances/corrections with visible history. The newest as-of date determines the displayed balance; the latest saved entry on that date wins. Backdating preserves later-date balances. Future-dated balances and invalid/negative amounts are rejected. Corrections append entries; no edit/delete history UI. Successful account forms consume their token and redirect, preventing ordinary replay. Existing bill/schedule links remain by ID when renamed or labeled as a vault.

Migration `0009_account_balances` preserves every prior field and relationship, adds no real balances, and infers no vaults or purposes. A populated downgrade with vault/purpose/balance data is refused; restore a verified backup. Account-wide protection is implemented below; commitments, transfer recording, available-to-spend calculations, and import reconciliation remain unimplemented. Local records and backups remain ignored and do not synchronize through Git. A Certificate of Deposit is entered as an Account with a descriptive purpose. Periodic contributions saved toward annual dues are transfers/set-asides for later implementation, not additional subscription charges; the subscription represents the actual annual payment. CD maturity, APY, and withdrawal restrictions are not modeled, and no current balance is claimed as available for bills.

### Account-Wide Funding Protection (2026-11-05)

Implemented as a focused step within the approved protection foundation; the user visually accepted ordinary-account eligibility, CD protection, and vault protection on 2026-11-05. `PaymentAccount.funding_policy` is Unreviewed, Available, or Protected. Vaults are always Protected for their purpose; ordinary accounts start Unreviewed, regardless of their names or purpose text. Users explicitly confirm changes through account Details, including release of account-wide protection by selecting Available. Protected ordinary accounts require a purpose (including savings/CD accounts). Reclassifying an account as a vault protects it; reclassifying a vault as an ordinary account retains protection. Generic metadata edits cannot clear a protected purpose. Per-transfer overrides are implemented in the confirmed-manual-transfer subsection below.

`/accounts` partitions each latest known recorded balance once into Available for general bill funding, Protected for intended purposes, or Not reviewed; it also shows the known recorded total, contributing balance date range, and count of missing balances. Unknown balances are excluded from every total, never treated as zero. Available here is only an explicitly reviewed classification of manual snapshots, before bill commitments or pending/actual transaction accounting; it is not spendable money and is not yet used for allocation recommendations. Purpose labels do not automatically link money to specific bill occurrences.

`AccountFundingChange` records before/after policy, purpose at change, and UTC timestamp in the same transaction as the policy update; balance history remains unchanged. Session-token consumption and redirect prevent ordinary form replay. Migration `0010_account_protection` preserves all prior columns and balances, labels existing vaults Protected, leaves ordinary accounts Unreviewed, and guesses no CD eligibility. Downgrades that discard policy history or explicit ordinary-account classification are refused; recover from a verified backup. No transfers, commitments, releases of partial amounts, bank writes, or new dependencies are introduced.

### Confirmed Manual Transfers (2026-11-06)

The user reaffirmed that manual transfer entry is a companion to CSV importing, not a replacement. CSV movement recognition, review, matching to already-recorded moves, and confirmed balance updates remain the intended direction. The current CSV importer still does not update local account balances. The next suggested slice is movement recognition/review toward that integration, with source/destination mappings and matching rules still to be settled before implementation.

Implemented within the approved transfer foundation. `/accounts/transfers` records a completed move with From, To, positive integer-cent amount, completion date, optional note, and explicit confirmation that the move is not already included in displayed starting balances. Both accounts must have known balances (zero is allowed); the source must be reviewed for funding. A protected source requires an additional per-transfer override, captured with its purpose; the account's protection policy remains unchanged. No transfer is initiated at the bank and no bill is marked paid or funded.

`AccountTransfer` stores stable account IDs, the amount/date, request key, before/after balance references for both sides, protection override/purpose, note, and UTC creation time. One transaction appends both resulting absolute `AccountBalance` snapshots and transfer history. Transfer history is never separately summed into balances; later manual corrections/snapshots remain authoritative and do not reapply past moves. Starting balance IDs are checked for stale forms, SQLite writers are serialized before balance validation, and each form request has a database-unique hashed key in addition to consumed session tokens. Ordinary replay and changed-balance submissions cannot silently duplicate the move. Shared PostgreSQL/concurrency readiness remains unverified.

The date cannot be future or precede either latest starting balance date. Users must review balances before confirmation, including moves on the same date; dates alone do not prove whether a bank move is already reflected. Historical transfers already included in recorded balances require the later import/reconciliation workflow rather than this balance-updating form. Insufficient source funds, unknown balances, same-account moves, destination overflow, and unreviewed sources are rejected. A failed form clears confirmation/override checkboxes for renewed review.

The page displays starting balances and latest 100 transfers ordered by completion date, with live renamed account labels. It has no edit/delete/reversal UI. A balance correction preserves transfer history; it does not undo a move. Migration `0011_account_transfers` only adds the transfer table and leaves all existing data unchanged; populated downgrade is refused in favor of verified backup recovery. Bill set-asides, transfer matching, automatic allocations, and bank connectivity remain subsequent work. No new dependency is introduced.

### CSV Movement Preview Slice (2026-11-08)

User approved and the agent implemented a preview-first slice after reaffirming that CSV importing remains the intended path to local balance updates. Identify the two usual checking/savings exports from filename and saved account names; ask for the saved file account only when identification is missing or ambiguous. Preserve original signed amounts and display reported balance, transaction type, and status. Recognize likely To/From account/vault transfers and roundups, suggest matches to manual transfers, and visibly flag uncertain accounts and possible duplicates. Only explicitly Posted rows are candidates for eventual application; Pending, missing, and unrecognized statuses are excluded and shown for review. The export headers verified locally are Date, Description, Type, Amount, Current balance, and Status; no private row values are stored in documentation.

This slice previews evidence only: no local balance changes, saved import/match records, Google Sheets writes, or automatic transfer application. Applying confirmed movements is a subsequent slice. Existing Sheets magnitude/category behavior is preserved. Source/destination resolution must expose ambiguity, and identical-looking rows must not be silently deleted. Roundup destination routing remains the separately scoped effective-dated configuration requirement; recognize roundups here without guessing a destination.

Implementation: `/imports/review` is a separate GET/POST route on the existing accounts blueprint, linked from Accounts and the Sheets upload home. `movement_review.py` reads UTF-8/BOM CSV bytes independently of the legacy Sheets parser, with exact signed integer cents, one file per preview, an 8 MiB/10,000-row limit, normalized headers, and visible row errors. Date/Description/Amount headers are required; missing status/type/reported balance is explicitly flagged instead of inferred. No upload is saved to the project or placed in session data. The session holds only its form token; the preview is not persisted and a new file selection is needed to retry.

Filename detection uses the existing two known account identities and conservative saved-name/number aliases. Exact names take precedence; vault names may omit the terminal Vault label. Unknown account numbers and ambiguous identities require review. An explicit source selection is valid for that preview only; persistent import-account aliases are not implemented. Counterparty uncertainty, sign/type/description conflicts, and identical-looking rows remain visible. Manual match suggestions require Posted status, a valid date/amount, compatible direction/type, and both known account IDs with an exact date/amount/direction match. Multiple matching manual records remain ambiguous suggestions; nothing is automatically linked. Posted rows with validation notes still require review and are not an apply-ready set.

No schema migration, dependency, balance update, or bank/Sheets call is introduced. The new page reads saved accounts/manual transfers only, while the existing upload/reset/report behavior is preserved. Confirmed application, persistent import identity/deduplication, pairing both bank sides, effective-dated roundup settings, and reconciliation against snapshots remain subsequent scoped work. The user verified the preview with their export and approved the commit on 2026-11-08.

### Approved Saved Import And Balance-Update Baseline (2026-11-08)

An applied standalone CSV transaction can be corrected to an internal transfer before Sheets posting, income assignment or other links. Select the other account and preview the correction. Confirmation preserves the original movement ID, prior decision and file-account balance history. Only the other account goes through balance coverage, same-day, protection and stale-balance checks. Potential matches require review before correction.

Saving or resubmitting a CSV, confirming its closing balance or choosing **Recheck duplicates** checks pending posted rows across the entire batch against reviewed rows from other exports of the same account. A unique one-to-one match including date, description, signed cents and running balance links to the original movement. CSV row number, bank type label and equivalent amount formatting may differ. A different description requires an explicitly remembered pair of descriptions and types. Conflicting, reopened, incomplete or ambiguous evidence stays in review. The batch lists potential duplicates for individual comparison and links automatically skipped rows to their originals. Skipping creates no extra balance effect or Sheets entry. Exclusion from closing balance arithmetic alone never establishes a duplicate.

Remember is unchecked by default during duplicate confirmation. Learned pairs are exact, bidirectional and scoped to one account. No transitive matches are inferred. Manage Learned Patterns edits and removes pairs for future checks while prior decisions retain their original evidence.

Six-month subscriptions repeat from the original date, clamping to the last day of shorter months. Setting a schedule inactive stops future funding. Six-month and yearly renewals divide the unfunded balance over at most six or twelve months through the funding deadline month, rounding up to cents and adjusting for earlier savings. The optional first out-of-pocket charge stays in its normal payment cycle. Six-month subscriptions and schedules with this option use main savings for gradual funding and the configured payment account when due. Move funds and reassign any savings set-asides before payment. No bank transfer or payment happens automatically.

User approved: retain imported rows and review decisions so unfinished reviews resume; apply only confirmed Posted purchases, deposits, fees, and transfers; retain movements before each account's recorded balance date as history without applying them again; explicitly ask whether same-date movements are already included. Identified transfers update both saved accounts/vaults, respecting each side's snapshot boundary. Confirm matches to existing manual transfers or already-imported opposite sides without changing balances twice. Clear rows may be confirmed while uncertain identities, possible duplicates, and other conflicts remain pending. Protected outflows require explicit acknowledgment without changing protection policy. Use effective-dated roundup destinations when configured; unresolved destinations remain pending. Balance conflicts stop the affected update for review. Sheets importing and expected-income estimates remain unchanged.

### Implemented Saved Reviews And Balance Effects

Monthly setup and cleared payment review check the latest eligible receipt for each relevant recurring schedule against its recorded worksheet. Only a unique tracker match on date, amount, account and description can suggest a changed category. A summary-only edit cannot identify a transaction reliably. Remember rechecks the match and changes only the schedule default. Keep for now dismisses that suggestion for the browser session. Prior receipts, existing Sheets rows and general description rules remain unchanged. Future payment reviews, monthly planning and unposted saved CSV withdrawals linked to the schedule use the approved default.

Saved CSV Imports recommends exporting through today with a three-calendar-day overlap for each account. Start two days before the latest confirmed CSV posted date, counting that date as the third day. A midday balance covers posted activity in that file only. Later posted rows can arrive in another export on the same date. The review counts previously reviewed duplicates, outstanding posted rows and excluded pending bank rows separately. Running-balance overlap affects reconciliation arithmetic only. A late posting with an older date may still require review.

Confirm the closing posted balance before reviewing pending posted rows. Resume links, individual and bulk reviews, and Sheets review for unfinished exports enforce this step. Previously reviewed records remain accessible. Confirmation covers the file account in any review order. Transfers still check the other account independently. For a partially reviewed export, reconcile from the last manual or confirmed baseline and replace the partial total once. Older exports require a history-only confirmation that preserves the newer current balance.

`/imports/saved` saves parsed private CSV evidence in the local database and resumes identical file/account uploads without creating another batch. Saving alone has no balance effect. Reviews save applied, already-included, matched, or duplicate outcomes. An unlinked transaction already included in a balance can be reopened from its movement review before any Sheets attempt. Reopening keeps the previous decision in the audit log, retains the CSV evidence, and changes no balance. The Sheets review links to the movement review. A posted external debit can prefill a new bill with the description, amount, and payment account. The user supplies the due date and recurrence. Non-Posted evidence stays excluded; a later Posted export can be reviewed separately. Up to 50 selected rows can be confirmed together; validation conflicts leave individual rows pending, while system/database failures roll back the operation. Individual review resolves account identity, explicit external-versus-internal classification, matches, duplicate decisions, and same-date choices. Unknown balances remain blocked, never inferred from the CSV's reported balance.

Confirmed new movements append absolute balance snapshots and per-account effects atomically. Each account's newest user-entered snapshot defines historical coverage; calculated transfer/import snapshots do not advance that boundary and hide unseen older movements. Older rows retain history without another balance effect; same-date rows require an explicit included/apply choice per affected account. Newer user-entered corrections remain authoritative. Browser snapshot IDs are checked after acquiring the local write lock. Negative/overflow conflicts and unacknowledged protected outflows are rejected; recording actual activity does not change funding eligibility.

Identified transfers record both legs once. Exact date, amount, and account matches to manual transfers or confirmed imported transfers require user confirmation and create no additional balance effects. Overlapping same-account/date/amount evidence is flagged even if descriptions changed; identical real movements require explicit distinct confirmation. The seven-day transfer check treats posted rows on the same bank account with the same signed amount, different dates and different known running balances as separate. Opposite-side evidence alone, unresolved manual transfers, missing balances and equal balances still prompt review. Cross-date matches require a fresh selection. The individual review compares nearby records and allows a cross-date match when the amount and both directed accounts agree. Matching keeps the existing movement and its balance effects. Repeated evidence from the same bank side is marked as a duplicate. Separate transfers require explicit confirmation. Bank identifiers are unavailable; recognition is conservative review assistance rather than a universal duplicate guarantee.

`/imports/roundups` saves confirmed effective-dated vault destinations. Transaction dates select the applicable rule, including late-imported old files. Rules and finalized routing decisions are retained; no destination is guessed or preconfigured from personal examples. Unresolved routes remain pending. Migration `0012_saved_imports` adds five empty tables without changing existing records; populated downgrade is refused. Accounts shows pending Posted reviews so partial imports are visible. No edit/delete/undo UI, automatic statement-balance replacement, Sheets write, bill payment status, income-estimate reconciliation, or bank action is introduced. The original `/imports/review` remains an unsaved preview; the legacy Sheets upload remains separate and preserves magnitude/category behavior. Local financial evidence and backups remain ignored and do not synchronize through Git.

### Confirmed Export Balances (2026-11-08)

CSV recognition accepts explicit `ROUNDUP` bank Type as well as a Roundup description prefix, including exports that label those rows generically as Miscellaneous Debit. An ordinary generic debit is not inferred as a roundup without that evidence. Positive roundup signs remain flagged, and destination routing still uses effective-dated vault configuration. Balance confirmation shows bank Type alongside raw descriptions.

User approved this revised first-use workflow: only checking/savings supply exports; use their latest Posted balance after showing the existing balance and difference for confirmation. Vaults/CDs have separately entered initial balances and as-of dates, then identified movements from checking/savings exports track them. Preserve history, prevent replay, and leave unclear balances/destinations for review. No data reset is authorized. This supersedes the saved-review slice's restriction against using reported balances as absolute snapshots.

Saving now leads to `/imports/saved/<batch_id>/balance`. Only the latest dated Posted rows can supply candidates; missing Posted dates or invalid latest balances block selection instead of silently falling back. Same-day running-balance arithmetic proposes an order when unambiguous; otherwise the user chooses the closing balance. Confirmation explicitly affirms that all Posted rows in that export are included, excluding pending transactions. The page shows each candidate's difference from the current balance. A stale browser snapshot, older date than the latest recorded balance, or unacknowledged protected decrease blocks confirmation. Unknown exported-account balances may be initialized from the export; vault balances cannot. Each batch can establish one immutable baseline, recorded atomically with its absolute snapshot and before/after references in `StatementBalance`. Ordinary replay cannot replace the balance again. Later corrections remain authoritative.

Each account retains its own coverage baseline. Confirmed export snapshots are baselines, while calculated transfer/import effects are not. Same-day rows in that export are already covered for its file account; the other transfer leg still observes its own starting balance/date. Exact same-day counterpart evidence in another confirmed export can establish coverage only when unambiguous on both sides; otherwise the existing same-day choice remains required. Distinct-movement acknowledgments prevent assuming cross-export coverage of another identical real movement. Previously confirmed imported/manual transfers still match without another effect. Balances/date boundaries do not finalize pending rows or infer vault/CD opening amounts, and unknown destinations still require resolution. Reconciliation can change the exported account balance independently of reviewing movements; it never silently updates vault balances. Later account exports supersede earlier recorded balances rather than adding their totals. CD interest, fees, or other activity absent from these two exports is not inferable and requires a correction; rate accrual remains out of scope.

Migration `0013_statement_balances` adds one empty history table and changes no existing records. A populated downgrade is refused. No Sheets behavior, expected income, bill status, account protection policy, financial data reset, or new dependency is introduced. This remains the local single-machine prototype; shared-deployment/concurrency readiness is unverified.

### Agreed Direction For Subsequent Slices

#### Approved first paycheck smoothing preview

- Show a read-only preview for all saved expected income sources and tracked bills and subscriptions, using a 90-day forecast by default. Dollars left per paycheck means expected take-home pay less the recommended bill and subscription set-asides.
- Use paychecks first and respect each bill's funding deadline. For bills that need funding before the next paycheck, show eligible cash already on hand as an option for review.
- Aim for roughly equal dollars left per paycheck. When one paycheck can cover a bill, split across two only if the gap after paying from one would be at least $100 and the split reduces it. Allow a third only if two lack enough capacity and the third closes the gap by the funding deadline. These are funding contributions toward a single bill payment.
- Show any remaining funding gap for the user to review. The preview records no transfers or set-asides.
- Bill Pay Lab links to the preview at `/bills/lab/paycheck-preview`. It considers bills in funding deadline order, with larger amounts first when deadlines tie. For each bill it considers the paychecks with the most dollars still unallocated by that deadline. A gap describes this recommendation and can be reviewed for alternative funding. Active set-asides reduce the outstanding bill amount, and bills already sent or cleared are excluded. Unknown expected pay is shown without assigning contributions against it.

Additional direction from the funding-preview discussion:

- Current expected pay is the user's reliable base-pay estimate. Do not infer overtime or per diem in projections. The user expects actual imported deposits eventually to supply the full received amount, including overtime; linking actual deposits to projected paydays is not implemented. Per diem will be added when its schedule becomes reliable and the user chooses how to enter it. Expected and received income must remain distinct.
- Obligations needing funding before the next expected payday must use eligible money already on hand, rather than be assigned to income that arrives too late. Protected-purpose funds require the appropriate purpose or an explicit override; insufficient money must not be hidden by assumed balances or future income.
- Recognize transfers from bank CSV evidence and suggest matches to manually recorded moves for user confirmation. An accepted match represents the same move and must not update balances twice. Examples supplied in screenshots include To Savings with an account suffix and To/From a named Vault, together with transaction date, signed amount, and Posted status. These are observed examples, not a complete approved parsing/matching contract. Do not commit screenshots or real transaction data.
- Roundups use a saved default destination vault, currently the user's 52-week plan vault. Reassigning the default requires an effective date, preserves recorded history, and routes older files imported later according to transaction date. No per-import destination confirmation is required by default. Destination identity must survive renaming. Imported roundup handling must preserve the existing Sheets category behavior unless separately changed.

## Debt Snowball Worksheet Preview

The monthly Debt Summary includes every active debt. New rows leave Planned blank when there is no recorded required payment in the selected period. Actual continues to use the Transactions tracker, so an early payment can appear in the month it posted. Filling the summary preserves existing worksheet rows and formulas.

Use the existing `DEBT SNOWBALL` worksheet as the payoff projection. From the debt inventory, explicitly link an app debt to one of its 20 worksheet slots. A link belongs to the exact Google workbook and worksheet, and saving or removing it only updates the app. Existing worksheet slots can be linked even when their names differ.

The preview shows each linked slot's existing values alongside the debt name, latest recorded balance and date, saved minimum payment, and APR. Unknown app values leave the worksheet inputs in place. Each update requires a review checkbox and checks both the app facts and worksheet cells again before writing. A formula in a linked input blocks that slot. Unlinked slots, formulas, charts, starting month, and extra monthly payment are preserved. The worksheet calculates estimates. Its outputs do not mark a debt paid off or change Bill Pay Lab.

## Monthly Bills With Historical Estimates

**Confirm bill amounts** in Bill Pay Lab opens a batch review for the selected pay cycle. It includes unconfirmed monthly and yearly regular bill occurrences with funding deadlines in the displayed window, including projected occurrences. Blank inputs are skipped and zero can be confirmed. After review, the entered amounts save together using the individual bill confirmation rules, and funding totals refresh. Early confirmations and corrections to confirmed amounts remain available in the individual bill history.

In Monthly or Annual history, **Stop future funding** saves the last billing month still owed, inclusive. For an annual bill, select its renewal month. Later occurrences are excluded from the Lab, funding checklist, paycheck preview, and outgoing forecast. Saved charges retain their original amounts and appear in history with their funding status. Payment history remains visible there, including Sent payments. Existing set-asides stay reserved and can be released from the Lab under its normal release rules.

Product baseline, implementation approach, and implementation commit approved on 2026-10-29. Automated tests and live-response checks passed; explicit user visual acceptance is not yet recorded. This supersedes the earlier deferral of recurring regular Bills.

- Enter a Bill once with a starting estimate and monthly due date; one-time Bills remain supported. Existing entries stay one-time until explicitly enrolled.
- Generate separate monthly charge occurrences within the selected 1–365 day forecast window without duplicate generation. Preserve earlier charges, including unpaid obligations. Use the original day-of-month anchor, clipping to month end only when necessary and returning to the original day in later months.
- Estimate each target month's amount from explicitly confirmed amounts for that same bill in its previous three calendar months. Use only available confirmed months in that window; if none exist, use the manually entered starting estimate. Do not use estimates as history and do not distinguish fixed versus variable bills.
- Allow the user to enter and confirm the accurate amount for an individual month. Existing amounts remain unconfirmed until explicitly reviewed; do not infer confirmation from prior entry, dates, imports, or payment-account assignment.
- When confirmed history changes, recalculate future unconfirmed estimates, including already-generated future charges. Preserve other confirmed amounts; do not automatically rewrite unconfirmed charges due today or earlier.
- Confirmation means the monthly amount is accurate, not that the charge is paid. No payment reconciliation, bank movement, recurring subscription repricing, APR/APY logic, deletion, or separate-user login is introduced by this slice.

`BillSchedule` stores a stable identity, name, original date anchor, manual starting estimate in integer cents, buffer, optional account, and UTC creation time. `BillOccurrence` links to the schedule and a canonical billing month; a database uniqueness constraint permits only one charge per schedule/month. Confirmation uses a nullable UTC timestamp and amount-basis metadata; migration `0008_monthly_bills` leaves all old fields unchanged, new metadata null, and existing bills unenrolled/unconfirmed. Schedule/date rules are shared with subscriptions through `recurring_dates.py`; `monthly_bill_repository.py` handles enrollment, exact-cent estimates, generation, confirmation, and recalculation.

The average uses only confirmed months in the preceding three calendar months for that same schedule, excluding estimates, other bills, and older confirmed amounts. Missing months do not count as zero; explicitly confirmed zero does count. Integer arithmetic rounds the average to the nearest cent, half up. Basis labels distinguish starting estimate, available history (one/two months), three-month average, and confirmed amount. No separate fixed/variable flag is used.

`/bills/<id>/monthly` enables recurrence or displays monthly history and accepts explicit confirmations/corrections, protected by a consumed session token and redirect after save. Users can add a past month's amount or explicitly link an unassigned existing regular Bill from that month; names are never automatically matched. Linking preserves the existing ID, creation time, and due date. If the month already has another charge, linking is rejected instead of merging/deleting records. Confirming an existing scheduled month updates that record. Confirmed-history writes and all future unconfirmed estimate updates commit/roll back together; estimates due today or earlier stay unchanged. A future explicitly confirmed amount can contribute to later months, but never its own month. Confirmation can be corrected explicitly; no revision-history or undo UI is introduced.

New Bill entry accepts One-time or Monthly; Subscriptions retain Monthly/Yearly behavior. The outgoing forecast generates missing monthly bill charges inside the existing selected horizon; shrinking/reopening it does not delete or duplicate records. `/bills` and the forecast display amount basis, and linked charges direct users to Monthly history rather than generic editing. Monthly schedule anchor/name/account/buffer editing, stopping schedules, deletion, payment status, and merging duplicate records remain outside this slice. A populated downgrade with bill schedules or confirmations is refused; recovery is from a verified backup. No new dependency or importer change is introduced.

## Recurring Subscriptions And External Coverage

Approved, implemented, and visually accepted by the user on 2026-10-29. These requirements supersede earlier subscription-recurrence deferrals and the requirement that every covered subscription link to a saved Bill.

- Enter a subscription once with its amount, next due date, and Monthly or Yearly recurrence. Existing subscriptions remain one-time until the user explicitly enables recurrence; do not infer schedules.
- Show future charges within the selected forecast horizon, up to the existing 365-day limit. Reopening or expanding the forecast must not duplicate charges. Keep individual charge occurrences separate and preserve older unpaid charges.
- For missing calendar days, use the month's last valid day while retaining the original schedule anchor: January 31, February 28, March 31. A yearly February 29 charge uses February 28 in non-leap years and returns to February 29 in leap years.
- Amount changes apply to all charges after today, including upcoming charges already shown. Charges due today or earlier remain unchanged.
- Inactive or Covered stops future separate charges and excludes already-shown charges after today from funding needs. Charges due today or earlier remain unchanged. Covered subscriptions remain visible even when no separate funding is needed.
- Present separate subscription sections for subscriptions paid by the user and subscriptions covered by someone or something else. External coverage accepts a descriptive label such as Girlfriend or T-Mobile without requiring a saved Bill link; existing saved-Bill coverage remains supported. This is coverage attribution, not a separate-user/login feature.
- Recurring regular Bills, payment tracking/reconciliation, and separate user logins are outside this slice. APR/APY functionality requires later requirements discovery. Subscription changes do not cancel provider services or initiate payments.

The user approved separate schedules and charges, idempotent generation within the selected horizon, and extending the forecast to outgoing planning. `SubscriptionSchedule` stores the original anchor date, monthly/yearly frequency, amount in cents, status, buffer, optional account, and optional covering Bill/external label. `BillOccurrence.subscription_schedule_id` links distinct saved charges; a database uniqueness constraint on schedule/date prevents duplicate generation. Existing rows remain unlinked until explicitly opted in. `subscription_repository.py` owns anchored calendar calculations, schedule changes, charge generation, and outgoing totals. Recurrence settings at `/bills/<id>/recurrence` require confirmation and session-token validation; successful submissions consume the token and redirect. General editing/status operations reject linked charges, directing users to future-only schedule settings. Schedule before/after snapshots are stored transactionally in `SubscriptionChange`.

`/income/forecast` retains the existing income calculations and 1–365 inclusive-day horizon, and now shows outgoing obligations in a separate table/total. Loading it materializes missing Active subscription charges within that window; it is no longer a wholly read-only endpoint. Shortening the horizon does not delete saved charges. Charges outside the window are excluded from its total; past unpaid charges remain visible on `/bills`. Non-active schedules do not generate new charges, but remain visible in subscription summary sections, including external coverage without a Bill link. Future previously generated rows remain as reference with zero funding need; changing the schedule anchor also retires future dates no longer on that schedule. Schedule changes preserve all charges due today or earlier. These amounts are projections, not balances, received funds, completed payments, or spendable money.

Migration `0007_subscription_schedules` preserves all prior obligation/history fields and starts with no schedules. Populated downgrade with schedules/external labels is refused rather than discarding their meaning; restore a verified backup instead. SQLite migration table rebuilds run in an explicit transaction with foreign-key enforcement temporarily disabled only on that migration connection and all references checked before commit; application connections retain enforcement. PostgreSQL integration/concurrency and shared deployment remain unverified. No new dependencies are introduced.

## Approved Architecture And First Persistence Slice

- One centrally hosted Flask application backed by PostgreSQL is the approved target for a shared desktop/Surface financial dataset. Neither computer should maintain an independently writable authoritative financial copy. SQLAlchemy and Alembic are approved for persistence and schema migrations.
- The user explicitly approved real pay dates, expected take-home amounts, and individual bill-planning records in the local SQLite planning prototype on 2026-10-27, overriding the original synthetic-only boundary for these records. This is a temporary single-machine prototype, not independently writable shared financial copies. `DATABASE_URL` selects storage; the default is ignored `instance/development.sqlite3`. No hosting, service purchase, PostgreSQL deployment, or migration of existing bank transactions is approved.
- The first implemented foundation is separate from Flask routes and importing: `database.py` manages explicit connections, transactions, and SQLite development backups; `income_models.py` defines records; `income_repository.py` supplies create/read operations; `migrations/` owns schema changes. Module imports never initialize tables.
- `IncomeSource` stores a stable ID, name, creation timestamp, and nullable default expected net pay in integer cents. `OfficialPayDate` stores a stable ID, source foreign key, official payday, optional pay-period boundaries/source reference, creation timestamp, draft status, and nullable expected-net override in cents. Nonnegative amounts are database-constrained. An override takes precedence, including zero; null inherits the default. A missing default is unknown. Changing the default changes all unoverridden Draft projections, including past dates; immutable forecast snapshots and effective-dated changes remain deferred. UTC creation timestamps are stored without an offset. These records are projections, never actual receipts, balances, or reservations.
- Names and calendar values are validated. Foreign keys and draft/period-order constraints are enforced by the database. Operations commit or roll back as a unit. Source names and source/date pairs are not automatically merged or assumed unique; input idempotency and duplicate review remain for the interface design. Expected amounts can now be edited; other record editing, deletion, historical revision tracking, recurring generation, and calendar-file extraction remain deferred.
- Migrations and backup/restore are exercised against temporary synthetic SQLite databases. PostgreSQL integration, concurrency behavior, authentication, production recovery, and shared deployment still require their own implementation/verification before real financial use.
- The approved draft interface lives in `income_routes.py` and `templates/income_calendar.html`, registered with the existing Flask application. Users create/list sources and add/view official pay dates, optional pay-period boundaries, and references. Successful submissions redirect before displaying records, avoiding refresh resubmission. Session tokens protect forms, and validation failures retain entries. The individual-date form does not deduplicate explicit repeat submissions; yearly selection skips saved dates. Expected amounts can be edited; other editing, deletion, recurring generation, and forecast calculations remain deferred. Database access is lazy and limited to calendar requests; no schema is automatically created.

## Current Workflow

### Approved manual bill-planning slice

The approved subscription-control slice adds `subscription_state` (active/inactive/covered), explicit `charge_is_owed`, and nullable `covered_by_bill_id` to individual obligation occurrences. Existing rows remain Active/owed without altering prior fields. When a covering Bill link is supplied, its target must be an existing regular Bill; a descriptive external label can be used without a Bill link. Self-coverage and subscription targets are rejected, and a covering Bill cannot be reclassified until its links are removed. Database constraints and foreign keys enforce valid state/link combinations. Both inactive and covered entries remain visible. Non-owed entries show their amount/date as reference with zero funding need and no required deadline. A genuine unpaid charge remains owed regardless of service state. No statuses initiate/cancel payments or provider services.

`set_subscription_state` validates explicit responsibility and requires confirmation before excluding a reference-only charge. Activation requires confirmed amount/date. An inactive/covered entry with an unpaid occurrence retains it unchanged and creates a new Active occurrence for a later date; duplicate reactivation of that same date is rejected. Otherwise it activates in place. `SubscriptionChange` stores before/after JSON snapshots and UTC timestamps in the same transaction; history has no edit/delete UI. These are local confirmations, not authenticated multi-user audit claims. The UI is `/bills/<id>/subscription`, with a consumed session token and redirect after saving. Funding calculations must use `funding_needed_cents`, not blindly total recorded reference amounts. No recurring templates or payment reconciliation are introduced.

The approved editing/account slice adds named `PaymentAccount` records with stable ID and UTC creation timestamp, create/rename operations at `/accounts`, and an optional account foreign key on each obligation. Deletion is restricted by the database. Renaming updates linked labels without changing bill references. Account names are user-defined; no bank numbers, balances, connection, or automatic importer-account matching is introduced. `bill_models.py` and `account_models.py` share the existing SQLAlchemy metadata. Migration `0005_payment_accounts` preserves all existing obligation fields and starts them unassigned. Existing bills/subscriptions can now be edited (name, type, amount, date, buffer, and account) through `/bills/<id>/edit`, retaining identity and creation time. Invalid changes roll back; successful edits redirect to the list. Edit history, deletion, concurrency conflict handling, and account deletion remain deferred.

Subscription lifecycle requirements implemented in the subsequent control slice: inactive subscriptions remain listed and do not generate future funding needs; a placeholder date is not a real unpaid charge. Genuine unpaid charges remain owed. Subscriptions included in another bill (for example Netflix through T-Mobile) should remain visible without double allocation. Reactivation must require confirmation of the amount and next charge date. The controls are separate from general editing so charge-responsibility decisions require explicit confirmation. Annual subscriptions currently record the full renewal amount and date; monthly set-aside tracking is also deferred.

The user approved tracking subscriptions as the same obligation records in a separate page section. `BillOccurrence.kind` is constrained to `bill` or `subscription`, defaulting to `bill`. Migration `0004_bill_subscription_kind` labels existing obligations as Bills without changing any prior field. The entry form accepts either type; separate Bills and Subscriptions sections each retain funding-deadline order. All calculations, integer-cent handling, and default/override funding buffers are shared. Reclassification is now available through editing; recurring schedules, reservations, and payment behavior remain deferred. Subscription planning is within the approved local prototype scope.

The user approved storing real local bill-planning records on 2026-10-27. `BillOccurrence` in `bill_models.py` represents one named obligation with integer-cent amount, due date, funding buffer (default three calendar days), stable ID, and UTC creation timestamp. `bill_repository.py` validates creation and sorts by calculated funding deadline. `bill_routes.py` and `templates/bills.html` supply manual creation/listing at `/bills`. No new dependency is introduced. Migration `0003_bill_occurrences` adds only its table and preserves existing income data.

Zero amounts and zero-day buffers are explicit allowed values; blank amounts are rejected. Funding deadlines use calendar days without holiday/weekend adjustment and cannot precede the supported calendar. This slice has no recurring defaults, deletion, payment lifecycle, confirmed reservations, funding allocation, or Sheets bill import. Past obligations remain visible. Refresh after save does not repeat a submission; explicit repeated bill submissions are not deduplicated. Bill records now reference optional named payment accounts, but are not connected to imported transaction identity or account balances. Local data does not synchronize across machines.

The approved read-only income forecast at `/income/forecast` shows saved paydays across all sources, sorted chronologically, for a selectable 1–365 day horizon (90 by default). Today is day one; the last included date is today + horizon - 1. The selection is a validated URL parameter, not a stored preference. The current date comes from the local computer. Expected net uses individual overrides before source defaults; known amounts are summed in integer cents. Unknown amounts are explicitly counted and excluded from the known total; zero is distinct from unknown. Empty periods display an empty state. It neither writes records nor represents deposits, balances, or funds available. Missing calendar dates, overdue deposits, reconciliation, and recurring generation remain deferred.

1. The user opens the local Flask app.
2. The user selects a month sheet.
3. The user uploads one or more `.csv` or `.xlsx` bank export files.
4. The app detects the account from the uploaded filename.
5. The app parses transactions, assigns a budget category, and sorts by date.
6. The app checks existing Google Sheets rows for duplicates.
7. The app writes new transactions to the sheet and skips duplicates.
8. The app shows an upload report and writes a CSV report/log locally.

### Amount And Month Conventions

- Descriptions beginning with `Roundup ` map to the workbook category `Round up Transfer`, whose savings-summary entry is at row 44 in the current template. The existing summary formula totals matching imported amounts; the app does not write directly into that summary cell. Existing imported categories are not automatically updated when rules change.
- Imported amounts intentionally use positive magnitudes. Category-based budget treatment determines whether a transaction contributes as income or expense; preserving the source bank's amount sign is not the current import contract.
- The report's amount totals sum transaction magnitudes and may combine income and expenses. They are not spending-only totals or signed net cash flow.
- The selected worksheet is the import destination, not a date filter. The user normally exports the current month's transactions before uploading. A cross-month export is imported in full to the selected worksheet; the past-30-days export used for TEST was intentional.
- A manual source-file audit on 2026-10-26 confirmed that all 295 rows in the tested export matched the initial upload report after the intended absolute-value conversion, with no omitted or extra rows and no cent-rounding discrepancies. A repeat upload produced 295 duplicates and no additions. This verifies the tested export, not every possible bank format.

## Current Inputs

- Bank transaction exports in `.csv` or `.xlsx` format.
- Filename text that identifies the account.
- A local Google service account credentials file.
- A Google Sheets budget workbook with month-named worksheets.

## Current Outputs

- New rows written to the selected worksheet.
- A browser report showing added and duplicate transactions.
- Generated CSV report files.
- Generated upload log entries.

### Report Columns

- The browser report includes a read-only, expandable MISC Review grouped by exact parsed description, with separate added/duplicate counts and decimal totals. Case differences remain distinct; description text is escaped for display. Only transactions assigned exactly `MISC` appear. No rules are inferred or changed, and no worksheet data is modified by this view.
- The browser report includes an alphabetically ordered Budget Name Summary above the detailed tables. Each category shows separate added/duplicate counts and amount totals, calculated with decimal arithmetic. Empty uploads show a no-transactions message. Totals use transaction magnitudes and are not spending-only totals.
- New CSV reports use `Status`, `Date`, `Amount`, `Account`, `Description`, and `Budget Name`, in that order. Browser report tables show the same transaction fields, with added/duplicate status represented by separate sections.
- `Budget Name` shows the category assigned while parsing this upload, including for skipped duplicates. It does not read back or change an existing worksheet row's category. Reports generated before this column was added retain their original contents.

## Reset TEST

- The upload page links to a separate Reset TEST confirmation page. A confirmed POST with a one-use session token clears constant values only in H, I, K, O, and P, rows 69–383, on the worksheet named exactly `TEST`.
- Formula cells, formatting, headings, other columns and rows, live-month worksheets, and local reports/logs are preserved. Missing/invalid confirmation never connects to Sheets. An empty section requires no clear request.
- The current template's imported section ends at row 383; row 384 contains the Total Transactions heading and formula. Reset leaves that total row and all lower rows untouched. Old overflow entries below the total row were cleared manually before the fresh TEST verification. The upload writer currently does not enforce the section's ending row.
- Future use may require adding transaction rows at the bottom of the imported section. How the app discovers and enforces an expanded section boundary remains an open decision; this reset does not assume all lower worksheet rows are safe to clear.

## Known Technical Shape

- The app is currently a small Flask application.
- Flask routes and upload workflow coordination live in `app.py`.
- `start_app.ps1` manages the local-only `local_server.py` process on 127.0.0.1:5000. It checks the running source fingerprint, supports restart/status/stop, and leaves unrelated processes untouched. The launcher-only status route reports the startup version; credentials, uploads, and logs are excluded from the fingerprint. Local server binding is exclusive on Windows to prevent overlapping listeners. The batch launcher uses the same restart workflow; direct `python app.py` remains a separate manual entry point.
- The home-page upload form and styling live in `templates/upload.html`; the results-page layout, styling, summary totals, and download link live in `templates/report.html`. Missing-credentials and general upload-error pages live in `templates/missing_credentials.html` and `templates/upload_error.html`. Flask renders these templates. The report and error templates deliberately preserve legacy unescaped rendering during extraction; transaction-table HTML still comes from `upload_report.py`. Validation responses remain plain text.
- Transaction parsing and category matching live in `transaction_processor.py`.
- Uploaded-file validation, safe filename storage, account detection, parser calls, and combined date sorting live in `upload_processing.py`. Its helper returns transactions plus an optional validation message; storage/parser exceptions propagate to the route. The route handles missing file selection and creates output folders. Files are still saved before account detection, and earlier saved uploads remain if a later file fails validation.
- Google authentication, worksheet selection, and worksheet import orchestration live in `budget_sheet.py`: it checks duplicates against rows starting at row 69, finds the first empty transaction row from the same fetched values without per-cell network reads, writes new transactions to columns H, I, K, O, and P, and returns added and duplicate lists. Duplicate-only imports skip the destination-row search and worksheet write. The route supplies the credentials path, workbook name, and month, and handles the missing-credentials response.
- Report row/HTML construction, CSV report writing, and upload-log appending live in `upload_report.py`. The Flask route chooses file paths and supplies report data and log rows to the writers. The log writer adds a header when the log file does not yet exist.
- Generated uploads, reports, logs, virtual environments, and credentials are local-only files.

## Open Decisions

- Which current bugs should be fixed before restructuring?
- Which current bugs will be replaced by planned features and should not receive duplicate effort?
- What should the next feature set look like?
- Should category rules remain in Python code, move to a config file, or move into a user-editable interface?
- How should account detection work when filename patterns change?
- What test fixtures can safely represent bank exports without exposing personal data?
- What should the long-term UI look like?
- During budgeting architecture design, which payroll/allocation records belong in application storage and which should be synchronized or displayed in Google Sheets?

## Non-Goals Until Approved

- Do not add authentication.
- Do not deploy to the cloud.
- Do not redesign the UI.
- Real local pay dates, expected-net projections, and individual bill-planning records are explicitly approved. Other real financial workflows remain gated on PostgreSQL migration/recovery, access controls, shared-operation verification, and user approval. Local planning data must not be treated as synchronized across computers.
- Do not replace Google Sheets as the destination.
- Do not rewrite the app into another framework.

These may become approved later, but they are not current implementation requirements.

## Approved Future Budgeting Requirements

These requirements remain inputs for incremental financial-system development. The shared-dataset architecture and initial income-calendar persistence are approved; later financial services require separately scoped milestones. The broader product vision also includes income reconciliation, bill/payment lifecycles, transfers, balances, pending activity, category budgets, month-end closing, manual splits, rule management, and nightly check-in; this first persistence slice does not implement those services.

### Pay Calendar And Pay Schedule

The budgeting system must not assume income arrives on fixed calendar dates such as the 1st and 15th. It must eventually model actual confirmed pay dates because employer pay schedules can move through the calendar while bill due dates remain relatively fixed.

The current approved workflow is manual selection on one yearly calendar labeled with the income source and year, such as "Select pay dates for WSP — 2026". Selected dates save together as Draft; dates already stored for that source are marked and skipped. This route checks for existing dates within its transaction; concurrent multi-writer uniqueness is not yet guaranteed and must be addressed before shared deployment. The individual-date form remains available and does not deduplicate repeated entries. No schema changes or new dependencies are needed. PDF extraction is deferred. Future source-file import may be reconsidered; the app must not hard-code one employer's payroll schedule into Python.

Imported calendar data should follow this conceptual flow:

```text
Employer Pay Calendar
    -> Import / extraction
    -> Detected pay periods and pay dates
    -> User review
    -> User confirmation
    -> Confirmed Pay Schedule
    -> Budget / paycheck allocation engine
```

Detected pay dates must not automatically become trusted budgeting data. The user must be able to review detected dates, correct them, and confirm the schedule before it becomes active for budgeting calculations.

The future pay schedule model should leave room for:

- Pay date.
- Pay-period start and end dates, when available.
- Expected or guaranteed pay amount.
- Actual pay amount when known.
- Confirmation status.
- Source calendar reference.
- Notes or manual corrections.

The architecture must support different schedules in different years without rewriting historical schedules. If employment or pay frequency changes, a new future schedule should be able to replace future planning data without changing historical payroll records.

### Paycheck-To-Bill Allocation

The monthly budget answers: "What do I owe or plan to spend?"

The paycheck allocation system answers: "Which money should pay for it, and when should I reserve that money?"

The allocation engine should use actual confirmed pay dates to determine which paycheck or paychecks should fund upcoming bills and recurring obligations. Allocation must be based on timing rather than only the calendar month in which a bill appears.

Calendar-month boundaries must not limit the calculation. For example, a bill due June 1 may need to be funded by a paycheck received in May. The allocation logic must also work across calendar-year boundaries.

The allocation engine should operate on period-specific bill instances rather than changing recurring bill templates:

```text
Recurring Template
    -> Monthly Bill Instance
    -> Due Date / Fund-By Date
    -> Applicable Paychecks
    -> Recommended Allocation
    -> Optional Manual Override
```

Changing a paycheck allocation must not modify the recurring bill template.

### Fund-By Dates And Safety Buffer

The architecture should support a configurable funding safety buffer. Instead of treating the due date as the last acceptable funding date, the system may calculate:

```text
Fund-By Date = Due Date - Safety Buffer
```

For example, a bill due June 1 with a 3-day safety buffer has a fund-by date of May 29. The allocation engine should ensure enough money is reserved by the fund-by date.

The safety buffer must be configurable rather than hard-coded.

### Automatic Split Funding And Overrides

Automatic split funding is a desired feature. The system should be capable of recommending that a bill be funded gradually across multiple applicable paychecks instead of always assigning the full amount to the paycheck immediately before the due date.

The allocation strategy should eventually consider:

- Bill amount.
- Bill due date and fund-by date.
- Available paychecks before the deadline.
- Other obligations assigned to those paychecks.
- Expected available income.
- Existing money already reserved toward the bill.

Do not assume an equal split is always the best algorithm. Propose the allocation strategy during architecture design.

Automatic allocation is a recommendation/default, not a mandatory allocation. The user must be able to override the recommended split, including assigning all funding to one paycheck or manually distributing funding across multiple paychecks.

The system should preserve the distinction between recommended allocation and manual allocation when practical. The architecture should leave room for allocation modes such as Auto, One Paycheck, Split Across Paychecks, and Manual. Exact UI details remain a later design decision.

### Paycheck Funding View

The app should eventually provide a view organized around paychecks rather than only calendar months. For each upcoming paycheck, the user should be able to see:

- Pay date.
- Expected paycheck amount.
- Bills and obligations funded from that paycheck.
- Amount reserved toward each obligation.
- Total amount that must be reserved.
- Remaining money after required reserves.

This view should make it immediately clear what money from each paycheck is already committed.

Biweekly payroll schedules that create three-paycheck calendar months must be handled correctly. A third paycheck must not automatically be treated as extra money. The allocation engine should first look ahead to upcoming obligations and determine whether that paycheck needs to fund future bills. Only money remaining after required reserves should be treated as available for savings, debt payments, sinking funds, discretionary spending, or other financial goals.

### Google Sheets Boundary

Do not assume the employer pay calendar itself must be embedded in the existing Google Sheets workbook.

Preferred architectural direction:

- Python/Flask application: pay-calendar import, review/confirmation, pay-schedule management, paycheck-allocation calculations, and paycheck-oriented funding views.
- Google Sheets: financial storage/reporting where useful, optional output of resulting allocations, and optional budget/dashboard integration.

During architecture design, decide what payroll and allocation data belongs in application storage versus what should be synchronized or displayed in Google Sheets.

### Historical Integrity

Historical payroll schedules, bill instances, recommendations, and manual allocations should remain historically accurate.

Future changes to employer payroll schedules, recurring bill amounts, recurring due dates, allocation strategy, or safety-buffer settings must not silently rewrite completed historical periods.

The architecture must distinguish between historical records and future planning defaults.
