"""Debt inventory, projections, and reviewed worksheet updates."""
from contextlib import nullcontext
from datetime import date
import secrets
import json

from flask import Blueprint, abort, current_app, redirect, render_template, request, send_file, session, url_for
from google.auth.exceptions import GoogleAuthError
from gspread.exceptions import GSpreadException, SpreadsheetNotFound, WorksheetNotFound
from requests.exceptions import RequestException
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from budget_sheet import worksheet_write_lock
from database import create_database_engine, session_scope
from debt_models import DebtAccount, DebtBillLink, DebtBillChange, HybridPlan
from hybrid_plan import load_plan, edited_settings, project, month_after
from hybrid_sheet import posted_payments, snapshot, publish
from bill_models import BillSchedule
from bill_repository import create_bill
from monthly_bill_repository import enable_monthly_bill
from debt_bill_repository import save_debt_bill_link
from debt_repository import (DEBT_TYPES, apr_text, cleared_debt_payments, create_debt, debt_history,
    latest_debt_balances, loan_terms, optional_date, payment_terms, record_debt_balance, parse_apr)
from debt_calculations import fixed_payment_projection
from debt_comparison_export import comparison_workbook
from debt_strategy import compare_strategies
from debt_snowball_sheet import open_snowball_sheet, set_snowball_link, snowball_preview
from paycheck_preview import debt_funding_window, forecast_extra_limit
from income_repository import parse_net_cents, net_amount_text

debts = Blueprint('debts', __name__)


@debts.route('/debts/hybrid', methods=['GET', 'POST'])
def hybrid():
    token = session.setdefault('hybrid_token', secrets.token_urlsafe(32))
    action = request.form.get('action') if request.method == 'POST' else None
    if request.method == 'POST' and (not secrets.compare_digest(token, request.form.get('token', ''))
                                     or action not in ('save', 'refresh', 'preview', 'publish')):
        abort(400)
    config = current_app.config
    if config.get('SANDBOX_WORKSPACE') and action in ('refresh', 'preview', 'publish'):
        abort(400)
    engine = create_database_engine(config.get('DATABASE_URL'))
    result = preview = error = None
    status = 200
    try:
        with worksheet_write_lock if action == 'publish' else nullcontext(), session_scope(engine) as db:
            if action:
                db.execute(update(HybridPlan).values(revision=HybridPlan.revision))
            plan, settings, records, version = load_plan(db, date.today())
            if action and version != request.form.get('version'):
                raise ValueError('Balances or plan changed. Reload the plan before saving.')
            if action == 'save':
                settings = edited_settings(request.form, records, settings)
                records.sort(key=lambda d: settings['order'].index(d['id']))
            start = date.fromisoformat(settings['start'] + '-01')
            if any(d['as_of'] and d['as_of'] >= month_after(start, 1) for d in records):
                raise ValueError('Move the first projection month forward to cover the latest balance dates.')
            if action == 'refresh':
                fresh = posted_payments(config, start, records)
                for key, payments in settings.get("posted", {}).items():
                    older = [p for p in payments if p["day"][:7] != settings["start"]]
                    if older:
                        fresh.setdefault(key, []).extend(older)
                settings["posted"] = fresh
            result = project(records, settings)
            if action in ('save', 'refresh'):
                if not plan:
                    plan = HybridPlan(id=1, revision=0)
                    db.add(plan)
                plan.settings = json.dumps(settings)
                plan.revision += 1
                session['hybrid_message'] = ('Plan saved. Projection recalculated.' if action == 'save'
                                             else 'Sheets payments refreshed. Posted amounts count toward this month’s budget once.')
            if action in ('preview', 'publish'):
                book = config.get('BUDGET_WORKBOOK_IDS', {}).get(request.form.get('year'))
                if not book or not plan:
                    raise ValueError('Save the plan and choose a configured workbook.')
                title, sheet = open_snowball_sheet(config['BUDGET_CREDENTIALS_FILE'], book, None,
                                                  write=action == 'publish')
                if action == 'preview':
                    data, digest, links = snapshot(db, sheet, records)
                    preview = dict(title=title, year=request.form['year'], url=sheet.url,
                                   digest=digest, slots=data['links'],
                                   adjustments=[(n,a[4]) for n,a in enumerate(data['grid'],1)
                                                if n>=26 and len(a)>4 and a[4] != ''])
                elif request.form.get('confirm') == 'yes':
                    publish(db, sheet, records, settings, result, request.form.get('digest'))
                    session['hybrid_message'] = 'Debt Snowball updated. The worksheet now follows the saved plan.'
                else:
                    raise ValueError('Confirm the reviewed worksheet update first.')
        if action and action != 'preview':
            session.pop('hybrid_token', None)
            return redirect(url_for('debts.hybrid'), code=303)
    except ValueError as invalid:
        error, status = str(invalid), 400
    except (GoogleAuthError, GSpreadException, RequestException, OSError, SQLAlchemyError) as exc:
        current_app.logger.error('Hybrid plan unavailable (%s)', type(exc).__name__)
        return 'Could not verify the plan or worksheet. Check the database and Sheets before retrying.', 503
    finally:
        engine.dispose()
    return render_template('hybrid.html', records=records, settings=settings, result=result,
        token=token, version=version, error=error, preview=preview, money=net_amount_text, apr=apr_text,
        message=session.pop('hybrid_message', None), saved=bool(plan)), status


@debts.route('/debts/snowball-sheet', methods=['GET', 'POST'])
def snowball_sheet():
    if current_app.config.get('SANDBOX_WORKSPACE'):
        abort(404)
    token = session.setdefault('snowball_sheet_token', secrets.token_urlsafe(32))
    action = request.form.get('action') if request.method == 'POST' else None
    if request.method == 'POST' and not secrets.compare_digest(token, request.form.get('token', '')):
        return 'Form expired. Reopen the Debt Snowball preview.', 400
    credentials = current_app.config.get('BUDGET_CREDENTIALS_FILE')
    workbook_id = current_app.config.get('DEBT_SNOWBALL_SPREADSHEET_ID')
    workbook_name = current_app.config.get('BUDGET_SPREADSHEET_NAME')
    year = request.args.get('year')
    if year is not None:
        workbook_id = current_app.config.get('BUDGET_WORKBOOK_IDS', {}).get(year)
        workbook_name = None
        if not workbook_id:
            return "That year's budget workbook is not configured for Debt Snowball.", 400
    preview, error, status = None, None, 200
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        if request.method == 'POST' and action not in ('link', 'unlink', 'update'):
            raise ValueError('Choose a Debt Snowball action.')
        if action == 'update' and request.form.get('confirm') != 'yes':
            raise ValueError('Check the confirmation box after reviewing the proposed worksheet updates.')
        if not credentials or not (workbook_id or workbook_name):
            raise ValueError('Configure Google credentials and the target workbook for Debt Snowball.')
        guard = worksheet_write_lock if action else nullcontext()
        with guard, session_scope(engine) as db:
            if action:
                # Serialize with debt balance corrections before checking the confirmed preview.
                db.execute(update(DebtAccount).values(name=DebtAccount.name))
            title, sheet = open_snowball_sheet(credentials, workbook_id, workbook_name, write=action == 'update')
            preview = snowball_preview(db, title, sheet)
            plan = db.get(HybridPlan, 1)
            if plan and set(json.loads(plan.settings)['order']) & {
                    slot['debt']['id'] for slot in preview['slots'] if slot['debt']}:
                preview['hybrid'] = True
                if action == 'update':
                    raise ValueError('Use the Hybrid payoff plan to update these linked debts and their formulas together.')
            if action and request.form.get('version') != preview['version']:
                raise ValueError('Debt facts, links, or worksheet cells changed. Review the refreshed preview.')
            if action == 'update':
                if preview['changes']:
                    sheet.batch_update(preview['changes'], raw=True)
                message = f"Updated {len(preview['changes'])} Debt Snowball cells."
            if action in ('link', 'unlink'):
                set_snowball_link(db, preview, action, request.form.get('debt_id'),
                                  request.form.get('slot', type=int))
                message = 'Link saved.' if action == 'link' else 'Link removed. Worksheet cells were left in place.'
        if action:
            session['snowball_sheet_message'] = message
            return redirect(url_for('debts.snowball_sheet', year=year), code=303)
    except ValueError as invalid:
        error, status = str(invalid), 400
    except (SpreadsheetNotFound, WorksheetNotFound):
        error = 'The configured workbook or its DEBT SNOWBALL tab was not found. Check the workbook setting and service-account access.'
        status = 503
    except (GoogleAuthError, GSpreadException, RequestException, OSError, SQLAlchemyError) as unavailable:
        current_app.logger.error('Debt Snowball unavailable (%s)', type(unavailable).__name__)
        error = 'Debt Snowball is unavailable. Check the database, credentials, and workbook access.'
        if action == 'update':
            error += ' Review the worksheet before retrying this update.'
        status = 503
    finally:
        engine.dispose()
    return render_template('debt_snowball_sheet.html', preview=preview, token=token,
                           message=session.pop('snowball_sheet_message', None), error=error), status


@debts.route('/debts/compare', methods=['GET', 'POST'])
def compare():
    selected_month = request.values.get('funding_month', '')
    funding_window, error, status = None, None, 200
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        with session_scope(engine) as db:
            records = list(db.scalars(select(DebtAccount).order_by(DebtAccount.name, DebtAccount.id)))
            balances = latest_debt_balances(db)
            links = {link.debt_id: link for link in db.scalars(select(DebtBillLink))}
            if selected_month:
                try:
                    selected_date = date.fromisoformat(selected_month + '-01')
                    funding_window = debt_funding_window(db, selected_date)
                except ValueError as invalid:
                    error, status = str(invalid), 400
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
    result = None
    if request.method == 'POST' and not error:
        try:
            if request.form.get('assumptions') != 'yes':
                raise ValueError('Confirm the approximate monthly calculation and scenario-only payments.')
            scenarios = [dict(id=debt.id, name=debt.name,
                balance_cents=parse_net_cents(values.get('balance_' + debt.id, '')),
                apr_units=parse_apr(values.get('apr_' + debt.id, '')),
                payment_cents=parse_net_cents(values.get('payment_' + debt.id, ''))) for debt in active]
            if funding_window:
                extra = parse_net_cents(values.get('forecast_extra', ''))
                if extra is None:
                    raise ValueError('Enter how much to put toward extra debt payments, including zero.')
                payments = [(item['id'], item['payment_cents']) for item in scenarios
                            if item['balance_cents'] and item['payment_cents'] is not None]
                available = forecast_extra_limit(funding_window, payments, links)
                funding_window['extra_limit'] = available
                if extra and (funding_window['gaps'] or extra > available):
                    raise ValueError(
                        'Review the bill funding gaps before choosing extra debt money.' if funding_window['gaps'] else
                        f'Choose up to ${net_amount_text(available)} after bill and regular debt payments.')
                result = compare_strategies(scenarios, first_month_extra_cents=extra)
            else:
                result = compare_strategies(scenarios, parse_net_cents(values.get('extra', '')))
            if request.form.get('format') == 'xlsx':
                return send_file(comparison_workbook(result, scenarios, selected_month), as_attachment=True,
                                 download_name='debt-strategy-comparison.xlsx',
                                 mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        except ValueError as invalid:
            error, status = str(invalid), 400
    if funding_window and request.method == 'GET':
        payments = [(debt.id, links[debt.id].baseline_cents if debt.id in links else debt.minimum_payment_cents)
                    for debt in active if not balances.get(debt.id) or balances[debt.id].amount_cents]
        if all(amount is not None for _, amount in payments):
            funding_window['extra_limit'] = forecast_extra_limit(funding_window, payments, links)
    return render_template('debt_comparison.html', debts=active, excluded=[d for d in records if d.status != 'active'],
        balances=balances, links=links, values=values, result=result, error=error,
        money=net_amount_text, apr_text=apr_text, selected_month=selected_month,
        funding_window=funding_window), status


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
            schedules = list(db.scalars(select(BillSchedule).where(BillSchedule.frequency == 'monthly')
                                        .order_by(BillSchedule.name)))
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
                    if request.form.get('action') == 'loan_terms':
                        if debt is None:
                            abort(400)
                        for field, value in loan_terms(request.form).items():
                            setattr(debt, field, value)
                        session.pop(key, None)
                        return redirect(url_for('debts.inventory', debt_id=debt.id), code=303)
                    if request.form.get('action') == 'payment_terms':
                        if debt is None:
                            abort(400)
                        db.execute(update(DebtAccount).where(DebtAccount.id == debt.id).values(name=DebtAccount.name))
                        fields = payment_terms(request.form)
                        if fields['biweekly_payment_cents'] is not None and db.scalar(
                            select(DebtBillLink.id).where(DebtBillLink.debt_id == debt.id)
                        ):
                            raise ValueError('This debt already uses a linked monthly bill for planning.')
                        for field, value in fields.items():
                            setattr(debt, field, value)
                        session.pop(key, None)
                        return redirect(url_for('debts.inventory', debt_id=debt.id), code=303)
                    if debt is None:
                        debt = create_debt(db, request.form, request_key=token)
                    amount = parse_net_cents(request.form.get('balance', ''))
                    mark_paid_off = bool(debt_id) and request.form.get('mark_paid_off') == 'yes'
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
                            expected_version=previous, check_version=bool(debt_id),
                            mark_paid_off=mark_paid_off)
                    if debt_id is None:
                        integrate_new_debt(db, debt, request.form, token)
                    destination = debt.id
                if debt_id is None:
                    session['new_debt'] = destination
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
            available_bills = list(db.scalars(select(BillSchedule).where(
                BillSchedule.frequency == 'monthly',
                ~BillSchedule.id.in_(select(DebtBillLink.bill_schedule_id))).order_by(BillSchedule.name))) if not debt else []
            history = debt_history(db, debt_id) if debt_id else []
            payments = cleared_debt_payments(db, debt_id) if debt_id else []
        return render_template('debts.html', available_bills=available_bills,
            newly_added=bool(debt_id and session.pop('new_debt', None) == debt_id), debt=debt, debts=records, balances=balances, history=history, payments=payments,
            kinds=DEBT_TYPES, token=token, error=error, values=request.form,
            today=date.today().isoformat(), money=net_amount_text, apr_text=apr_text), status
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Debt inventory unavailable (%s)', type(unavailable).__name__)
        return 'Debt inventory unavailable. Check migration/connection status after backing up your data.', 503
    finally:
        engine.dispose()


def integrate_new_debt(db, debt, form, token):
    bill = form.get('lab_bill')
    if bill:
        if debt.minimum_payment_cents is None:
            raise ValueError('A monthly Lab bill requires a monthly minimum.')
        if bill == 'new':
            if not debt.next_due_date:
                raise ValueError('Enter the first due date to create a monthly bill.')
            if db.scalar(select(BillSchedule.id).where(BillSchedule.name == debt.name)):
                raise ValueError('A schedule with this name exists. Review the existing bill before creating another.')
            charge = create_bill(db, debt.name, debt.minimum_payment_cents, debt.next_due_date)
            bill = enable_monthly_bill(db, charge, debt.minimum_payment_cents, confirmed=True).id
        save_debt_bill_link(db, debt.id, bill, debt.minimum_payment_cents, expected_revision=0,
                            request_key=token, note='Monthly minimum at debt creation', confirmed=True)
    db.flush()
    plan, settings, records, _ = load_plan(db, date.today())
    position = form.get('priority_position', '').strip()
    increase = form.get('increase_base', 'yes') == 'yes'
    if not plan and not position:
        return
    order = [d['id'] for d in records if d['id'] != debt.id]
    if position and (not position.isdecimal() or len(position)>6 or not 1 <= int(position) <= len(order)+1):
        raise ValueError('Choose an available payoff position or leave it blank for last.')
    order.insert(int(position)-1 if position else len(order), debt.id)
    settings['order'] = order
    # An initial plan already includes this debt in its calculated base.
    if plan and increase and debt.minimum_payment_cents is not None:
        settings['base'] += debt.minimum_payment_cents
    if not plan:
        plan = HybridPlan(id=1, revision=0)
        db.add(plan)
    plan.settings = json.dumps(settings)
    plan.revision += 1
