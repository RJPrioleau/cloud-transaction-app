"""Read-only CSV evidence and transfer suggestions, separate from Sheets parsing."""
import csv
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import io
from pathlib import Path
import re

from transaction_processor import detect_account_from_filename, parse_transaction_date

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 10000
MAX_CENTS = 9223372036854775807


def label_key(value):
    return ' '.join(re.sub(r'[\W_]+', ' ', value.casefold()).split())


def account_candidates(label, accounts):
    """Exact names first, then conservative vault and checking/savings aliases."""
    key = label_key(label)
    exact = [a for a in accounts if label_key(a.name) == key]
    if exact:
        return exact
    vault_key = re.sub(r'\s+vault$', '', key)
    vaults = [a for a in accounts if a.kind == 'vault' and
              re.sub(r'\s+vault$', '', label_key(a.name)) == vault_key]
    if vaults:
        return vaults
    kind = 'checking' if re.search(r'\bcheckings?\b', key) else 'savings' if re.search(r'\bsavings\b', key) else None
    if kind is None:
        return []
    candidates = [a for a in accounts if a.kind == 'account' and
                  re.search(r'\b'+kind+r's?\b', label_key(a.name))]
    suffix = re.search(r'\b(\d{4})\b', key)
    if suffix:
        numbered = [a for a in candidates if re.search(r'\b'+suffix.group(1)+r'\b', label_key(a.name))]
        if numbered:
            return numbered
        if suffix.group(1) not in ('2695', '3475'):
            return []
        # A different explicit account number is never interchangeable.
        candidates = [a for a in candidates if not re.search(r'\b\d{4}\b', label_key(a.name))]
        candidates = [a for a in candidates if 'sofi' in label_key(a.name).split() or label_key(a.name) in (kind, kind+'s')]
    if 'sofi' in key.split():
        candidates = [a for a in candidates if 'sofi' in label_key(a.name).split() or label_key(a.name) in (kind, kind+'s')]
    return candidates


def identify_file_account(filename, accounts):
    key = label_key(Path(filename).stem)
    expected = detect_account_from_filename(filename)
    if expected:
        # Established exports can concatenate bank/kind/number without spaces.
        if sum(word in key for word in ('checking', 'savings')) != 1:
            return None
        candidates = account_candidates(expected, accounts)
    else:
        kinds = [word for word in ('checking', 'savings') if re.search(r'\b'+word+r's?\b', key)]
        # Unrecognized numbered files need explicit selection, even if the kind matches.
        if len(kinds) != 1 or re.search(r'\b\d{4}\b', key):
            return None
        candidates = account_candidates(('SoFi ' if 'sofi' in key.split() else '')+kinds[0], accounts)
    return candidates[0] if len(candidates) == 1 else None


def signed_cents(raw):
    """Parse exact signed dollars without rounding malformed fractional cents."""
    value = (raw or '').strip().replace('$', '')
    if not re.fullmatch(r'[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?', value) or len(value) > 32:
        return None
    try:
        cents = Decimal(value.replace(',', '')) * 100
    except InvalidOperation:
        return None
    return int(cents) if abs(cents) <= MAX_CENTS else None


def read_movement_csv(content):
    if len(content) > MAX_BYTES:
        raise ValueError('Choose a CSV smaller than 8 MiB.')
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ValueError('Choose a UTF-8 CSV export.') from None
    reader = csv.DictReader(io.StringIO(text, newline=''))
    try:
        headers = [h.strip().casefold() for h in (reader.fieldnames or [])]
        if len(headers) != len(set(headers)):
            raise ValueError('The CSV contains duplicate column names. Review the export headers.')
        if not {'date', 'description', 'amount'}.issubset(headers):
            raise ValueError('The CSV needs Date, Description, and Amount columns.')
        reader.fieldnames = headers
        rows = []
        for index, raw in enumerate(reader, start=2):
            if len(rows) >= MAX_ROWS:
                raise ValueError('Choose an export with at most 10,000 transaction rows.')
            raw = {key: value.strip() if isinstance(value, str) else value for key, value in raw.items()}
            parsed_date = parse_transaction_date(raw.get('date'))
            posted_value = next((raw.get(column) for column in ('posted date', 'posting date') if column in raw), None)
            posted_date = parse_transaction_date(posted_value)
            amount = signed_cents(raw.get('amount'))
            balance = signed_cents(raw.get('current balance'))
            status = (raw.get('status') or '').casefold()
            issues = []
            if None in raw or any(value is None for value in raw.values()):
                issues.append('Column count does not match the headers.')
            if parsed_date is None:
                issues.append('Date is missing or invalid.')
            if amount is None:
                issues.append('Signed amount is missing or invalid.')
            type_conflict = amount is not None and ((raw.get('type') or '').casefold() == 'withdrawal' and amount > 0
                                                    or (raw.get('type') or '').casefold() == 'deposit' and amount < 0)
            if type_conflict:
                issues.append('Transaction type conflicts with the signed amount.')
            if not raw.get('description'):
                issues.append('Description is missing.')
            if not raw.get('type'):
                issues.append('Transaction type is missing.')
            if balance is None:
                issues.append('Reported balance is missing or invalid; no balance was assumed.')
            if status != 'posted':
                issues.append('Pending — excluded.' if status == 'pending' else 'Missing/unrecognized status — excluded.')
            rows.append(dict(row_number=index, date=parsed_date.date() if parsed_date else None,
                             posted_date=posted_date.date() if posted_date else None,
                             invalid_posted_date=bool(posted_value and not posted_date),
                             raw_date=raw.get('date') or '', description=raw.get('description') or '',
                             type=raw.get('type') or '', amount=amount, raw_amount=raw.get('amount') or '',
                             reported_balance=balance, status=raw.get('status') or 'Missing',
                             posted=status == 'posted', type_conflict=type_conflict, issues=issues))
    except csv.Error:
        raise ValueError('The CSV could not be read. Check its delimiters and quoting.') from None
    return rows


def build_movement_preview(rows, file_account, accounts, transfers):
    matches = defaultdict(list)
    for transfer in transfers:
        matches[(transfer.transfer_date, transfer.amount_cents, transfer.source_id, transfer.destination_id)].append(transfer.id)
    duplicates = Counter((r['date'], r['raw_date'] if r['date'] is None else '', r['description'],
                          r['type'], r['amount'], r['raw_amount'] if r['amount'] is None else '',
                          r['status'].casefold()) for r in rows)
    for row in rows:
        row.update(kind='Other transaction', source=None, destination=None, counterparty='', matches=[])
        signature = (row['date'], row['raw_date'] if row['date'] is None else '', row['description'],
                     row['type'], row['amount'], row['raw_amount'] if row['amount'] is None else '', row['status'].casefold())
        if duplicates[signature] > 1:
            row['issues'].append('Possible duplicate rows in this file; all copies are shown.')
        amount = row['amount']
        description = row['description']
        prefix = re.match(r'^(To|From)\s+(.+)$', description, re.IGNORECASE)
        if prefix:
            to = prefix.group(1).casefold() == 'to'
            row['kind'] = 'Likely transfer out' if to else 'Likely transfer in'
            row['counterparty'] = prefix.group(2).strip()
            candidates = account_candidates(row['counterparty'], accounts)
            endpoint = candidates[0] if len(candidates) == 1 else None
            if endpoint is None:
                row['issues'].append('Counterparty account is ambiguous.' if candidates else 'Counterparty account needs identification.')
            row['source'], row['destination'] = (file_account, endpoint) if to else (endpoint, file_account)
            if amount is not None and (amount >= 0 if to else amount <= 0):
                row['issues'].append('Description direction conflicts with the signed amount.')
        elif re.match(r'^Roundup\b', description, re.IGNORECASE) or row['type'].strip().casefold() == 'roundup':
            row['kind'], row['source'] = 'Roundup transfer candidate', file_account
            row['issues'].append('Roundup destination is resolved during saved review using effective-dated routing; none was guessed here.')
            if amount is not None and amount >= 0:
                row['issues'].append('Roundup sign needs review.')
        elif 'transfer' in row['type'].casefold():
            row['kind'] = 'Transfer candidate'
            row['issues'].append('Transfer counterparty needs identification.')
        if row['source'] and row['destination'] and row['source'].id == row['destination'].id:
            row['issues'].append('Both ends resolve to the same account; review identity.')
        direction_ok = amount is not None and ((prefix and prefix.group(1).casefold() == 'to' and amount < 0)
                                               or (prefix and prefix.group(1).casefold() == 'from' and amount > 0))
        if row['posted'] and not row['type_conflict'] and row['date'] and direction_ok and row['source'] and row['destination'] and row['source'].id != row['destination'].id:
            row['matches'] = matches[(row['date'], abs(amount), row['source'].id, row['destination'].id)]
    return dict(rows=rows, file_account=file_account, posted=sum(r['posted'] for r in rows),
                excluded=sum(not r['posted'] for r in rows), flagged=sum(bool(r['issues']) for r in rows))
