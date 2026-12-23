"""Saved statement reviews; each confirmed movement changes each account at most once."""
from collections import defaultdict
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path

from sqlalchemy import select, update, union, or_

from account_models import AccountBalance, AccountTransfer, PaymentAccount
from account_repository import latest_balances, record_balance
from import_models import (DuplicatePattern, ImportBatch, ImportRow, ImportMovement, ImportEffect, ImportReviewReopen,
                           RoundupRouting, SavedImportSheetPost, utc_now)
from bill_funding_models import BillClearanceUndo, SentBillPayment
from income_models import IncomeDeposit
from movement_review import read_movement_csv, build_movement_preview, MAX_CENTS


def lock_reviews(db):
    # Serialize local SQLite writers before checking snapshots/row outcomes.
    db.execute(update(PaymentAccount).values(name=PaymentAccount.name))
    db.expire_all()


def evidence(row):
    item = json.loads(row.evidence_json)
    if item['date']:
        item['date'] = date.fromisoformat(item['date'])
    if item.get('posted_date'):
        item['posted_date'] = date.fromisoformat(item['posted_date'])
    return item


def save_import(db, account, filename, content):
    parsed = read_movement_csv(content)
    digest = sha256(content).hexdigest()
    lock_reviews(db)
    existing = db.scalar(select(ImportBatch).where(ImportBatch.account_id == account.id, ImportBatch.file_digest == digest))
    if existing:
        skip_exact_duplicates(db, existing)
        return existing, False
    batch = ImportBatch(account_id=account.id, filename=Path(filename).name[:255], file_digest=digest)
    db.add(batch)
    db.flush()
    for item in parsed:
        signature = [account.id, item['date'].isoformat() if item['date'] else item['raw_date'],
                     item['description'].casefold(), item['type'].casefold(),
                     item['amount'] if item['amount'] is not None else item['raw_amount']]
        fingerprint = sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()
        item['date'] = item['date'].isoformat() if item['date'] else None
        item['posted_date'] = item['posted_date'].isoformat() if item.get('posted_date') else None
        db.add(ImportRow(batch_id=batch.id, row_number=item['row_number'], fingerprint=fingerprint,
                         evidence_json=json.dumps(item, ensure_ascii=False),bank_posted=item['posted']))
    db.flush()
    skip_exact_duplicates(db, batch)
    return batch, True


def pattern_pair(left, right):
    return json.dumps(sorted([[item['description'], item['type']] for item in (left, right)]))


def save_pattern(db, account_id, left, right, existing=None):
    if any(not item[field].strip() for item in (left, right) for field in ('description', 'type')):
        raise ValueError('Both descriptions and bank types are required.')
    if left['description'] == right['description']:
        raise ValueError('Matching descriptions already allow different bank types. Leave Remember unchecked.')
    pair = pattern_pair(left, right)
    prior = db.scalar(select(DuplicatePattern).filter_by(account_id=account_id, pair=pair))
    if prior and existing and prior.id != existing.id:
        raise ValueError('That pattern already exists.')
    if existing:
        existing.pair = pair
    elif not prior:
        db.add(DuplicatePattern(account_id=account_id, pair=pair))


def skip_exact_duplicates(db, batch):
    """Under the review lock, match unique posted evidence across exports."""
    incoming, reviewed = defaultdict(list), defaultdict(list)
    skipped = 0
    patterns = {p.pair: p.id for p in db.scalars(select(DuplicatePattern).filter_by(account_id=batch.account_id))}
    # Earlier fingerprints include the bank type, which can change between exports.
    rows = db.scalars(select(ImportRow).join(ImportBatch, ImportBatch.id == ImportRow.batch_id).where(
        ImportBatch.account_id == batch.account_id,
        or_(ImportRow.batch_id == batch.id, ImportRow.state.in_(('applied', 'included', 'matched'))),
        ImportRow.bank_posted.is_(True)))
    for row in rows:
        item = json.loads(row.evidence_json)
        if (not item['date'] or item['date'] > date.today().isoformat()
                or item['reported_balance'] is None or item['amount'] is None):
            continue
        key = (item['date'], item['amount'], item['reported_balance'])
        if row.batch_id == batch.id:
            incoming[key].append(row)
        elif row.state in ('applied', 'included', 'matched'):
            reviewed[key].append(row)
    reopened = set(db.scalars(select(ImportReviewReopen.row_id).join(ImportRow)
                              .where(ImportRow.batch_id == batch.id)))
    for key, copies in incoming.items():
        if len(copies) != 1 or len(reviewed[key]) != 1 or copies[0].state != 'pending':
            continue
        original = reviewed[key][0]
        if copies[0].id in reopened:
            continue
        current, previous = evidence(copies[0]), evidence(original)
        if any(item['issues'] or item.get('type_conflict') or item.get('invalid_posted_date')
               for item in (current, previous)):
            continue
        details = dict(action='duplicate', automatic=True)
        if current['description'] != previous['description']:
            pair = pattern_pair(current, previous)
            if pair not in patterns:
                continue
            details.update(pattern_id=patterns[pair], learned_pair=json.loads(pair))
            current.pop('description')
            previous.pop('description')
        # Ignore only presentation differences and bank classification. Keep both
        # original CSV records intact for review and retain posted-date checks.
        for item in (current, previous):
            for field in ('row_number', 'raw_amount', 'type'):
                item.pop(field, None)
        if current != previous:
            continue
        movement = db.get(ImportMovement, original.movement_id)
        _finish(copies[0], 'duplicate', movement, details, original)
        skipped += 1
    db.flush()
    return skipped


def potential_duplicate_ids(db, batch, rows):
    """Check a page against the same two candidate sources as individual review."""
    pending = [r for r in rows if r.state == 'pending' and r.bank_posted]
    if not pending:
        return set()
    dates = {evidence(r)['date'] for r in pending}
    candidates = db.execute(select(ImportRow, ImportMovement.movement_date, ImportMovement.amount_cents)
        .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
        .join(ImportMovement, ImportMovement.id == ImportRow.movement_id)
        .where(ImportBatch.account_id == batch.account_id,
               ImportRow.state.in_(('applied', 'included', 'matched')),
               or_(ImportRow.fingerprint.in_([r.fingerprint for r in pending]),
                   ImportMovement.movement_date.in_(dates))))
    fingerprints, postings = set(), set()
    for other, day, cents in candidates:
        fingerprints.add(other.fingerprint)
        amount = evidence(other)['amount']
        if other.batch_id != batch.id and amount is not None and cents in (amount, abs(amount)):
            postings.add((day, amount))
    return {r.id for r in pending if r.fingerprint in fingerprints
            or (evidence(r)['date'], evidence(r)['amount']) in postings}


def add_roundup_routing(db, account_id, effective_date, confirmed=False):
    if not confirmed:
        raise ValueError('Confirm the roundup destination and effective date.')
    if not isinstance(effective_date, date) or isinstance(effective_date, datetime):
        raise ValueError('Choose a valid effective date.')
    lock_reviews(db)
    account = db.get(PaymentAccount, account_id)
    if account is None or account.kind != 'vault':
        raise ValueError('Choose an existing vault as the roundup destination.')
    if db.scalar(select(RoundupRouting.id).where(RoundupRouting.effective_date == effective_date)):
        raise ValueError('A routing rule already starts on that date. Existing rules are preserved; use a different effective date.')
    rule = RoundupRouting(account_id=account_id, effective_date=effective_date)
    db.add(rule)
    db.flush()
    return rule


def manual_anchors(db):
    """Derived transfer/import snapshots never move the historical coverage boundary."""
    derived = union(select(AccountTransfer.source_after_id), select(AccountTransfer.destination_after_id),
                    select(ImportEffect.after_balance_id).where(ImportEffect.after_balance_id.is_not(None)))
    result = {}
    for balance in db.scalars(select(AccountBalance).where(AccountBalance.id.not_in(derived)).order_by(
            AccountBalance.balance_date.desc(), AccountBalance.id.desc())):
        result.setdefault(balance.account_id, balance)
    return result


def separate_postings(db, candidates, account_id, item):
    """Discard a nearby match only with independent posted evidence on this bank side."""
    if not candidates or not item['posted'] or item['reported_balance'] is None:
        return candidates
    transfers = [c.id for c in candidates if isinstance(c, AccountTransfer)]
    movements = [c.id for c in candidates if isinstance(c, ImportMovement)]
    records = db.execute(select(ImportMovement.id, ImportMovement.manual_transfer_id, ImportRow)
        .join(ImportRow, ImportRow.movement_id == ImportMovement.id)
        .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
        .where(or_(ImportMovement.id.in_(movements), ImportMovement.manual_transfer_id.in_(transfers)),
               ImportBatch.account_id == account_id, ImportRow.bank_posted.is_(True),
               ImportRow.state.in_(('applied', 'included', 'matched'))))
    separate = defaultdict(list)
    for movement_id, manual_id, row in records:
        prior = evidence(row)
        different = (prior['amount'] == item['amount'] and prior['date'] is not None
                     and prior['date'] != item['date'] and prior['reported_balance'] is not None
                     and prior['reported_balance'] != item['reported_balance'])
        separate[ImportMovement, movement_id].append(different)
        if manual_id is not None:
            separate[AccountTransfer, manual_id].append(different)
    return [c for c in candidates if not all(separate.get((type(c), c.id), [False]))]


def review_row(db, row, counterparty_id=None, classification='auto'):
    batch = db.get(ImportBatch, row.batch_id)
    accounts = list(db.scalars(select(PaymentAccount).order_by(PaymentAccount.name)))
    file_account = db.get(PaymentAccount, batch.account_id)
    item = build_movement_preview([evidence(row)], file_account, accounts, [])['rows'][0]
    recognized_transfer = item['kind'] != 'Other transaction'
    if classification not in ('auto','transaction','transfer'):
        raise ValueError('Choose automatic recognition, an external movement, or an internal transfer.')
    if classification=='transaction' and item['kind']=='Roundup transfer candidate':
        raise ValueError('Roundups need their destination vault; they cannot be treated as an external expense.')
    is_transfer = classification=='transfer' or (classification=='auto' and recognized_transfer)
    if classification=='transaction':
        item['kind']='External movement — file account only'
        item['source'],item['destination']=None,None
        item['issues']=[issue for issue in item['issues'] if 'Counterparty account' not in issue and 'Both ends resolve' not in issue]
    elif classification=='transfer' and not recognized_transfer:
        item['kind']='Internal transfer — explicit classification'
    amount = item['amount']
    counterpart = db.get(PaymentAccount, counterparty_id) if counterparty_id else None
    routing_rule_id = None
    if counterparty_id and counterpart is None:
        raise ValueError('Choose an existing counterparty account or vault.')
    if item['kind'] == 'Roundup transfer candidate' and not counterpart and item['date']:
        rule = db.scalar(select(RoundupRouting).where(RoundupRouting.effective_date <= item['date'])
                         .order_by(RoundupRouting.effective_date.desc()).limit(1))
        if rule:
            candidate = db.get(PaymentAccount, rule.account_id)
            if candidate.kind == 'vault':
                counterpart = candidate
                routing_rule_id = rule.id
    if is_transfer and counterpart:
        if amount is not None and amount < 0:
            item['source'], item['destination'] = file_account, counterpart
        elif amount is not None and amount > 0:
            item['source'], item['destination'] = counterpart, file_account
    source, destination = item['source'], item['destination']
    if is_transfer and source and destination and source.id != destination.id:
        item['issues'] = [issue for issue in item['issues'] if not any(text in issue for text in
            ('Counterparty account', 'Roundup destination', 'Both ends resolve'))]
    matching_movements, matching_manual = [], []
    if is_transfer and source and destination and item['date'] and amount:
        matching_movements = list(db.scalars(select(ImportMovement).where(
            ImportMovement.kind == 'transfer', ImportMovement.movement_date == item['date'],
            ImportMovement.amount_cents == abs(amount), ImportMovement.source_id == source.id,
            ImportMovement.destination_id == destination.id)))
        matching_manual = list(db.scalars(select(AccountTransfer).where(
            AccountTransfer.transfer_date == item['date'], AccountTransfer.amount_cents == abs(amount),
            AccountTransfer.source_id == source.id, AccountTransfer.destination_id == destination.id)))
    elif item['date'] and amount:
        # A changed/unclear bank description must not silently replay a known leg.
        manual_leg = AccountTransfer.source_id==file_account.id if amount<0 else AccountTransfer.destination_id==file_account.id
        movement_leg = ImportMovement.source_id==file_account.id if amount<0 else ImportMovement.destination_id==file_account.id
        matching_manual = list(db.scalars(select(AccountTransfer).where(
            AccountTransfer.transfer_date==item['date'], AccountTransfer.amount_cents==abs(amount), manual_leg)))
        matching_movements = list(db.scalars(select(ImportMovement).where(
            ImportMovement.kind=='transfer', ImportMovement.movement_date==item['date'],
            ImportMovement.amount_cents==abs(amount), movement_leg)))
    identical = list(db.scalars(select(ImportRow).where(ImportRow.fingerprint == row.fingerprint, ImportRow.id != row.id)))
    duplicates = [other for other in identical if other.state in ('applied','included','matched')]
    if item['date'] and amount is not None:
        prior = list(db.scalars(select(ImportRow).join(ImportBatch,ImportBatch.id==ImportRow.batch_id)
            .join(ImportMovement,ImportMovement.id==ImportRow.movement_id).where(
                ImportBatch.account_id==batch.account_id, ImportBatch.id!=batch.id,
                ImportRow.state.in_(('applied','included','matched')),
                ImportMovement.movement_date==item['date'],
                or_(ImportMovement.amount_cents==amount, ImportMovement.amount_cents==abs(amount)))))
        known_ids={other.id for other in duplicates}
        for other in prior:
            if other.id not in known_ids and evidence(other)['amount']==amount:
                duplicates.append(other)
                known_ids.add(other.id)
    date_conflicts = []
    if item['date'] and amount:
        low = date.fromordinal(max(date.min.toordinal(), item['date'].toordinal()-7))
        high = date.fromordinal(min(date.max.toordinal(), item['date'].toordinal()+7))
        manual_leg = AccountTransfer.source_id == file_account.id if amount < 0 else AccountTransfer.destination_id == file_account.id
        movement_leg = ImportMovement.source_id == file_account.id if amount < 0 else ImportMovement.destination_id == file_account.id
        date_conflicts.extend(db.scalars(select(AccountTransfer).where(
            AccountTransfer.transfer_date.between(low, high), AccountTransfer.transfer_date != item['date'],
            AccountTransfer.amount_cents == abs(amount), manual_leg)))
        date_conflicts.extend(db.scalars(select(ImportMovement).where(
            ImportMovement.kind == 'transfer',
            ImportMovement.movement_date.between(low, high), ImportMovement.movement_date != item['date'],
            ImportMovement.amount_cents == abs(amount), movement_leg)))
        date_conflicts = separate_postings(db, date_conflicts, file_account.id, item)
    ambiguous = duplicates or any(other.state == 'pending' and evidence(other)['posted'] for other in identical)
    return dict(row=row, item=item, batch=batch, accounts=accounts, file_account=file_account,
                transfer=is_transfer, source=source, destination=destination,
                movements=matching_movements, manual=matching_manual, duplicates=duplicates,
                distinct_required=bool(ambiguous or matching_movements or matching_manual or date_conflicts),
                date_conflicts=date_conflicts, routing_rule_id=routing_rule_id,
                recognized_transfer=recognized_transfer, classification=classification)


def cross_date_options(db, view):
    options = []
    for candidate in view['date_conflicts']:
        manual = isinstance(candidate, AccountTransfer)
        movement = (db.scalar(select(ImportMovement).where(ImportMovement.manual_transfer_id == candidate.id))
                    if manual else candidate)
        records = db.execute(select(ImportRow, ImportBatch.account_id).join(ImportBatch).where(
            ImportRow.movement_id == movement.id, ImportRow.state.in_(('applied', 'included', 'matched')))
            .order_by(ImportBatch.account_id != view['file_account'].id, ImportRow.id)).all() if movement else []
        allowed = (view['transfer'] and view['source'] is not None and view['destination'] is not None
                   and (candidate.source_id, candidate.destination_id) ==
                   (view['source'].id, view['destination'].id))
        options.append(dict(
            key=f"{'manual' if manual else 'movement'}:{candidate.id}", candidate=candidate,
            movement=movement, manual=manual, allowed=allowed,
            date=candidate.transfer_date if manual else candidate.movement_date,
            records=[(record, evidence(record), account_id) for record, account_id in records],
        ))
    return options


def _finish(row, state, movement, details, duplicate=None):
    row.state, row.movement_id = state, movement.id if movement else None
    row.duplicate_of_id = duplicate.id if duplicate else None
    row.reviewed_at, row.decision_json = utc_now(), json.dumps(details, sort_keys=True)


def standalone_effects(db, row, movement):
    if row.state not in ('included', 'applied') or movement is None or movement.kind != 'transaction':
        return []
    if (db.get(SavedImportSheetPost, movement.id) or db.get(IncomeDeposit, movement.id)
            or db.scalar(select(ImportRow.id).where(
                ImportRow.movement_id == movement.id, ImportRow.id != row.id).limit(1))
            or db.scalar(select(SentBillPayment.id).where(SentBillPayment.cleared_movement_id == movement.id))
            or db.scalar(select(BillClearanceUndo.id).where(BillClearanceUndo.movement_id == movement.id).limit(1))):
        return []
    effects = db.scalars(select(ImportEffect).where(ImportEffect.movement_id == movement.id)).all()
    return effects


def reopenable_effects(db, row, movement):
    effects = standalone_effects(db, row, movement)
    return effects if row.state == 'included' and all(e.outcome == 'included' for e in effects) else []


def can_correct_transfer(db, row, movement):
    effects = standalone_effects(db, row, movement)
    return (row.state == 'applied' and len(effects) == 1 and effects[0].outcome == 'applied'
            and effects[0].account_id == movement.account_id
            and effects[0].delta_cents == evidence(row)['amount'])


def reopen_review(db, row, *, confirmed=False):
    if not confirmed:
        raise ValueError('Confirm that you want to return this row to movement review.')
    lock_reviews(db)
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    effects = reopenable_effects(db, row, movement)
    if not effects:
        raise ValueError('Only an unlinked review with no balance change or Sheets posting can be reopened.')
    db.add(ImportReviewReopen(row_id=row.id, previous_review_json=json.dumps({
        'state': row.state, 'reviewed_at': row.reviewed_at.isoformat(), 'movement_id': movement.id,
        'decision': json.loads(row.decision_json),
        'effects': [{'account_id': effect.account_id, 'delta_cents': effect.delta_cents,
                     'anchor_balance_id': effect.anchor_balance_id, 'before_balance_id': effect.before_balance_id}
                    for effect in effects],
    })))
    row.state = 'pending'
    row.movement_id = row.reviewed_at = row.decision_json = None
    db.flush()
    for effect in effects:
        db.delete(effect)
    db.flush()
    db.delete(movement)


def apply_row(db, row_id, *, action='new', target_id=None, counterparty_id=None,
              same_day=None, expected_versions=None, distinct=False, protected_ack=False,
              confirmed=False, today=None, classification='auto', external_confirm=False,
              remember_pattern=False):
    if remember_pattern and action != 'duplicate':
        raise ValueError('Select Mark as duplicate to remember a pattern.')
    if not confirmed:
        raise ValueError('Confirm the review before saving decisions or updating balances.')
    lock_reviews(db)
    row = db.get(ImportRow, row_id)
    correcting = action == 'correct_transfer'
    if correcting:
        original = db.get(ImportMovement, row.movement_id) if row and row.movement_id else None
        if not row or not can_correct_transfer(db, row, original):
            raise ValueError('This transaction is no longer eligible for transfer correction.')
        if not counterparty_id:
            raise ValueError('Choose the other account first.')
        classification = 'transfer'
    elif row is None or row.state != 'pending':
        raise ValueError('This row is missing or already reviewed. Reopen the saved import.')
    view = review_row(db, row, counterparty_id, classification)
    item = view['item']
    if not item['posted']:
        raise ValueError('Only explicit Posted rows can be confirmed. Pending/unknown statuses stay excluded.')
    if item['date'] is None or item['amount'] is None or not item['description'] or not item['type']:
        raise ValueError('Date, signed amount, description, and type must be valid before confirming this row.')
    if item['date'] > (today or date.today()) or item['type_conflict']:
        raise ValueError('A future date or type/sign conflict needs a corrected export before confirmation.')
    if any('Column count' in issue or 'direction conflicts' in issue or 'Roundup sign' in issue for issue in item['issues']):
        raise ValueError('The CSV shape or movement direction conflicts with its amount. Correct the export first.')
    details = dict(action=action, counterparty_id=counterparty_id, protected_ack=protected_ack,
                   roundup_rule_id=view['routing_rule_id'],classification=classification,external_confirm=external_confirm)
    if action == 'cross_date':
        match = next((option for option in cross_date_options(db, view)
                      if option['allowed'] and option['key'] == target_id), None)
        if match is None:
            raise ValueError('Choose a current transfer match with the same amount and From/To accounts.')
        candidate, movement = match['candidate'], match['movement']
        if movement is None:
            movement = ImportMovement(kind='transfer', account_id=view['batch'].account_id,
                movement_date=candidate.transfer_date, amount_cents=candidate.amount_cents,
                source_id=candidate.source_id, destination_id=candidate.destination_id,
                manual_transfer_id=candidate.id)
            db.add(movement)
            db.flush()
        duplicate = next((record for record, original, _ in match['records']
                          if original['amount'] == item['amount']), None)
        details['matched_transfer_date'] = match['date'].isoformat()
        _finish(row, 'duplicate' if duplicate else 'matched', movement, details, duplicate)
        db.flush()
        return row
    if action == 'duplicate':
        duplicate = next((r for r in view['duplicates'] if str(r.id) == str(target_id)), None)
        if duplicate is None:
            raise ValueError('Choose a previously reviewed row with this same account, date, and signed amount.')
        movement = db.get(ImportMovement, duplicate.movement_id) if duplicate.movement_id else None
        if remember_pattern:
            save_pattern(db, view['batch'].account_id, evidence(duplicate), evidence(row))
            details['remember_pattern'] = True
        _finish(row, 'duplicate', movement, details, duplicate)
        db.flush()
        return row
    if action == 'manual':
        transfer = next((t for t in view['manual'] if str(t.id) == str(target_id)), None)
        if transfer is None:
            raise ValueError('Choose a manual transfer with the same date, amount, and From/To accounts.')
        movement = db.scalar(select(ImportMovement).where(ImportMovement.manual_transfer_id == transfer.id))
        if movement is None:
            movement = ImportMovement(kind='transfer', account_id=view['batch'].account_id,
                movement_date=transfer.transfer_date, amount_cents=transfer.amount_cents,
                source_id=transfer.source_id, destination_id=transfer.destination_id, manual_transfer_id=transfer.id)
            db.add(movement)
            db.flush()
        details['manual_transfer_id'] = transfer.id
        _finish(row, 'matched', movement, details)
        db.flush()
        return row
    if action == 'movement':
        movement = next((m for m in view['movements'] if m.id == target_id), None)
        if movement is None:
            raise ValueError('Choose an already confirmed transfer with the same date, amount, and accounts.')
        _finish(row, 'matched', movement, details)
        db.flush()
        return row
    if correcting:
        if view['manual'] or view['movements'] or view['date_conflicts'] or view['duplicates']:
            raise ValueError('A possible existing transfer or duplicate needs review before correction.')
        details['previous_review'] = dict(decision=json.loads(row.decision_json),
                                          reviewed_at=row.reviewed_at.isoformat(), state=row.state)
    elif action != 'new':
        raise ValueError('Choose a valid review action.')
    if classification=='transaction' and view['recognized_transfer'] and not external_confirm:
        raise ValueError('Confirm that this is an external movement, not a transfer between your tracked accounts.')
    if view['distinct_required'] and not distinct:
        raise ValueError('Possible duplicate/matching evidence exists. Match it, or explicitly confirm this is a distinct movement.')
    if view['transfer']:
        source, destination = view['source'], view['destination']
        if source is None or destination is None or source.id == destination.id or not item['amount']:
            raise ValueError('Identify two different saved transfer accounts before applying this row.')
        legs = [(source, -abs(item['amount'])), (destination, abs(item['amount']))]
    else:
        legs = [(view['file_account'], item['amount'])]
    current, anchors = latest_balances(db), manual_anchors(db)
    decisions = []
    details['protected_sources'] = []
    for account, delta in legs:
        if correcting and account.id == original.account_id:
            continue  # Preserve the original effect and its snapshot, even after later activity.
        before, anchor = current.get(account.id), anchors.get(account.id)
        if before is None or anchor is None:
            raise ValueError('Record a known starting balance for each affected account first. Unknown is not zero.')
        if (expected_versions or {}).get(account.id) != before.id:
            raise ValueError('An affected balance changed. Review the refreshed balances and confirm again.')
        from statement_repository import covered_by_statement
        statement_covered = (item['date'] == anchor.balance_date and
            covered_by_statement(db, account.id, anchor.id, row, view, distinct=distinct))
        if item['date'] < anchor.balance_date or delta == 0 or statement_covered:
            outcome = 'included'
        elif item['date'] == anchor.balance_date:
            choice = (same_day or {}).get(account.id)
            if choice not in ('included','apply'):
                raise ValueError('For each same-date account, choose whether its recorded balance already includes this movement.')
            outcome = 'included' if choice == 'included' else 'applied'
        else:
            outcome = 'applied'
        if outcome == 'applied':
            if delta < 0 and account.funding_policy == 'protected' and not protected_ack:
                raise ValueError('Explicitly acknowledge the outflow from protected funds before applying it.')
            if delta < 0 and account.funding_policy == 'protected':
                details['protected_sources'].append(dict(account_id=account.id, purpose=account.purpose))
            if not 0 <= before.amount_cents + delta <= MAX_CENTS:
                raise ValueError('This movement conflicts with a recorded balance (negative or too large). Review balances and other rows first.')
        decisions.append((account, delta, before, anchor, outcome))
    movement = original if correcting else ImportMovement(
        account_id=view['batch'].account_id, movement_date=item['date'])
    movement.kind = 'transfer' if view['transfer'] else 'transaction'
    movement.amount_cents = abs(item['amount']) if view['transfer'] else item['amount']
    movement.source_id = view['source'].id if view['transfer'] else None
    movement.destination_id = view['destination'].id if view['transfer'] else None
    db.add(movement)
    db.flush()
    for account, delta, before, anchor, outcome in decisions:
        after = None
        if outcome == 'applied':
            after = record_balance(db, account, before.amount_cents + delta,
                max(before.balance_date, item['date']), 'Confirmed CSV movement', today=today)
        db.add(ImportEffect(movement_id=movement.id, account_id=account.id, delta_cents=delta,
            outcome=outcome, anchor_balance_id=anchor.id, before_balance_id=before.id,
            after_balance_id=after.id if after else None))
    details['same_day'] = same_day or {}
    details['distinct'] = distinct
    _finish(row, 'applied' if correcting or any(d[-1] == 'applied' for d in decisions) else 'included', movement, details)
    db.flush()
    return row


def apply_selected(db, batch_id, row_ids, expected_versions, *, confirmed=False, protected_ack=False):
    if not confirmed:
        raise ValueError('Confirm the selected Posted rows before applying them.')
    lock_reviews(db)
    selected = list(db.scalars(select(ImportRow).where(ImportRow.batch_id == batch_id, ImportRow.id.in_(row_ids))))
    if len(selected) != len(set(row_ids)) or not selected or len(selected) > 50:
        raise ValueError('Choose 1-50 rows from this saved import.')
    selected.sort(key=lambda r: (evidence(r)['date'] or date.max, -(evidence(r)['amount'] or 0), r.id))
    versions = dict(expected_versions)
    results = []
    for selected_row in selected:
        row_id = selected_row.id
        try:
            with db.begin_nested():
                row = apply_row(db, row_id, expected_versions=versions, confirmed=True, protected_ack=protected_ack)
                state = row.state
            results.append((row_id, state))
            for effect in db.scalars(select(ImportEffect).where(
                    ImportEffect.movement_id == row.movement_id, ImportEffect.outcome == 'applied')):
                versions[effect.account_id] = effect.after_balance_id
        except ValueError as invalid:
            results.append((row_id, str(invalid)))
    return results
