"""Reviewed synchronization of the existing Debt Snowball template."""
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from gspread.utils import rowcol_to_a1
from sqlalchemy import select

from database import PROJECT_ROOT
from debt_models import DebtSnowballLink
from debt_snowball_sheet import snowball_slots
from hybrid_plan import month_after, combined_payment
from workbook_routing import annual_destination

FIRST, LAST = 26, 674
EPOCH = date(1899, 12, 30)


def posted_payments(config, start, debts):
    from budget_sheet import open_budget_worksheet
    destination = annual_destination(config, start)
    sheet = destination.open(open_budget_worksheet, config['BUDGET_CREDENTIALS_FILE'])
    rows = sheet.get('H69:P383')
    names = {}
    for d in debts:
        names.setdefault(d['name'].strip().casefold(), []).append(d['id'])
    payments = {}
    for row in rows:
        if len(row) < 5 or row[4].strip().casefold() != 'debt':
            continue
        ids = names.get(row[1].strip().casefold(), [])
        if len(ids) != 1:
            continue
        day = datetime.strptime(row[0].strip(), '%m/%d/%Y').date()
        amount = Decimal(row[3].replace('$', '').replace(',', '').strip()) * 100
        if day.replace(day=1) == start and amount > 0 and amount == int(amount):
            payments.setdefault(ids[0], []).append(dict(day=str(day), amount=int(amount)))
    return payments


def snapshot(db, sheet, debts):
    slots = snowball_slots(sheet)
    links = list(db.scalars(select(DebtSnowballLink).where(
        DebtSnowballLink.workbook_id == sheet.spreadsheet_id, DebtSnowballLink.sheet_id == sheet.id)))
    if not debts or len(debts) > len(slots):
        raise ValueError(f'The worksheet supports 1 to {len(slots)} debts.')
    if (not {x.debt_id for x in links}.issubset({d['id'] for d in debts})
            or sorted(x.slot for x in links) != list(range(1, len(links)+1))):
        raise ValueError('Check existing debt links. They must occupy consecutive slots starting at 1.')
    numbers = ('ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN ELEVEN TWELVE THIRTEEN '
               'FOURTEEN FIFTEEN SIXTEEN SEVENTEEN EIGHTEEN NINETEEN TWENTY').split()
    for index in range(len(links), len(debts)):
        name, *inputs = slots[index]['values']
        if name not in ('', None, 'DEBT ' + numbers[index]) or any(v not in ('', None) for v in inputs):
            raise ValueError(f'Slot {index+1} contains data. Review its link before adding a debt.')
    if any(s['protected'] for s in slots[:len(debts)]) or any(
            any(v not in ('', None, 0) for v in s['values'][1:]) for s in slots[len(debts):]):
        raise ValueError('Check for protected inputs or extra debts outside the linked slots.')
    grid = sheet.get('A1:CG674', value_render_option='FORMULA')
    for i in range(FIRST-1, LAST):
        for j in range(len(debts)):
            if len(grid) <= i or len(grid[i]) < 9+4*j or any(
                    not str(x).startswith('=') for x in grid[i][6+4*j:9+4*j]):
                raise ValueError('Payment schedule contains manual entries or missing formulas. Review before updating.')
    data = dict(book=sheet.spreadsheet_id, tab=sheet.id, grid=grid,
                links={link.debt_id: link.slot for link in links})
    digest = sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data, digest, links


def cell_request(tab, row, col, value, last=None):
    if value is None:
        cell = {}
    elif isinstance(value, str):
        cell = {'userEnteredValue': {'formulaValue' if value.startswith('=') else 'stringValue': value}}
    else:
        cell = {'userEnteredValue': {'numberValue': value}}
    return {'repeatCell': {'range': dict(sheetId=tab, startRowIndex=row-1, endRowIndex=last or row,
            startColumnIndex=col-1, endColumnIndex=col), 'cell': cell, 'fields': 'userEnteredValue'}}


def requests_for(tab, debts, settings, result):
    """Repeat relative formulas down the template, preserving formatting and charts."""
    start = date.fromisoformat(settings['start'] + '-01')
    changes = []
    def put(row, col, value, last=None):
        changes.append(cell_request(tab, row, col, value, last))
    put(21, 4, (start - EPOCH).days)
    put(22, 4, settings['extra']/100)
    put(26, 5, None, LAST)
    for period, extra in settings['overrides'].items():
        month = date.fromisoformat(period + '-01')
        index = FIRST + 12*(month.year-start.year) + month.month-start.month
        if FIRST <= index <= LAST:
            put(index, 5, (extra-settings['extra'])/100)
    for i,d in enumerate(debts):
        col = 7+4*i
        if d['name'].startswith('='):
            raise ValueError('A debt name cannot be a formula.')
        put(6, col, d['name'])
        put(19, col+2, d['balance_cents']/100)
        put(20, col+2, (d['payment_cents'] or 0)/100)
        put(21, col+2, (d['apr_units'] or 0)/1000000)
    # Only split repeated ranges where the installment calendar actually changes.
    previous = None
    for row in range(FIRST, LAST+1):
        day = month_after(start, row-FIRST)
        confirmed = settings.get('minimums', {}).get(day.isoformat()[:7], {})
        posted = result['posted'] if row == FIRST else {}
        terms = tuple(combined_payment(d, day, settings, posted)
                      if d['biweekly'] is not None or d['id'] in confirmed or d['id'] in posted
                      or d['id'] in settings.get('biweekly_rollovers', {})
                      else None for d in debts)
        if row <= FIRST+1 or terms != previous:
            if previous is not None:
                formula_block(put, debts, settings, result, first, row-1, previous)
            first = row
        previous = terms
    formula_block(put, debts, settings, result, first, LAST, previous)
    # Retain the date and interest in the last payment month, whose closing balance is zero.
    totals = lambda offset: ','.join(rowcol_to_a1(FIRST, offset + 4*i) for i in range(len(debts)))
    put(26, 2, f'=IF(SUM({totals(7)})+N(C26)>0,EOMONTH($D$21,ROW()-26),"")', LAST)
    put(26, 4, f'=IF(B26="","",ROUND(SUM({totals(8)}),2))', LAST)
    put(2, 21, '=IF(COUNT(B26:B674)=0,"",MAX(B26:B674))')
    put(3, 11, f'=IFERROR(SUM(FILTER({"+".join(rowcol_to_a1(26,7+4*i)+":"+rowcol_to_a1(674,7+4*i) for i in range(len(debts)))},B26:B674=D20)),0)')
    return changes


def formula_block(put, debts, settings, result, row, last, terms):
    regular, caps, paid = [], [], []
    for i,d in enumerate(debts):
        col = 7+4*i
        letter = rowcol_to_a1(1, col+2)[:-1]
        opening = f'${letter}$19' if row == FIRST else f'{letter}{row-1}'
        included = result['included'].get(d['id'], 0) if row == FIRST else 0
        interest = rowcol_to_a1(row, col+1)
        put(row, col+1, '=0' if included else f'=ROUND({opening}*${letter}$21/12,2)', last)
        cap = f'ROUND({opening}+{interest}+{included/100},2)'
        minimum = f'${letter}$20' if terms[i] is None else str(terms[i]/100)
        caps.append(cap)
        regular.append(f'MIN({cap},{minimum})')
        payment = rowcol_to_a1(row, col)
        put(row, col+2, f'=MAX(0,ROUND({cap}-{payment},2))', last)
    for i,cap in enumerate(caps):
        reserved = '+'.join(paid + regular[i+1:]) or '0'
        available = f'{settings["base"]/100}+$D$22+$E{row}-({reserved})'
        put(row, 7+4*i, f'=ROUND(MIN({cap},MAX({regular[i]},{available})),2)', last)
        paid.append(rowcol_to_a1(row, 7+4*i))


def publish(db, sheet, debts, settings, result, expected):
    data, digest, links = snapshot(db, sheet, debts)
    if expected != digest:
        raise ValueError('Worksheet or links changed. Preview again.')
    if not result['paid_off'] or result['months'] > LAST-FIRST+1:
        raise ValueError('The forecast exceeds the worksheet. Review your budget.')
    changes = requests_for(sheet.id, debts, settings, result)
    folder = PROJECT_ROOT / 'instance' / 'backups'
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / f'hybrid-{datetime.now():%Y%m%d-%H%M%S-%f}.json'
    with path.open('x', encoding='utf8') as out:
        json.dump(data, out)
    if json.loads(path.read_text(encoding='utf8')) != data:
        raise ValueError('Could not verify worksheet backup.')
    for link in links:
        db.delete(link)
    db.flush()
    for slot,d in enumerate(debts, 1):
        db.add(DebtSnowballLink(workbook_id=sheet.spreadsheet_id, sheet_id=sheet.id,
                                debt_id=d['id'], slot=slot))
    db.flush()
    sheet.spreadsheet.batch_update({'requests': changes})
