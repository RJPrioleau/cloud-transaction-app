"""Debt inventory forms; never write asset balances, bills, or Sheets."""
from datetime import date
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from database import create_database_engine, session_scope
from debt_models import DebtAccount, DebtBillLink, DebtBillChange
from bill_models import BillSchedule
from debt_bill_repository import save_debt_bill_link
from debt_repository import (DEBT_TYPES, apr_text, create_debt, debt_history,
    latest_debt_balances, optional_date, record_debt_balance, parse_apr)
from debt_calculations import fixed_payment_projection
from debt_strategy import compare_strategies
from income_repository import parse_net_cents, net_amount_text

debts = Blueprint('debts', __name__)


@debts.route('/debts/compare', methods=['GET', 'POST'])
def compare():
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        with session_scope(engine) as db:
            records = list(db.scalars(select(DebtAccount).order_by(DebtAccount.name, DebtAccount.id)))
            balances = latest_debt_balances(db)
            links = {link.debt_id: link for link in db.scalars(select(DebtBillLink))}
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Debt comparison facts unavailable (%s)', type(unavailable).__name__)
        return 'Debt facts unavailable. Check migration and connection status.', 503
    finally:
        engine.dispose()
    active = [debt for debt in records if debt.status == 'active']
    values = request.form.to_dict() if request.method == 'POST' else {'extra': '0.00'}
    if request.method == 'GET':
        for debt in active:
            balance, link = balances.get(debt.id), links.get(debt.id)
            values['balance_' + debt.id] = net_amount_text(balance.amount_cents) if balance else ''
            values['apr_' + debt.id] = apr_text(debt.apr_units).removesuffix('%') if debt.apr_units is not None else ''
            values['payment_' + debt.id] = net_amount_text(link.baseline_cents if link else debt.minimum_payment_cents)
    result, error, status = None, None, 200
    if request.method == 'POST':
        try:
            if request.form.get('assumptions') != 'yes':
                raise ValueError('Confirm the approximate monthly calculation and scenario-only payments.')
            scenarios = [dict(id=debt.id, name=debt.name,
                balance_cents=parse_net_cents(values.get('balance_' + debt.id, '')),
                apr_units=parse_apr(values.get('apr_' + debt.id, '')),
                payment_cents=parse_net_cents(values.get('payment_' + debt.id, ''))) for debt in active]
            result = compare_strategies(scenarios, parse_net_cents(values.get('extra', '')))
        except ValueError as invalid:
            error, status = str(invalid), 400
    return render_template('debt_comparison.html', debts=active, excluded=[d for d in records if d.status != 'active'],
        balances=balances, links=links, values=values, result=result, error=error,
        money=net_amount_text, apr_text=apr_text), status


@debts.route('/debts/<debt_id>/bill', methods=['GET', 'POST'])
def bill_link(debt_id):
    key = 'debt_bill_token_' + debt_id
    token = session.setdefault(key, secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen the debt/bill link.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status = None, 200
    try:
        with session_scope(engine) as db:
            if db.get(DebtAccount, debt_id) is None:
                abort(404)
        if request.method == 'POST':
            try:
                try:
                    revision = int(request.form.get('revision', ''))
                except ValueError:
                    raise ValueError('Refresh the link form before confirming.') from None
                with session_scope(engine) as db:
                    save_debt_bill_link(db, debt_id, request.form.get('schedule_id'),
                        parse_net_cents(request.form.get('baseline', '')), expected_revision=revision,
                        request_key=token, note=request.form.get('note', ''),
                        confirmed=request.form.get('confirm') == 'yes')
                session.pop(key, None)
                return redirect(url_for('debts.bill_link', debt_id=debt_id), code=303)
            except ValueError as invalid:
                error, status = str(invalid), 400
        with session_scope(engine) as db:
            debt = db.get(DebtAccount, debt_id)
            link = db.scalar(select(DebtBillLink).where(DebtBillLink.debt_id == debt_id))
            schedules = list(db.scalars(select(BillSchedule).order_by(BillSchedule.name)))
            changes = list(db.scalars(select(DebtBillChange).where(DebtBillChange.link_id == link.id)
                .order_by(DebtBillChange.id.desc()))) if link else []
        values = request.form if request.method == 'POST' else dict(
            schedule_id=link.bill_schedule_id if link else '',
            baseline=net_amount_text(link.baseline_cents if link else debt.minimum_payment_cents))
        return render_template('debt_bill_link.html', debt=debt, link=link, schedules=schedules,
            changes=changes, values=values, token=token, error=error, money=net_amount_text), status
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Debt/bill planning unavailable (%s)', type(unavailable).__name__)
        return 'Debt/bill planning unavailable. Check migration and connection status.', 503
    finally:
        engine.dispose()


@debts.route('/debts/projection', methods=['GET', 'POST'])
@debts.route('/debts/<debt_id>/projection', methods=['GET', 'POST'])
def projection(debt_id=None):
    values = request.form.to_dict() if request.method == 'POST' else {}
    debt, recorded = None, None
    if debt_id:
        engine = create_database_engine(current_app.config.get('DATABASE_URL'))
        try:
            with session_scope(engine) as db:
                debt = db.get(DebtAccount, debt_id)
                if debt is None:
                    abort(404)
                if debt.debt_type != 'credit_card':
                    return 'This estimate currently supports credit-card scenarios only.', 400
                recorded = latest_debt_balances(db).get(debt.id)
            if request.method == 'GET':
                values = dict(balance=net_amount_text(recorded.amount_cents) if recorded else '',
                    apr=apr_text(debt.apr_units).removesuffix('%') if debt.apr_units is not None else '',
                    payment=net_amount_text(debt.minimum_payment_cents))
        except SQLAlchemyError as unavailable:
            current_app.logger.error('Debt projection facts unavailable (%s)', type(unavailable).__name__)
            return 'Debt facts unavailable. Check the connection and migration status.', 503
        finally:
            engine.dispose()
    result, error, status = None, None, 200
    if request.method == 'POST':
        try:
            if request.form.get('assumptions') != 'yes':
                raise ValueError('Confirm the fixed-rate, no-new-purchases assumptions for this scenario.')
            result = fixed_payment_projection(parse_net_cents(values.get('balance', '')),
                parse_apr(values.get('apr', '')), parse_net_cents(values.get('payment', '')))
        except ValueError as invalid:
            error, status = str(invalid), 400
    return render_template('debt_projection.html', debt=debt, recorded=recorded, values=values,
        result=result, error=error, money=net_amount_text, apr_text=apr_text), status


@debts.route('/debts', methods=['GET', 'POST'])
@debts.route('/debts/<debt_id>', methods=['GET', 'POST'])
def inventory(debt_id=None):
    key = 'debt_token_' + (debt_id or 'create')
    token = session.setdefault(key, secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen debt inventory and review before confirming.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status = None, 200
    try:
        if request.method == 'POST':
            try:
                with session_scope(engine) as db:
                    debt = db.get(DebtAccount, debt_id) if debt_id else None
                    if debt_id and debt is None:
                        abort(404)
                    if request.form.get('confirm') != 'yes':
                        raise ValueError('Confirm saving these debt facts and any balance history.')
                    if debt is None:
                        debt = create_debt(db, request.form, request_key=token)
                    amount = parse_net_cents(request.form.get('balance', ''))
                    if amount is None and debt_id:
                        raise ValueError('Enter a known outstanding balance; zero is allowed.')
                    if amount is not None:
                        try:
                            previous = int(request.form['previous']) if request.form.get('previous') else None
                        except ValueError:
                            raise ValueError('Reopen the debt history to refresh its balance.') from None
                        record_debt_balance(db, debt.id, amount,
                            optional_date(request.form.get('balance_date', ''), 'balance date'),
                            request.form.get('note', ''), request_key=token,
                            expected_version=previous, check_version=bool(debt_id))
                    destination = debt.id
                session.pop(key, None)
                return redirect(url_for('debts.inventory', debt_id=destination), code=303)
            except ValueError as invalid:
                error, status = str(invalid), 400
        with session_scope(engine) as db:
            debt = db.get(DebtAccount, debt_id) if debt_id else None
            if debt_id and debt is None:
                abort(404)
            records = list(db.scalars(select(DebtAccount).order_by(DebtAccount.name, DebtAccount.id)))
            balances = latest_debt_balances(db)
            history = debt_history(db, debt_id) if debt_id else []
        return render_template('debts.html', debt=debt, debts=records, balances=balances, history=history,
            kinds=DEBT_TYPES, token=token, error=error, values=request.form,
            today=date.today().isoformat(), money=net_amount_text, apr_text=apr_text), status
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Debt inventory unavailable (%s)', type(unavailable).__name__)
        return 'Debt inventory unavailable. Check migration/connection status after backing up your data.', 503
    finally:
        engine.dispose()
