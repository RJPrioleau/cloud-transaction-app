"""Read-only transfer arithmetic, separate from confirmed moves/reservations."""
from datetime import date
import secrets

from flask import Blueprint, current_app, redirect, render_template, request, session, url_for
from sqlalchemy.exc import SQLAlchemyError

from database import create_database_engine, session_scope
from bill_funding_lab import (
    clear_sent_payment, confirm_funding, funding_plan, mark_payment_sent, release_funding,
    undo_payment_sent, withdrawal_suggestions,
)
from funding_checklist import checklist, transfer_totals
from income_repository import net_amount_text, parse_net_cents

funding = Blueprint('funding', __name__)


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


@funding.route('/bills/lab', methods=['GET', 'POST'])
def lab():
    cycle = request.args.get('cycle', 'current')
    if cycle not in ('current', 'next'):
        return 'Choose the current or next pay cycle.', 400
    default_id = request.args.get('default', '')
    token = session.setdefault('bill_lab_token', secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen Bill Pay Lab.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error = None
    try:
        if request.method == 'POST':
            try:
                with session_scope(engine) as db:
                    review = dict(cycle=cycle, default_id=default_id, version=request.form.get('version'))
                    action = request.form.get('action')
                    if action == 'release':
                        release_funding(db, allocation_id=request.form.get('allocation_id'), **review)
                        message = 'Set-aside released. The recorded balance is unchanged.'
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
                    elif action == 'clear':
                        clear_sent_payment(db, payment_id=request.form.get('payment_id'),
                                           movement_id=request.form.get('movement_id'), **review)
                        message = 'Payment cleared and its set-aside released. No balance change was recorded.'
                    else:
                        transfer_amount = parse_net_cents(request.form.get('transfer_amount', ''))
                        try:
                            transfer_date = date.fromisoformat(request.form.get('transfer_date', '')) if transfer_amount else None
                        except ValueError:
                            raise ValueError('Enter the date the transfer was completed.') from None
                        confirm_funding(db, destination=request.form.get('destination'),
                            selected=request.form.getlist('bill'), kept=parse_net_cents(request.form.get('keep', '')) or 0,
                            transfer_amount=transfer_amount, source=request.form.get('source'),
                            transfer_date=transfer_date, confirmed=request.form.get('confirm') == 'yes',
                            override=request.form.get('override') == 'yes', **review)
                        message = 'Funding confirmed.'
                session['bill_lab_message'] = message
                return redirect(url_for('funding.lab', cycle=cycle, default=default_id), code=303)
            except ValueError as invalid:
                error = str(invalid)
        with session_scope(engine) as db:
            plan = funding_plan(db, cycle, default_id)
            withdrawals = withdrawal_suggestions(db, plan)
        return render_template('bill_funding_lab.html', plan=plan, cycle=cycle, default_id=default_id,
                               token=token, error=error, message=session.pop('bill_lab_message', None),
                               withdrawals=withdrawals, money=net_amount_text), 400 if error else 200
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Bill Pay Lab database unavailable (%s)', type(unavailable).__name__)
        return 'Bill Pay Lab is unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()
