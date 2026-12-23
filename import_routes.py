"""Saved CSV review with explicit confirmation before balance effects."""
from datetime import date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
import re
import json
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import aliased

from account_models import PaymentAccount, AccountBalance
from account_repository import list_accounts, latest_balances
from category_rules import category_choices, load_rules
from bill_funding_lab import apply_csv_bill, csv_bill_choices, funding_plan
from database import create_database_engine, session_scope
from import_models import ImportBatch, ImportRow, ImportMovement, ImportEffect, RoundupRouting, StatementBalance
from import_models import DuplicatePattern
from import_repository import (save_import, evidence, review_row, manual_anchors, apply_row, save_pattern,
                               lock_reviews, skip_exact_duplicates, potential_duplicate_ids,
                               apply_selected, add_roundup_routing, cross_date_options,
                               reopen_review, reopenable_effects, can_correct_transfer)
from movement_review import MAX_BYTES, identify_file_account
from income_deposits import assign_deposit, is_income_candidate, match_deposit_payday, payday_choices, update_deposit_tags
from income_models import IncomeDeposit, IncomeSource
from income_repository import list_income_sources, net_amount_text
from statement_repository import balance_proposal, confirm_statement_balance, export_starts
from saved_import_sheets import TRANSFER_TRACKER, destination_categories, saved_sheet_lock, sheet_entries, write_saved_entries
from transaction_processor import CATEGORY_RULES
from upload_category_review import categorize_row

imports = Blueprint('imports', __name__, url_prefix='/imports')
SOFI_EXPORT = re.compile(
    r"^sofi[- ]*(checking|savings)[- •]*\d{4}[- ]"
    r"(\d{4}-\d{2}-\d{2}T\d{2}[_-]\d{2}[_-]\d{2})\.csv$",
    re.IGNORECASE,
)


@imports.before_request
def require_export_balance():
    """Cover resume links, deep links and submissions from already-open tabs."""
    if request.endpoint not in ('imports.batch', 'imports.row', 'imports.sheet_review'):
        return
    batch_id = request.view_args['batch_id']
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        with session_scope(engine) as db:
            if db.scalar(select(StatementBalance.id).where(StatementBalance.batch_id == batch_id)):
                return
            pending = select(ImportRow.id).where(ImportRow.batch_id == batch_id,
                ImportRow.bank_posted.is_(True), ImportRow.state == 'pending')
            if request.endpoint == 'imports.row':
                pending = pending.where(ImportRow.id == request.view_args['row_id'])
            if db.scalar(pending.limit(1)):
                return redirect(url_for('imports.statement_balance', batch_id=batch_id), code=303)
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


def group_saved_imports(batches, pending):
    exports = {}
    for batch in batches:
        match = SOFI_EXPORT.fullmatch(batch.filename)
        if match:
            try:
                clock = match[2][11:].replace("_", ":").replace("-", ":")
                exported = datetime.fromisoformat(f"{match[2][:10]}T{clock}")
            except ValueError:
                continue
            exports[batch.id] = (match[1].lower(), exported)

    partners = {}
    for batch in batches:
        if batch.id not in exports:
            continue
        kind, stamp = exports[batch.id]
        partners[batch.id] = [
            other for other in batches if other.id in exports and other.account_id != batch.account_id
            and exports[other.id][0] != kind
            and abs(exports[other.id][1] - stamp) <= timedelta(minutes=5)
        ]

    active, reviewed, grouped = [], [], set()
    for batch in batches:
        if batch.id in grouped:
            continue
        members = [batch]
        matches = partners.get(batch.id, [])
        if len(matches) == 1 and len(partners[matches[0].id]) == 1:
            members.append(matches[0])
        grouped.update(member.id for member in members)
        stamp = max(exports[member.id][1] for member in members) if len(members) == 2 else None
        group = {"members": members, "exported": stamp}
        (active if any(pending.get(member.id, 0) for member in members) else reviewed).append(group)
    return active, reviewed


def duplicate_comparison(view, original, saved, names):
    item = view['item']
    account = view['file_account']
    fields = [
        ('Date', item['date'], original['date']),
        ('Description', item['description'], original['description']),
        ('Type', item['type'], original['type']),
        ('Signed amount', item['amount'], original['amount']),
        ('Reported balance', item['reported_balance'], original['reported_balance']),
        ('File account', account.id, account.id),  # Candidates are scoped to this account.
    ]
    if view['transfer'] or (saved and saved.kind == 'transfer'):
        for side in ('source', 'destination'):
            current = view[side] if view['transfer'] else None
            previous = getattr(saved, side + '_id', None)
            fields.append((side.title(), current.id if current else None, previous))

    return comparison_rows(fields, names)


def transfer_comparison(view, transfer, names):
    item = view['item']
    account = view['file_account']
    incoming = item['amount'] > 0
    other = (view['source'] if incoming else view['destination']) if view['transfer'] else None
    source, destination = (other, account) if incoming else (account, other)
    recorded_date = getattr(transfer, 'transfer_date', None) or transfer.movement_date
    return comparison_rows([
        ('Date', item['date'], recorded_date),
        ('Signed amount', item['amount'], transfer.amount_cents if incoming else -transfer.amount_cents),
        ('Source', source.id if source else None, transfer.source_id),
        ('Destination', destination.id if destination else None, transfer.destination_id),
    ], names)


def comparison_rows(fields, names):
    rows = []
    for label, left, right in fields:
        if label in ('File account', 'Source', 'Destination'):
            display = names.get
        elif label in ('Signed amount', 'Reported balance'):
            display = money
        else:
            display = str
        unknown = left in (None, '') or right in (None, '')
        result = 'Unknown' if unknown else ('Match' if left == right else 'Different')
        rows.append((label, display(left) if left is not None else None,
                     display(right) if right is not None else None, result))
    return rows


def money(value):
    if value is None:
        return 'Invalid / missing'
    return ('-' if value < 0 else '') + '$' + net_amount_text(abs(value))


def form_token():
    return session.setdefault('saved_import_token', secrets.token_urlsafe(32))


def valid_token(token):
    return secrets.compare_digest(token, request.form.get('token', ''))


def statement_includes_file_row(db, row, view, anchors):
    anchor = anchors.get(view['file_account'].id)
    day = view['item']['date']
    if not row.bank_posted or not day or not anchor or day > anchor.balance_date:
        return False
    statement = db.scalar(select(StatementBalance).where(StatementBalance.batch_id == row.batch_id))
    return bool(statement and (day < anchor.balance_date or anchor.id == statement.after_balance_id))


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
            pending = dict(db.execute(select(ImportRow.batch_id, func.count())
                           .where(ImportRow.batch_id.in_([batch.id for batch in batches]),
                                  ImportRow.bank_posted.is_(True), ImportRow.state == 'pending')
                           .group_by(ImportRow.batch_id)).all())
            active, reviewed = group_saved_imports(batches, pending)
            starts = export_starts(db)
            confirmed = set(db.scalars(select(StatementBalance.batch_id).where(
                StatementBalance.batch_id.in_(pending.keys()))))
        return render_template('imports.html',accounts=accounts,names=names,active=active,reviewed=reviewed,pending=pending,
                               error=error,token=token,values=request.form,confirmed=confirmed,
                               starts=starts,today=date.today()),status
    except SQLAlchemyError as error:
        return unavailable(error)
    finally:
        engine.dispose()


@imports.route('/patterns', methods=['GET', 'POST'])
def patterns():
    token = form_token()
    if request.method == 'POST' and not valid_token(token):
        return 'Form expired. Reopen learned patterns.', 400
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    try:
        with session_scope(engine) as db:
            if request.method == 'POST':
                lock_reviews(db)
                pattern = db.get(DuplicatePattern, request.form.get('pattern_id', ''))
                if not pattern or request.form.get('revision') != sha256(pattern.pair.encode()).hexdigest():
                    return 'Pattern changed. Refresh before editing.', 409
                action = request.form.get('action')
                if action == 'remove':
                    db.delete(pattern)
                elif action == 'edit':
                    sides = [{field: request.form.get(field + suffix, '').strip()
                              for field in ('description', 'type')} for suffix in ('0', '1')]
                    save_pattern(db, pattern.account_id, *sides, existing=pattern)
                else:
                    abort(400)
                session.pop('saved_import_token', None)
                return redirect(url_for('imports.patterns'), code=303)
            entries = [(p.id, name, json.loads(p.pair), sha256(p.pair.encode()).hexdigest())
                       for p, name in db.execute(select(DuplicatePattern, PaymentAccount.name)
                           .join(PaymentAccount).order_by(PaymentAccount.name, DuplicatePattern.pair))]
        return render_template('duplicate_patterns.html', entries=entries, token=token)
    except ValueError as error:
        return str(error), 400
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
    rechecked = None
    try:
        if request.method == 'POST':
            try:
                with session_scope(engine) as db:
                    saved = db.get(ImportBatch,batch_id)
                    if saved is None:
                        abort(404)
                    try:
                        ids = [int(value) for value in request.form.getlist('row_ids')]
                    except ValueError:
                        raise ValueError('Select valid rows from this import.') from None
                    if request.form.get('recheck_duplicates') == 'yes':
                        lock_reviews(db)
                        rechecked = skip_exact_duplicates(db, saved)
                    else:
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
            potential = potential_duplicate_ids(db, saved, rows)
            entries=[dict(row=row, item=evidence(row), potential=row.id in potential) for row in rows]
            statement_confirmed = db.scalar(select(StatementBalance.id).where(
                StatementBalance.batch_id == batch_id)) is not None
            original_row = aliased(ImportRow)
            duplicates = db.execute(select(ImportRow, original_row)
                .join(original_row, original_row.id == ImportRow.duplicate_of_id)
                .where(ImportRow.batch_id == batch_id).order_by(ImportRow.row_number))
            skipped = [(row, evidence(row), original, json.loads(row.decision_json).get('pattern_id')) for row, original in duplicates
                       if json.loads(row.decision_json or '{}').get('automatic')]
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
        return render_template('import_batch.html',statement_confirmed=statement_confirmed,saved=saved,source=source,entries=entries,total=total,pending=pending,skipped=skipped,
            ready_count=len(ready_ids), posted_count=len(complete), ready_ids=ready_ids, rechecked=rechecked,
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
            applied_id = None
            def preview_page(page):
                with session_scope(engine) as db:
                    saved = db.get(ImportBatch, batch_id)
                    if saved is None:
                        abort(404)
                    ready, complete, pending = sheet_entries(db, saved, config, rules)
                    if focus_row is not None and request.method == 'GET':
                        page = next((i // 50 + 1 for i, entry in enumerate(ready)
                                     if entry['row'].id == focus_row), page)
                    start = (page - 1) * 50
                    entries = ready[start:start + 50]
                    lab = None
                    for entry in entries:
                        if entry['can_apply_bill']:
                            if lab is None:
                                lab = funding_plan(db, 'current', '')
                            entry['bills'] = csv_bill_choices(db, lab, db.get(ImportMovement, entry['row'].movement_id))
                    version = sha256(repr([
                        (entry['row'].id, entry['destination'], entry['transaction'], entry['receipt'] is not None,
                         entry['paid_bill'], tuple(account.name for account in entry['transfer_accounts'] or ()))
                        for entry in entries
                    ]).encode()).hexdigest()
                    return saved, ready, complete, pending, page, start, entries, lab, version

            try:
                saved, ready, complete, pending, page, start, entries, lab, version = preview_page(page)
            except ValueError as invalid:
                return current_app.response_class(str(invalid), status=400, mimetype="text/plain")
            if request.method == 'POST' and 'apply_bill' in request.form:
                try:
                    target = next((e for e in entries if str(e['row'].id) == request.form['apply_bill']), None)
                    if not target or request.form.get('version') != version:
                        raise ValueError('Refresh the CSV review before applying this bill.')
                    with session_scope(engine) as db:
                        target = dict(target, row=db.get(ImportRow, target['row'].id))
                        name = apply_csv_bill(db, target, request.form)
                    applied_id = target['row'].id
                    session['saved_sheet_message'] = f'{name} cleared in Bill Pay Lab. Review the Budget Name before posting.'
                    saved, ready, complete, pending, page, start, entries, lab, version = preview_page(page)
                except ValueError as invalid:
                    error, status = str(invalid), 400
            elif request.method == 'POST':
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
            if row_id == applied_id:
                selected = entry["transaction"]["budget_name"]
            key = selected.strip().casefold()
            entry.update(sheet_choices=sorted(names.values(), key=str.casefold),
                         app_choices=sorted(other.values(), key=str.casefold),
                         category_pick=names.get(key, other.get(key, '')), category_text=selected)
        return render_template('saved_import_sheets.html', saved=saved, entries=entries, complete=complete, lab_version=lab and lab["version"],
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
                        historical=request.form.get('historical') == 'yes',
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
            cross_date_id = None
            if action.startswith('cross_date:'):
                action, cross_date_id = action.split(':', 1)
            try:
                with session_scope(engine) as db:
                    saved_row=db.get(ImportRow,row_id)
                    if saved_row is None or saved_row.batch_id!=batch_id:
                        abort(404)
                    if action == 'reopen':
                        reopen_review(db, saved_row, confirmed=request.form.get('confirm_reopen') == 'yes')
                    elif action == 'assign_income':
                        assign_deposit(db, saved_row, request.form.get('income_source_id'),
                            reimbursement=request.form.get('reimbursement') == 'yes',
                            one_time=request.form.get('one_time') == 'yes',
                            label=request.form.get('one_time_label', '') or review_row(db, saved_row)['item']['description'][:200])
                    elif action == 'update_income_tags':
                        update_deposit_tags(db, saved_row, reimbursement=request.form.get('reimbursement') == 'yes',
                            one_time=request.form.get('one_time') == 'yes')
                    elif action == 'match_payday':
                        if request.form.get('confirm_payday') != 'yes':
                            raise ValueError('Confirm the selected paycheck match.')
                        match_deposit_payday(db, saved_row, request.form.get('payday_id'),
                                           request.form.get('previous_payday', ''))
                    elif action != 'resolve':
                        target=cross_date_id or request.form.get({'manual':'manual_id','movement':'movement_id',
                            'duplicate':'duplicate_id'}.get(action,''))
                        statement_only = request.form.get("statement_only") == "yes"
                        if statement_only:
                            checked = review_row(db, saved_row, counterpart, request.form.get('classification','auto'))
                            if checked['transfer'] or not statement_includes_file_row(db, saved_row, checked, manual_anchors(db)):
                                raise ValueError("Refresh the movement and review the affected balances.")
                        choices={key.removeprefix('same_day_'):value for key,value in request.form.items() if key.startswith('same_day_')}
                        apply_row(db,row_id,action=action,target_id=target,counterparty_id=counterpart,
                            remember_pattern=request.form.get('remember_pattern') == 'yes',
                            same_day=choices,expected_versions=versions(),distinct=request.form.get('distinct')=='yes',
                            protected_ack=request.form.get('protected_ack')=='yes',confirmed=statement_only or request.form.get('confirm_apply')=='yes',
                            classification=request.form.get('classification','auto'),external_confirm=request.form.get('external_confirm')=='yes')
                if action != 'resolve':
                    session.pop('saved_import_token',None)
                    if request.form.get('next') == 'sheets' and action in ('new', 'manual', 'movement', 'duplicate', 'cross_date'):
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
            in_statement = statement_includes_file_row(db, saved_row, view, anchors)
            effects=list(db.scalars(select(ImportEffect).where(ImportEffect.movement_id==saved_row.movement_id))) if saved_row.movement_id else []
            movement=db.get(ImportMovement,saved_row.movement_id) if saved_row.movement_id else None
            income_candidate = is_income_candidate(saved_row, movement)
            assignment = db.get(IncomeDeposit, movement.id) if income_candidate else None
            income_source = db.get(IncomeSource, assignment.income_source_id) if assignment and assignment.income_source_id else None
            income_sources = list_income_sources(db) if income_candidate and assignment is None else []
            paydays, suggested = (payday_choices(db, assignment, movement)
                                  if assignment and not (assignment.reimbursement or assignment.one_time) else ([], None))
            nearby = cross_date_options(db, view) if saved_row.state == 'pending' else []
            names = {a.id:a.name for a in view['accounts']}
            originals = {r.id:evidence(r) for r in view['duplicates']}
            comparisons = {
                r.id: duplicate_comparison(view, originals[r.id], db.get(ImportMovement, r.movement_id), names)
                for r in view['duplicates'] if saved_row.state == 'pending'
            }
            can_reopen = bool(reopenable_effects(db, saved_row, movement))
            can_correct = can_correct_transfer(db, saved_row, movement)
            other = None
            covered = False
            if can_correct and counterpart and view['classification'] == 'transfer':
                from statement_repository import covered_by_statement
                other = view['source'] if view['item']['amount'] > 0 else view['destination']
                if other and other.id == view['file_account'].id:
                    other = None
                anchor = anchors.get(other.id) if other else None
                if anchor:
                    day = view['item']['date']
                    covered = day < anchor.balance_date or (day == anchor.balance_date and
                        covered_by_statement(db, other.id, anchor.id, saved_row, view))
        values=request.form.to_dict()
        values.pop('confirm_apply',None)
        values.pop('protected_ack',None)
        values.pop('distinct',None)
        values.pop('external_confirm',None)
        return render_template('import_row.html',view=view,in_statement=in_statement,balances=balances,anchors=anchors,effects=effects,
            movement=movement,names=names,comparisons=comparisons,duplicate_evidence=originals,
            transfer_comparison=transfer_comparison,can_correct=can_correct,other=other,covered=covered,
            token=token,values=values,error=error,money=money,income_candidate=income_candidate,
            income_source=income_source,income_sources=income_sources,assignment=assignment,
            paydays=paydays,suggested=suggested,nearby=nearby,can_reopen=can_reopen),status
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
