"""Saved CSV review with explicit confirmation before balance effects."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from account_models import PaymentAccount, AccountBalance
from account_repository import list_accounts, latest_balances
from category_rules import category_choices, load_rules
from database import create_database_engine, session_scope
from import_models import ImportBatch, ImportRow, ImportMovement, ImportEffect, RoundupRouting
from import_repository import (save_import, evidence, review_row, manual_anchors, apply_row,
                               apply_selected, add_roundup_routing)
from movement_review import MAX_BYTES, identify_file_account
from income_deposits import assign_deposit, is_income_candidate, match_deposit_payday, payday_choices, update_deposit_tags
from income_models import IncomeDeposit, IncomeSource
from income_repository import list_income_sources, net_amount_text
from statement_repository import balance_proposal, confirm_statement_balance
from saved_import_sheets import TRANSFER_TRACKER, destination_categories, saved_sheet_lock, sheet_entries, write_saved_entries
from transaction_processor import CATEGORY_RULES
from upload_category_review import categorize_row

imports = Blueprint('imports', __name__, url_prefix='/imports')


def money(value):
    if value is None:
        return 'Invalid / missing'
    return ('-' if value < 0 else '') + '$' + net_amount_text(abs(value))


def form_token():
    return session.setdefault('saved_import_token', secrets.token_urlsafe(32))


def valid_token(token):
    return secrets.compare_digest(token, request.form.get('token', ''))


def versions():
    try:
        return {key.removeprefix('balance_'):int(value) for key,value in request.form.items()
                if key.startswith('balance_') and value}
    except ValueError:
        raise ValueError('Reopen the review to refresh recorded balances.') from None


def unavailable(error):
    current_app.logger.error('Saved import database unavailable (%s)', type(error).__name__)
    return 'Saved import database unavailable. Check the connection and migration status after backing up your data.', 503


@imports.route('/saved', methods=['GET','POST'])
def index():
    token = form_token()
    if request.method == 'POST' and not valid_token(token):
        return 'Form expired. Reopen saved imports.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status = None, 200
    try:
        if request.method == 'POST':
            try:
                with session_scope(engine) as db:
                    uploaded = request.files.get('file')
                    if uploaded is None or not uploaded.filename or Path(uploaded.filename).suffix.casefold() != '.csv':
                        raise ValueError('Choose a CSV export to save for review.')
                    accounts = list_accounts(db)
                    selected_id = request.form.get('file_account_id','')
                    account = next((a for a in accounts if a.id == selected_id),None) if selected_id else identify_file_account(uploaded.filename,accounts)
                    if account is None:
                        raise ValueError("Select the file's saved account and choose the CSV again; filename identity is uncertain.")
                    if request.form.get('confirm_save') != 'yes':
                        raise ValueError('Confirm saving this statement evidence locally for later review.')
                    contents = uploaded.stream.read(MAX_BYTES+1)
                    if current_app.config.get("SHEETS_TEST_WORKBOOK"):
                        workspace = current_app.config["SANDBOX_WORKSPACE"]
                        exports = (workspace.demo_export(stage, tagged=True) for stage in ("pending", "posted"))
                        if account.name != "Demo Checking" or not any(
                                export is not None and contents == export.encode("utf-8") for export in exports):
                            raise ValueError("Upload a demo CSV downloaded from this Sheets test workspace.")
                    batch, created = save_import(db,account,uploaded.filename,contents)
                    batch_id = batch.id
                session.pop('saved_import_token',None)
                return redirect(url_for('imports.statement_balance',batch_id=batch_id),code=303)
            except ValueError as invalid:
                error,status = str(invalid),400
        with session_scope(engine) as db:
            accounts = list_accounts(db)
            batches = list(db.scalars(select(ImportBatch).order_by(ImportBatch.created_at.desc()).limit(100)))
            names = {a.id:a.name for a in accounts}
        return render_template('imports.html',accounts=accounts,batches=batches,names=names,
                               error=error,token=token,values=request.form),status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/saved/<batch_id>',methods=['GET','POST'])
def batch(batch_id):
    token = form_token()
    if request.method == 'POST' and not valid_token(token):
        return 'Form expired. Reopen this saved import.',400
    try:
        page = int(request.args.get('page','1'))
        if page < 1:
            raise ValueError
    except ValueError:
        return 'Choose a valid review page.',400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error,status,results = None,200,[]
    try:
        if request.method == 'POST':
            try:
                with session_scope(engine) as db:
                    if db.get(ImportBatch,batch_id) is None:
                        abort(404)
                    try:
                        ids = [int(value) for value in request.form.getlist('row_ids')]
                    except ValueError:
                        raise ValueError('Select valid rows from this import.') from None
                    results = apply_selected(db,batch_id,ids,versions(),
                        confirmed=request.form.get('confirm_apply')=='yes', protected_ack=request.form.get('protected_ack')=='yes')
                session.pop('saved_import_token',None)
                token = form_token()
            except ValueError as invalid:
                error,status = str(invalid),400
        with session_scope(engine) as db:
            saved = db.get(ImportBatch,batch_id)
            if saved is None:
                abort(404)
            focus_row = request.args.get('focus_row', type=int)
            focused = db.get(ImportRow, focus_row) if focus_row is not None else None
            if focused and focused.batch_id == batch_id:
                earlier = db.scalar(select(func.count()).select_from(ImportRow).where(
                    ImportRow.batch_id == batch_id, ImportRow.row_number < focused.row_number))
                page = earlier // 50 + 1
            accounts=list_accounts(db)
            source=db.get(PaymentAccount,saved.account_id)
            rows=list(db.scalars(select(ImportRow).where(ImportRow.batch_id==batch_id)
                      .order_by(ImportRow.row_number).offset((page-1)*50).limit(50)))
            entries=[dict(row=row,item=evidence(row)) for row in rows]
            total=db.scalar(select(func.count()).select_from(ImportRow).where(ImportRow.batch_id==batch_id))
            pending=db.scalar(select(func.count()).select_from(ImportRow).where(
                ImportRow.batch_id==batch_id, ImportRow.state=='pending', ImportRow.bank_posted.is_(True)))
            try:
                ready, complete, _ = sheet_entries(db, saved, current_app.config, ())
            except ValueError as invalid:
                sheet_status_error = str(invalid)
                ready, complete = [], []
            else:
                sheet_status_error = None
            ready_ids = {entry['row'].id for entry in ready if entry['destination']}
            complete_numbers = {number for number, _ in complete}
            balances=latest_balances(db)
        return render_template('import_batch.html',saved=saved,source=source,entries=entries,total=total,pending=pending,
            ready_count=len(ready_ids), posted_count=len(complete), ready_ids=ready_ids,
            complete_numbers=complete_numbers, sheet_status_error=sheet_status_error, focus_row=focus_row,
            page=page,balances=balances,accounts=accounts,token=token,error=error,results=results,money=money),status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/saved/<batch_id>/sheets', methods=['GET', 'POST'])
def sheet_review(batch_id):
    token = form_token()
    if request.method == 'POST' and not valid_token(token):
        abort(400)
    page = request.args.get('page', 1, type=int)
    focus_row = request.args.get('focus_row', type=int)
    if page < 1:
        abort(400)
    config = current_app.config
    database_url = config.get('DATABASE_URL')
    engine = create_database_engine(database_url)
    error, status = None, 200
    try:
        with saved_sheet_lock:
            rules = load_rules(database_url)
            try:
                with session_scope(engine) as db:
                    saved = db.get(ImportBatch, batch_id)
                    if saved is None:
                        abort(404)
                    ready, complete, pending = sheet_entries(db, saved, config, rules)
            except ValueError as invalid:
                return render_template('saved_import_sheets.html', saved=saved, error=str(invalid)), 400
            if focus_row is not None and request.method == 'GET':
                page = next((i // 50 + 1 for i, entry in enumerate(ready) if entry['row'].id == focus_row), page)
            start = (page - 1) * 50
            entries = ready[start:start + 50]
            version = sha256(repr([
                (entry['row'].id, entry['destination'], entry['transaction'], entry['receipt'] is not None,
                 tuple(account.name for account in entry['transfer_accounts'] or ()))
                for entry in entries
            ]).encode()).hexdigest()
            if request.method == 'POST':
                try:
                    if request.form.get('confirm') != 'yes' or request.form.get('version') != version:
                        raise ValueError('Confirm the current Sheets preview before posting.')
                    selected = set(request.form.getlist('rows'))
                    eligible = {str(entry['row'].id): entry for entry in entries if entry['destination']}
                    if not selected:
                        raise ValueError('Check the Post box beside each row you want to send to Sheets.')
                    if not selected <= eligible.keys():
                        raise ValueError('Select reviewed rows with a valid Sheets destination.')
                    chosen = [entry for key, entry in eligible.items() if key in selected]
                    learned, categories = {}, {}
                    category_values = request.form.to_dict()
                    for entry in chosen:
                        if entry['transfer_accounts']:
                            entry['transaction']['budget_name'] = TRANSFER_TRACKER
                        elif entry['receipt'] is None:
                            row_id = entry['row'].id
                            picked = category_values.get(f'existing_category_{row_id}')
                            if picked:
                                category_values[f'category_{row_id}'] = picked
                            categorize_row(entry['transaction'], row_id, category_values, learned, categories)
                    existing = {rule.prefix: rule.category for rule in rules}
                    if any(prefix in existing and existing[prefix] != name for prefix, name in learned.items()):
                        raise ValueError('A remembered prefix already has a different category. Adjust it or use a one-time choice.')
                    added, duplicates = write_saved_entries(engine, config, chosen, learned, categories)
                    session['saved_sheet_message'] = f'Posted {added}. Already in Sheets: {duplicates}.'
                    return redirect(url_for('imports.sheet_review', batch_id=batch_id, focus_row=focus_row), code=303)
                except ValueError as invalid:
                    error, status = str(invalid), 400
                except Exception as unavailable_error:
                    current_app.logger.warning('Saved CSV Sheets post could not be confirmed (%s)', type(unavailable_error).__name__)
                    error, status = 'The Sheets result could not be confirmed. Reopen this review and retry to check for existing rows.', 503
        local_choices = sorted(category_choices(database_url), key=str.casefold)
        choices = local_choices + sorted(
            {name for _, name in CATEGORY_RULES} | {'Apple Music', 'iCloud +', 'MISC'} | {rule.category for rule in rules},
            key=str.casefold)
        sheet_choices = {}
        categories_unavailable = False
        for destination in dict.fromkeys(entry['destination'] for entry in entries
                                         if entry['destination'] and not entry['transfer_accounts']):
            try:
                sheet_choices[destination] = destination_categories(config, destination)
            except Exception as category_error:
                current_app.logger.warning('Could not read worksheet Budget Names (%s)', type(category_error).__name__)
                categories_unavailable = True
        for entry in entries:
            row_id = entry['row'].id
            names = {}
            for label in sheet_choices.get(entry['destination'], []):
                names.setdefault(label.strip().casefold(), label)
            other = {}
            for label in choices:
                key = label.strip().casefold()
                if key not in names:
                    other.setdefault(key, label)
            selected = request.form.get(f'existing_category_{row_id}', '') or request.form.get(
                f'category_{row_id}', entry['transaction']['budget_name'])
            key = selected.strip().casefold()
            entry.update(sheet_choices=sorted(names.values(), key=str.casefold),
                         app_choices=sorted(other.values(), key=str.casefold),
                         category_pick=names.get(key, other.get(key, '')), category_text=selected)
        return render_template('saved_import_sheets.html', saved=saved, entries=entries, complete=complete,
            pending=pending, categories_unavailable=categories_unavailable, token=token, version=version, page=page,
            ready_count=sum(entry['destination'] is not None for entry in ready), posted_count=len(complete),
            focus_row=focus_row,
            has_next=start + 50 < len(ready), error=error, values=request.form, money=net_amount_text,
            message=session.pop('saved_sheet_message', None)), status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/saved/<batch_id>/balance', methods=['GET', 'POST'])
def statement_balance(batch_id):
    token = form_token()
    if request.method == 'POST' and not valid_token(token):
        return 'Form expired. Reopen the export balance review.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status = None, 200
    try:
        with session_scope(engine) as db:
            if db.get(ImportBatch, batch_id) is None:
                abort(404)
        if request.method == 'POST':
            try:
                try:
                    selected = int(request.form.get('row_id', ''))
                    previous = int(request.form['previous']) if request.form.get('previous') else None
                except ValueError:
                    raise ValueError('Choose a reported balance and refresh this review if needed.') from None
                with session_scope(engine) as db:
                    confirm_statement_balance(db, batch_id, selected, previous,
                        confirmed=request.form.get('confirm') == 'yes',
                        latest_confirmed=request.form.get('latest_confirmed') == 'yes',
                        protected_ack=request.form.get('protected_ack') == 'yes')
                session.pop('saved_import_token', None)
                return redirect(url_for('imports.batch', batch_id=batch_id), code=303)
            except ValueError as invalid:
                error, status = str(invalid), 400
        with session_scope(engine) as db:
            proposal = balance_proposal(db, batch_id)
        return render_template('statement_balance.html', proposal=proposal,
                               token=token, error=error, money=money), status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/saved/<batch_id>/rows/<int:row_id>',methods=['GET','POST'])
def row(batch_id,row_id):
    token=form_token()
    if request.method=='POST' and not valid_token(token):
        return 'Form expired. Reopen this movement review.',400
    engine=create_database_engine(current_app.config.get('DATABASE_URL'))
    error,status=None,200
    counterpart=request.form.get('counterparty_id') or None
    try:
        if request.method=='POST':
            action='resolve' if request.form.get('resolve')=='yes' else request.form.get('action','new')
            try:
                with session_scope(engine) as db:
                    saved_row=db.get(ImportRow,row_id)
                    if saved_row is None or saved_row.batch_id!=batch_id:
                        abort(404)
                    if action == 'assign_income':
                        assign_deposit(db, saved_row, request.form.get('income_source_id'),
                            reimbursement=request.form.get('reimbursement') == 'yes',
                            one_time=request.form.get('one_time') == 'yes')
                    elif action == 'update_income_tags':
                        update_deposit_tags(db, saved_row, reimbursement=request.form.get('reimbursement') == 'yes',
                            one_time=request.form.get('one_time') == 'yes')
                    elif action == 'match_payday':
                        if request.form.get('confirm_payday') != 'yes':
                            raise ValueError('Confirm the selected paycheck match.')
                        match_deposit_payday(db, saved_row, request.form.get('payday_id'),
                                           request.form.get('previous_payday', ''))
                    elif action != 'resolve':
                        target=request.form.get({'manual':'manual_id','movement':'movement_id','duplicate':'duplicate_id'}.get(action,''))
                        choices={key.removeprefix('same_day_'):value for key,value in request.form.items() if key.startswith('same_day_')}
                        apply_row(db,row_id,action=action,target_id=target,counterparty_id=counterpart,
                            same_day=choices,expected_versions=versions(),distinct=request.form.get('distinct')=='yes',
                            protected_ack=request.form.get('protected_ack')=='yes',confirmed=request.form.get('confirm_apply')=='yes',
                            classification=request.form.get('classification','auto'),external_confirm=request.form.get('external_confirm')=='yes')
                if action != 'resolve':
                    session.pop('saved_import_token',None)
                    if request.form.get('next') == 'sheets' and action in ('new', 'manual', 'movement', 'duplicate'):
                        return redirect(url_for('imports.sheet_review', batch_id=batch_id, focus_row=row_id), code=303)
                    return redirect(url_for('imports.row',batch_id=batch_id,row_id=row_id),code=303)
            except ValueError as invalid:
                error,status=str(invalid),400
            except IntegrityError:
                if action not in ('assign_income', 'match_payday'):
                    raise
                error,status='The income assignment conflicted with a saved change. Review the deposit.',409
        with session_scope(engine) as db:
            saved_row=db.get(ImportRow,row_id)
            if saved_row is None or saved_row.batch_id!=batch_id:
                abort(404)
            try:
                view=review_row(db,saved_row,counterpart,request.form.get('classification','auto'))
            except ValueError as invalid:
                error,status=str(invalid),400
                view=review_row(db,saved_row)
            balances,anchors=latest_balances(db),manual_anchors(db)
            effects=list(db.scalars(select(ImportEffect).where(ImportEffect.movement_id==saved_row.movement_id))) if saved_row.movement_id else []
            movement=db.get(ImportMovement,saved_row.movement_id) if saved_row.movement_id else None
            income_candidate = is_income_candidate(saved_row, movement)
            assignment = db.get(IncomeDeposit, movement.id) if income_candidate else None
            income_source = db.get(IncomeSource, assignment.income_source_id) if assignment else None
            income_sources = list_income_sources(db) if income_candidate and assignment is None else []
            paydays, suggested = (payday_choices(db, assignment, movement)
                                  if assignment and not (assignment.reimbursement or assignment.one_time) else ([], None))
        values=request.form.to_dict()
        values.pop('confirm_apply',None)
        values.pop('protected_ack',None)
        values.pop('distinct',None)
        values.pop('external_confirm',None)
        return render_template('import_row.html',view=view,balances=balances,anchors=anchors,effects=effects,
            movement=movement,names={a.id:a.name for a in view['accounts']},
            duplicate_labels={r.id:evidence(r)['description'] for r in view['duplicates']},
            token=token,values=values,error=error,money=money,income_candidate=income_candidate,
            income_source=income_source,income_sources=income_sources,assignment=assignment,
            paydays=paydays,suggested=suggested),status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/roundups',methods=['GET','POST'])
def roundups():
    token=form_token()
    if request.method=='POST' and not valid_token(token):
        return 'Form expired. Reopen roundup routing.',400
    engine=create_database_engine(current_app.config.get('DATABASE_URL'))
    error,status=None,200
    try:
        if request.method=='POST':
            try:
                try:
                    effective=date.fromisoformat(request.form.get('effective_date',''))
                except ValueError:
                    raise ValueError('Choose a valid effective date.') from None
                with session_scope(engine) as db:
                    add_roundup_routing(db,request.form.get('account_id'),effective,
                                       confirmed=request.form.get('confirm')=='yes')
                session.pop('saved_import_token',None)
                return redirect(url_for('imports.roundups'),code=303)
            except ValueError as invalid:
                error,status=str(invalid),400
        with session_scope(engine) as db:
            accounts=list_accounts(db)
            rules=list(db.scalars(select(RoundupRouting).order_by(RoundupRouting.effective_date.desc())))
            names={a.id:a.name for a in accounts}
        return render_template('roundup_routing.html',vaults=[a for a in accounts if a.kind=='vault'],
            rules=rules,names=names,error=error,token=token,values=request.form),status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()
