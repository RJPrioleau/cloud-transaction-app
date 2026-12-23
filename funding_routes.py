"""Read-only transfer arithmetic, separate from confirmed moves/reservations."""
from contextlib import nullcontext
from datetime import date
from pathlib import Path
import secrets
from threading import Lock

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from database import create_database_engine, session_scope
from budget_sheet import WorksheetConflict, open_budget_worksheet, post_cleared_payment
from bill_funding_models import BillPaymentSheetReceipt, SentBillPayment, SplitBillWithdrawal
from bill_funding_lab import (
    clear_other_account, other_account_matches, autopay_suggestions, bill_amount_review_rows, clear_autopay, clear_posted_split, clear_sent_payment,
    confirm_cycle_bill_amounts, confirm_funding,
    cycle_progress, debt_extra_options, funding_plan, mark_payment_sent, release_funding,
    release_debt_excess, reserve_annual_renewal, save_annual_savings_account, save_debt_cycle_plan, save_payment_fee_override,
    undo_clearance, undo_payment_sent,
    split_withdrawal_options, withdrawal_suggestions,
)
from funding_checklist import checklist, transfer_totals
from income_repository import net_amount_text, parse_net_cents
from import_models import SavedImportSheetPost
from paycheck_preview import paycheck_preview
from cleared_payment_sheet import cleared_sheet_entry
from transaction_processor import CATEGORY_RULES
from workbook_routing import WorkbookDestination, annual_destination

funding = Blueprint('funding', __name__)
posting_lock = Lock()


@funding.route('/bills/lab/confirm-amounts', methods=['GET', 'POST'])
def confirm_amounts():
    cycle = request.args.get('cycle', 'current')
    if cycle not in ('current', 'next'):
        return 'Choose the current or next pay cycle.', 400
    default_id = request.args.get('default', '')
    token = session.setdefault('bill_lab_amount_token', secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen the bill amount review.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error = None
    try:
        if request.method == 'POST':
            try:
                amounts = {field.removeprefix('amount_'): parse_net_cents(value)
                           for field, value in request.form.items() if field.startswith('amount_') and value.strip()}
                if amounts:
                    with session_scope(engine) as db:
                        count = confirm_cycle_bill_amounts(
                            db, cycle=cycle, default_id=default_id, version=request.form.get('version'),
                            amounts=amounts, confirmed=request.form.get('confirm') == 'yes')
                    session.pop('bill_lab_amount_token', None)
                    session['bill_lab_message'] = f'Confirmed amounts for {count} bill(s).'
                    return redirect(url_for('funding.lab', cycle=cycle, default=default_id), code=303)
                error = 'Enter an amount for each bill you want to confirm.'
            except ValueError as invalid:
                error = str(invalid)
        with session_scope(engine) as db:
            plan = funding_plan(db, cycle, default_id)
            rows = bill_amount_review_rows(plan)
        return render_template('bill_amount_review.html', plan=plan, rows=rows, token=token, error=error,
                               cycle=cycle, default_id=default_id, values=request.form, money=net_amount_text), 400 if error else 200
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Bill amount review unavailable (%s)', type(unavailable).__name__)
        return 'Bill amount review is unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()


@funding.get('/bills/lab/paycheck-preview')
def paycheck_preview_page():
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        try:
            days = int(request.args.get('days', '90'))
        except ValueError:
            raise ValueError('Choose a whole number of days from 1 to 365.') from None
        with session_scope(engine) as db:
            preview = paycheck_preview(db, days=days)
    except ValueError as invalid:
        return str(invalid), 400
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Paycheck preview unavailable (%s)', type(unavailable).__name__)
        return 'Paycheck preview unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()
    return render_template('paycheck_preview.html', preview=preview, money=net_amount_text)


@funding.route('/bills/funding', methods=['GET', 'POST'])
def index():
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status, preview, totals = None, 200, None, None
    default_id = request.form.get('default_account_id', '')
    selected = set()
    try:
        with session_scope(engine) as db:
            preview = checklist(db)
        selected = (set(request.form.getlist('selected')) if request.method == 'POST' else
                    {r['key'] for r in preview['rows'] if not r['past_due']})
        if request.method == 'POST':
            if not preview['version'] or request.form.get('version') != preview['version']:
                raise ValueError('Bills or the paycheck window changed. Review the refreshed list and calculate again.')
            totals = transfer_totals(preview, default_id, selected)
    except ValueError as invalid:
        error, status = str(invalid), 400
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Bill funding checklist unavailable (%s)', type(unavailable).__name__)
        return 'Bill funding checklist unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()
    return render_template('funding_checklist.html', preview=preview, totals=totals, error=error,
        selected=selected, default_id=default_id, money=net_amount_text), status


@funding.route('/bills/lab/payments/<int:payment_id>/sheets', methods=['GET', 'POST'])
def payment_sheet(payment_id):
    token = session.setdefault('payment_sheet_token', secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen the payment before posting to Sheets.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        with session_scope(engine) as db:
            if db.scalar(select(SplitBillWithdrawal.movement_id).where(
                SplitBillWithdrawal.payment_id == payment_id).limit(1)):
                return redirect(url_for('funding.lab', _anchor='posted-sheets'), code=303)
            entry = cleared_sheet_entry(db, payment_id)
            receipt = db.get(BillPaymentSheetReceipt, payment_id)
            csv_receipt = db.get(SavedImportSheetPost, entry['payment'].cleared_movement_id) if entry else None
    except ValueError as invalid:
        return str(invalid), 409
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Cleared payment unavailable (%s)', type(unavailable).__name__)
        return 'The cleared payment could not be loaded. Check the database connection.', 503
    else:
        return review_payment_sheet(engine, entry, receipt, token, csv_receipt=csv_receipt)
    finally:
        engine.dispose()


def review_payment_sheet(engine, entry, receipt, token, *, csv_receipt=None):
    if entry is None:
        abort(404)
    credentials = current_app.config.get('BUDGET_CREDENTIALS_FILE')
    sandbox = current_app.config.get('SANDBOX_WORKSPACE')
    test_workbook = current_app.config.get('SHEETS_TEST_WORKBOOK')
    transaction = entry['transaction']
    renames, rename_error = [], False
    if request.method == 'GET' and entry['schedule'] and entry['schedule'].sheets_category:
        from category_renames import category_changes
        try:
            with session_scope(engine) as db:
                renames = category_changes(db, current_app.config, schedule_id=entry['schedule'].id)
        except Exception:
            rename_error = True
    if receipt is not None:
        transaction['budget_name'] = receipt.category
    result, error, status = None, None, 200
    destination = None
    try:
        destination = (WorkbookDestination(current_app.config['BUDGET_SPREADSHEET_NAME'], entry['worksheet'])
                       if sandbox else annual_destination(current_app.config, transaction['date']))
    except ValueError as invalid:
        error, status = str(invalid), 400 if request.method == 'POST' else 200
    workbook = destination.workbook if destination else None
    if destination:
        entry['worksheet'] = destination.month
        if (receipt is None and csv_receipt and csv_receipt.outcome
                and csv_receipt.workbook_id == destination.workbook_id
                and csv_receipt.worksheet == destination.month):
            transaction['budget_name'] = csv_receipt.category
    remember = request.form.get('remember_category') == 'yes'
    if request.method == 'POST' and destination:
        transaction['budget_name'] = category = request.form.get('category', '').strip()
        if request.form.get('clearance') != entry['clearance']:
            error, status = 'The withdrawal match changed. Review the posted withdrawal again before posting.', 409
        elif remember and (entry['schedule'] is None or request.form.get('schedule_id') != entry['schedule'].id):
            error, status = 'The recurring schedule changed. Review the payment before saving its category.', 409
        elif not category or len(category) > 200:
            error, status = 'Enter the exact budget category from your workbook.', 400
        elif request.form.get('confirm') != 'yes':
            error, status = 'Confirm the workbook, worksheet, and category before posting.', 400
        elif destination.workbook_id and (request.form.get('workbook_id') != destination.workbook_id
                                         or request.form.get('worksheet') != destination.month):
            error, status = 'The workbook or worksheet destination changed. Review it again before posting.', 409
        elif not sandbox and (not workbook or not credentials or not Path(credentials).is_file()):
            error, status = 'Configure Google Sheets service-account credentials before posting.', 400
        else:
            try:
                result, receipt = post_and_record_sheet_payment(
                    engine, entry, workbook, credentials, request.form.get('expected_category'), test_workbook or sandbox,
                    remember=remember, workbook_id=destination.workbook_id,
                )
                if result[0] == 'conflict':
                    status = 409
            except ValueError as invalid:
                error, status = str(invalid), 409
            except SQLAlchemyError as unavailable:
                current_app.logger.error('Payment Sheets receipt unavailable (%s)', type(unavailable).__name__)
                error, status = 'Could not save the posting receipt. Retry the same payment to check Sheets for the existing row.', 503
            except Exception as unavailable:
                current_app.logger.error('Payment Sheets posting unavailable (%s)', type(unavailable).__name__)
                error, status = 'Sheets could not confirm the result. Review or retry the same payment.', 502
    categories = sorted({name for _, name in CATEGORY_RULES} | {'Apple Music', 'iCloud +', 'MISC'}
                        | ({transaction['budget_name']} if transaction['budget_name'] else set()))
    return render_template('bill_payment_sheet.html', entry=entry, workbook=workbook, destination=destination, token=token,
                           receipt=receipt, result=result, error=error, categories=categories, remember=remember,
                           renames=renames, rename_error=rename_error,
                           money=net_amount_text), status


def post_and_record_sheet_payment(engine, entry, workbook, credentials, expected_category, sandbox=None, *,
                                  remember=False, workbook_id=None):
    reviewed = entry['payment']
    payment_id = reviewed.id
    month, transaction = entry['worksheet'], entry['transaction']
    with posting_lock:
        with session_scope(engine) as db:
            payment = db.get(SentBillPayment, payment_id)
            if (payment is None or payment.cleared_movement_id != reviewed.cleared_movement_id
                    or payment.cleared_at != reviewed.cleared_at):
                raise ValueError('The withdrawal match changed. Reopen the cleared payment before posting.')
            receipt = db.get(BillPaymentSheetReceipt, payment_id)
            recorded_id = payment.sheets_workbook_id
            if workbook_id and payment.sheet_check_pending and not recorded_id and receipt is None:
                raise ValueError('Resolve the previous posting attempt in its original workbook before changing the destination.')
        worksheet = (sandbox.worksheet(month) if sandbox else
                     WorkbookDestination(workbook, month, workbook_id).open(open_budget_worksheet, credentials))
        resolved_id = getattr(worksheet, 'spreadsheet_id', None) if not sandbox else None
        if not isinstance(resolved_id, str):
            resolved_id = None
        if workbook_id and workbook_id != resolved_id:
            raise ValueError('The worksheet did not resolve to the configured workbook.')
        if recorded_id and resolved_id != recorded_id:
            raise ValueError('This payment was posted to a different workbook or worksheet. Open its recorded destination to review it.')
        if receipt is not None:
            # Older receipts only have the workbook title, so match that before accepting an ID route.
            actual_title = worksheet.spreadsheet.title if workbook_id and not recorded_id else workbook
            if receipt.worksheet != month or (not recorded_id and receipt.workbook != actual_title):
                raise ValueError('This payment was posted to a different workbook or worksheet. Open its recorded destination to review it.')
        with session_scope(engine) as db:
            payment = db.get(SentBillPayment, payment_id)
            previously_uncertain = payment.sheet_check_pending
            payment.sheet_check_pending = True
            payment.sheets_workbook_id = resolved_id
        try:
            result = post_cleared_payment(worksheet, transaction, expected_category=expected_category)
        except WorksheetConflict:
            restore_sheet_check(engine, payment_id, previously_uncertain, recorded_id)
            raise
        if result[0] == 'conflict':
            restore_sheet_check(engine, payment_id, previously_uncertain, recorded_id)
            return result, receipt
        with session_scope(engine) as db:
            db.get(SentBillPayment, payment_id).sheet_check_pending = False
            receipt = db.get(BillPaymentSheetReceipt, payment_id)
            if receipt is None:
                receipt = BillPaymentSheetReceipt(payment_id=payment_id, workbook=workbook, worksheet=month)
                db.add(receipt)
            receipt.category = transaction['budget_name']
            if remember:
                schedule = entry['schedule']
                db.get(type(schedule), schedule.id).sheets_category = receipt.category
        return result, receipt


def restore_sheet_check(engine, payment_id, previously_uncertain, recorded_id):
    if not previously_uncertain:
        with session_scope(engine) as db:
            payment = db.get(SentBillPayment, payment_id)
            payment.sheet_check_pending = False
            payment.sheets_workbook_id = recorded_id


@funding.route('/bills/lab', methods=['GET', 'POST'])
def lab():
    cycle = request.args.get('cycle', 'current')
    if cycle not in ('previous', 'current', 'next'):
        return 'Choose the previous, current or next pay cycle.', 400
    if cycle == 'previous' and request.method == 'POST':
        return 'Previous cycle is read-only.', 405
    default_id = request.args.get('default', '')
    token = session.setdefault('bill_lab_token', secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen Bill Pay Lab.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error = None
    try:
        if request.method == 'POST':
            try:
                action = request.form.get('action')
                guard = posting_lock if action == 'undo_clearance' else nullcontext()
                with guard, session_scope(engine) as db:
                    review = dict(cycle=cycle, default_id=default_id, version=request.form.get('version'))
                    if action == 'release':
                        release_funding(db, allocation_id=request.form.get('allocation_id'), **review)
                        message = 'Set-aside released. The recorded balance is unchanged.'
                    elif action == 'save_debt_plan':
                        save_debt_cycle_plan(
                            db, bill_key=request.form.get('bill_key'),
                            remaining=parse_net_cents(request.form.get('remaining_due', '')),
                            extra=parse_net_cents(request.form.get('optional_extra', '')) or 0, **review)
                        message = 'Debt payment plan saved. Existing set-asides are unchanged.'
                    elif action == 'save_annual_savings':
                        save_annual_savings_account(db, account_id=request.form.get('annual_account'), **review)
                        message = 'Main savings saved for annual bills and yearly subscriptions.'
                    elif action == 'reserve_annual_renewal':
                        reserve_annual_renewal(db, bill_key=request.form.get('bill_key'),
                            account_id=request.form.get('reserve_account'),
                            confirmed=request.form.get('confirm_reserve') == 'yes',
                            override=request.form.get('override') == 'yes', **review)
                        message = 'Existing money reserved for this renewal. No transfer was recorded.'
                    elif action == 'release_debt_excess':
                        release_debt_excess(db, destination=request.form.get('destination'),
                                            bill_key=request.form.get('bill_key'), **review)
                        message = 'Excess set-aside released. The recorded balance is unchanged.'
                    elif action == 'save_payment_fee':
                        save_payment_fee_override(
                            db, bill_key=request.form.get('bill_key'),
                            fee=parse_net_cents(request.form.get('payment_fee', '')), **review)
                        message = 'Payment fee updated for this occurrence.'
                    elif action == 'sent':
                        try:
                            sent_date = date.fromisoformat(request.form.get('sent_date', ''))
                        except ValueError:
                            raise ValueError('Enter the date you sent the payment.') from None
                        mark_payment_sent(db, destination=request.form.get('destination'),
                            bill_key=request.form.get('bill_key'), amount=parse_net_cents(request.form.get('sent_amount', '')),
                            sent_date=sent_date, **review)
                        message = 'Payment marked Sent. Its set-aside stays in place.'
                    elif action == 'undo_sent':
                        undo_payment_sent(db, payment_id=request.form.get('payment_id'), **review)
                        message = 'Sent entry undone. The set-aside is still available for this bill.'
                    elif action == 'clear_posted_split':
                        clear_posted_split(db, destination=request.form.get('destination'),
                            bill_key=request.form.get('bill_key'), movement_ids=request.form.getlist('split_movement'),
                            confirmed=request.form.get('confirm_split') == 'yes', **review)
                        message = 'Bill cleared using withdrawals already in Sheets. The set-aside was released.'
                    elif action == 'clear_other_account':
                        clear_other_account(db, bill_key=request.form.get('bill_key'),
                            movement_id=request.form.get('movement_id'),
                            confirmed=request.form.get('other_account') == 'yes',
                            change_default=request.form.get('change_default') == 'yes', **review)
                        message = 'Bill cleared using the existing CSV payment. Balances and Sheets were unchanged.'
                    elif action == 'clear_autopay':
                        clear_autopay(db, destination=request.form.get('destination'), bill_key=request.form.get('bill_key'),
                                      movement_id=request.form.get('movement_id'),
                                      confirmed=request.form.get('confirm_autopay') == 'yes',
                                      adjusted_amount=request.form.get('adjusted_amount'),
                                      remember=request.form.get('remember_adjusted') == 'yes', **review)
                        message = 'Autopay matched to the posted withdrawal. The account balance was unchanged.'
                    elif action == 'clear':
                        clear_sent_payment(db, payment_id=request.form.get('payment_id'),
                                           adjusted_amount=request.form.get('adjusted_amount'),
                                           confirmed=request.form.get('confirm_adjusted') == 'yes',
                                           remember=request.form.get('remember_adjusted') == 'yes',
                                           movement_id=request.form.get('movement_id'), **review)
                        message = 'Payment cleared and its set-aside released. No balance change was recorded.'
                    elif action == 'undo_clearance':
                        undo_clearance(db, payment_id=request.form.get('payment_id'), **review)
                        message = 'Clearance undone. The payment is Sent again and its set-aside was restored.'
                    else:
                        transfer_amount = parse_net_cents(request.form.get('transfer_amount', ''))
                        try:
                            transfer_date = date.fromisoformat(request.form.get('transfer_date', '')) if transfer_amount else None
                        except ValueError:
                            raise ValueError('Enter the date the transfer was completed.') from None
                        selected = request.form.getlist('bill')
                        annual_amounts = {key: parse_net_cents(request.form[f'annual_amount_{key}'])
                                          for key in selected if f'annual_amount_{key}' in request.form}
                        confirm_funding(db, destination=request.form.get('destination'),
                            selected=selected, kept=parse_net_cents(request.form.get('keep', '')) or 0,
                            transfer_amount=transfer_amount, source=request.form.get('source'),
                            transfer_date=transfer_date, confirmed=request.form.get('confirm') == 'yes',
                            override=request.form.get('override') == 'yes', annual_amounts=annual_amounts, **review)
                        message = 'Funding confirmed.'
                session['bill_lab_message'] = message
                return redirect(url_for('funding.lab', cycle=cycle, default=default_id), code=303)
            except ValueError as invalid:
                error = str(invalid)
        with session_scope(engine) as db:
            plan = funding_plan(db, cycle, default_id)
            if cycle == 'previous':
                return render_template('bill_funding_lab.html', plan=plan, cycle=cycle, default_id=default_id,
                                       progress=cycle_progress(plan), money=net_amount_text)
            other_matches = other_account_matches(db, plan)
            withdrawals = withdrawal_suggestions(db, plan)
            split_options = split_withdrawal_options(db, plan)
            autopay_matches = autopay_suggestions(db, plan) if cycle == 'current' else {}
        return render_template('bill_funding_lab.html', plan=plan, other_matches=other_matches, progress=cycle_progress(plan), cycle=cycle, default_id=default_id,
                               token=token, error=error, message=session.pop('bill_lab_message', None),
                               withdrawals=withdrawals, split_options=split_options,
                               autopay_matches=autopay_matches, money=net_amount_text), 400 if error else 200
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Bill Pay Lab database unavailable (%s)', type(unavailable).__name__)
        return 'Bill Pay Lab is unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()


@funding.post('/bills/lab/debt-extra')
def debt_extra_review():
    action = request.form.get('action')
    if action not in ('prefill', 'select', 'save'):
        abort(400)
    token = session.setdefault('bill_lab_token', secrets.token_urlsafe(32))
    if action != 'prefill' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen the debt comparison and review the payment again.', 400
    raw_month = request.form.get('billing_month') or date.today().strftime('%Y-%m')
    try:
        month = date.fromisoformat(raw_month + '-01')
    except ValueError:
        return 'Choose a valid billing month.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    options, selected, error = [], None, None
    extra = request.form.get('extra', '')
    recommended = request.form.get('recommended_debt', '')
    keep_lender_value = False
    try:
        with session_scope(engine) as db:
            options = debt_extra_options(db, month)
            if action == 'prefill':
                selected = next((option for option in options if option['debt_id'] == recommended), None)
            else:
                selected = next((option for option in options if option['value'] == request.form.get('option')), None)
                if selected is None:
                    raise ValueError('The available bill cycles changed. Choose a debt to review again.')
            if action == 'save':
                if selected['value'] != request.form.get('reviewed_option'):
                    raise ValueError('Review the newly selected debt and its lender amount before saving.')
                keep_lender_value = True
                amount = parse_net_cents(extra)
                if amount is None:
                    raise ValueError('Enter an optional extra amount, including zero.')
                save_debt_cycle_plan(
                    db, bill_key=selected['key'], remaining=parse_net_cents(request.form.get('remaining_due', '')),
                    extra=amount, cycle=selected['cycle'], default_id='', version=selected['version'])
        if action == 'save':
            session['bill_lab_message'] = 'Debt payment plan saved. Review funding for the selected bill.'
            return redirect(url_for('funding.lab', cycle=selected['cycle']), code=303)
    except ValueError as invalid:
        error = str(invalid)
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Debt extra review unavailable (%s)', type(unavailable).__name__)
        return 'Bill Pay Lab is unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()
    remaining = (request.form.get('remaining_due', '') if keep_lender_value else
                 net_amount_text(selected['remaining']) if selected else '')
    return render_template('debt_extra_review.html', token=token, options=options, selected=selected,
                           month=raw_month, extra=extra, remaining=remaining, error=error,
                           money=net_amount_text), 400 if error else 200
