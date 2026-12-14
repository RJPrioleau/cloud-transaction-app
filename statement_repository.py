"""Explicit reconciliation of a file account to its reported posted balance."""
from datetime import date, timedelta

from sqlalchemy import func, select

from account_models import AccountBalance, PaymentAccount
from account_repository import latest_balances, record_balance
from import_models import ImportBatch, ImportRow, StatementBalance
from import_repository import evidence, lock_reviews, review_row, skip_exact_duplicates, manual_anchors


def overlap_start(last_posted):
    """The last posted day is one of the three overlapping calendar days."""
    return date.fromordinal(max(1, last_posted.toordinal() - 2))


def export_starts(db):
    latest = db.execute(select(AccountBalance.account_id, func.max(AccountBalance.balance_date))
        .join(StatementBalance, StatementBalance.after_balance_id == AccountBalance.id)
        .group_by(AccountBalance.account_id))
    return {account_id: overlap_start(day) for account_id, day in latest}


def reconciliation(posted, current, suggested):
    """Explain the proposed close without changing transaction review state."""
    if suggested is None:
        return None
    closing = next(item for row, item in posted if row.id == suggested)
    end = closing['date']
    result = dict(start=min(item['date'] for _, item in posted), end=end,
                  closing=closing['reported_balance'], next_start=overlap_start(end),
                  activity=None, warning=None)
    if not current or current.balance_date > end:
        return result
    result['gap'] = result['start'] > current.balance_date + timedelta(days=1)
    if any(item['amount'] is None or item['reported_balance'] is None for _, item in posted):
        result['warning'] = 'A posted amount or balance is missing. Check the export before confirming.'
        return result
    ordered = posted if posted[-1][0].id == suggested else posted[::-1]
    if ordered[-1][0].id != suggested or any(
            a['date'] > b['date'] or a['reported_balance'] + b['amount'] != b['reported_balance']
            for (_, a), (_, b) in zip(ordered, ordered[1:])):
        result['warning'] = 'The running balances do not form a clear sequence. Check for missing or out-of-order rows.'
        return result
    offset = 0
    if result['start'] <= current.balance_date:
        matches = [i + 1 for i, (_, item) in enumerate(ordered)
                   if item['date'] == current.balance_date and item['reported_balance'] == current.amount_cents]
        if len(matches) != 1:
            result['warning'] = 'The export overlaps your records. We could not uniquely locate your previous balance on that date.'
            return result
        offset = matches[0]
    activity = ordered[offset:]
    credits = sum(item['amount'] for _, item in activity if item['amount'] > 0)
    debits = sum(item['amount'] for _, item in activity if item['amount'] < 0)
    expected = current.amount_cents + credits + debits
    result.update(activity=activity, excluded=offset, credits=credits, debits=debits,
                  expected=expected, difference=result['closing'] - expected)
    return result


def balance_proposal(db, batch_id):
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise ValueError('Saved import not found.')
    account = db.get(PaymentAccount, batch.account_id)
    rows = list(db.scalars(select(ImportRow).where(ImportRow.batch_id == batch_id).order_by(ImportRow.row_number)))
    posted = [(row, evidence(row)) for row in rows if row.bank_posted]
    reason = None
    candidates, suggested = [], None
    if not posted or any(item['date'] is None for _, item in posted):
        reason = 'The latest Posted date cannot be established. A complete dated export is needed.'
    else:
        newest = max(item['date'] for _, item in posted)
        latest = [(row, item) for row, item in posted if item['date'] == newest]
        # Never silently fall back to an older valid balance when the latest is invalid.
        if newest > date.today() or any(item['reported_balance'] is None or item['reported_balance'] < 0
                or item['amount'] is None or item['type_conflict']
                or any('Column count' in issue for issue in item['issues']) for _, item in latest):
            reason = 'The latest Posted rows contain an invalid date, amount, or balance. Correct the export first.'
        else:
            candidates = latest
            if len(latest) == 1:
                suggested = latest[0][0].id
            else:
                # Establish order from running balances; file position alone is not proof.
                ends = set()
                for ordered in (latest, list(reversed(latest))):
                    if all(right['reported_balance'] - right['amount'] == left['reported_balance']
                           for (_, left), (_, right) in zip(ordered, ordered[1:])):
                        ends.add(ordered[-1][0].id)
                if len(ends) == 1:
                    suggested = ends.pop()
                elif len({item['reported_balance'] for _, item in latest}) == 1:
                    suggested = latest[0][0].id
                else:
                    reason = 'Several balances share the latest date and their order is unclear. Choose the latest posted balance after checking your export.'
    current = latest_balances(db).get(account.id)
    saved = db.scalar(select(StatementBalance).where(StatementBalance.batch_id == batch_id))
    historical = bool(candidates and current and current.balance_date > candidates[0][1]['date'])
    baseline = current
    if not historical and any(row.state == 'applied' for row, _ in posted):
        baseline = manual_anchors(db).get(account.id) or current
    return dict(batch=batch, account=account, candidates=candidates, suggested=suggested,
                duplicates=sum(row.state == 'duplicate' for row, _ in posted),
                needs_review=sum(row.state == 'pending' for row, _ in posted),
                pending_bank=sum(not row.bank_posted and evidence(row)['status'].strip().lower() == 'pending'
                                 for row in rows),
                excluded_bank=len(rows) - len(posted),
                historical=historical, baseline=baseline,
                reason=reason, current=current, saved=saved,
                summary=reconciliation(posted, baseline, suggested))


def confirm_statement_balance(db, batch_id, row_id, expected_version, *, confirmed=False,
                              latest_confirmed=False, protected_ack=False, historical=False):
    if not confirmed or not latest_confirmed:
        raise ValueError('Confirm the latest Posted balance and that all Posted rows in this export are included in it.')
    lock_reviews(db)
    proposal = balance_proposal(db, batch_id)
    if proposal['saved']:
        raise ValueError('This export already has a confirmed balance. It cannot be applied again.')
    account, before = proposal['account'], proposal['current']
    if account.kind != 'account':
        raise ValueError('Statement balances are for the exported account. Enter vault starting balances manually.')
    if expected_version != (before.id if before else None):
        raise ValueError('The recorded balance changed. Review the refreshed difference and confirm again.')
    selected = next(((row, item) for row, item in proposal['candidates'] if row.id == row_id), None)
    if selected is None:
        raise ValueError('Choose a valid reported balance from the latest Posted date.')
    row, item = selected
    if historical != proposal['historical']:
        raise ValueError('A newer balance is already recorded. This older export cannot replace it.')
    if not historical and before and item['reported_balance'] < before.amount_cents and account.funding_policy == 'protected' and not protected_ack:
        raise ValueError('Acknowledge the decrease in protected funds before confirming.')
    after = record_balance(db, account, item['reported_balance'], item['date'], 'Confirmed CSV posted balance')
    saved = StatementBalance(batch_id=batch_id, row_id=row.id,
                             before_balance_id=before.id if before else None, after_balance_id=after.id,
                             protected_override=bool(not historical and before and item['reported_balance'] < before.amount_cents
                                                     and account.funding_policy == 'protected'),
                             protected_purpose=account.purpose if account.funding_policy == 'protected' else None)
    db.add(saved)
    db.flush()
    skip_exact_duplicates(db, proposal['batch'])
    return saved


def covered_by_statement(db, account_id, anchor_id, row, view, *, distinct=False):
    """Exact evidence covers same-day rows; a date alone never proves coverage."""
    baseline = db.scalar(select(StatementBalance).where(StatementBalance.after_balance_id == anchor_id))
    if baseline is None:
        return False
    if baseline.batch_id == row.batch_id:
        return True
    if distinct:
        return False
    rows = list(db.scalars(select(ImportRow).where(ImportRow.batch_id == baseline.batch_id, ImportRow.bank_posted.is_(True))))
    if any(other.fingerprint == row.fingerprint for other in rows):
        return True
    if not view['transfer'] or not view['source'] or not view['destination']:
        return False
    matches = []
    for other in rows:
        item = evidence(other)
        if item['date'] != view['item']['date'] or item['amount'] is None or abs(item['amount']) != abs(view['item']['amount']):
            continue
        other_view = review_row(db, other)
        if (other_view['transfer'] and other_view['source'] and other_view['destination']
                and other_view['source'].id == view['source'].id
                and other_view['destination'].id == view['destination'].id):
            matches.append(other)
    # Repeating same-day transfers cannot establish which occurrence is included.
    if len(matches) != 1:
        return False
    current_rows = db.scalars(select(ImportRow).where(ImportRow.batch_id == row.batch_id, ImportRow.bank_posted.is_(True)))
    count = 0
    for candidate in current_rows:
        item = evidence(candidate)
        if item['date'] == view['item']['date'] and item['amount'] == view['item']['amount']:
            candidate_view = review_row(db, candidate)
            if (candidate_view['transfer'] and candidate_view['source'] and candidate_view['destination']
                    and candidate_view['source'].id == view['source'].id
                    and candidate_view['destination'].id == view['destination'].id):
                count += 1
    return count == 1
