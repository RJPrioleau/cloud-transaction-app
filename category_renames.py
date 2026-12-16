"""Read previously receipted tracker rows without changing Sheets or receipts."""
from hashlib import sha256
import json

from sqlalchemy import select

from bill_funding_models import BillPaymentSheetReceipt, SentBillPayment
from budget_sheet import open_budget_worksheet
from cleared_payment_sheet import cleared_sheet_entry, payment_schedule
from transaction_processor import (START_ROW, BUDGET_NAME_COL, build_transaction_key,
                                   build_existing_transaction_key)
from workbook_routing import annual_destination


def tracker_categories(sheet):
    categories = {}
    for row in sheet.get_all_values()[START_ROW - 1:]:
        if len(row) < 16:
            continue
        key = build_existing_transaction_key(row)
        category = str(row[BUDGET_NAME_COL - 1]).strip()
        # A second match makes the identity ambiguous, even with the same label.
        categories[key] = None if key in categories else category
    return categories


def receipt_sheet(config, payment, receipt, day):
    workspace = config.get('SHEETS_TEST_WORKBOOK') or config.get('SANDBOX_WORKSPACE')
    if workspace:
        if payment.sheets_workbook_id and payment.sheets_workbook_id != getattr(workspace, 'spreadsheet_id', None):
            return None
        return workspace.worksheet(receipt.worksheet)
    destination = annual_destination(config, day)
    if (destination.month != receipt.worksheet or not payment.sheets_workbook_id
            or destination.workbook_id != payment.sheets_workbook_id):
        return None
    return destination.open(open_budget_worksheet, config.get('BUDGET_CREDENTIALS_FILE'))


def category_changes(db, config, *, schedule_id=None, names=None):
    """Use the newest receipt per schedule. Ignore one-time overrides."""
    receipts = db.execute(select(SentBillPayment, BillPaymentSheetReceipt)
        .join(BillPaymentSheetReceipt, BillPaymentSheetReceipt.payment_id == SentBillPayment.id)
        .order_by(BillPaymentSheetReceipt.recorded_at.desc(), SentBillPayment.id.desc()))
    seen, sheets, changes = set(), {}, []
    for payment, receipt in receipts:
        schedule = payment_schedule(db, payment)
        if not schedule or not schedule.sheets_category or schedule.id in seen:
            continue
        old = schedule.sheets_category
        if ((schedule_id and schedule.id != schedule_id) or (names is not None and old not in names)
                or receipt.category != old or payment.sheet_check_pending):
            continue
        seen.add(schedule.id)
        entry = cleared_sheet_entry(db, payment.id)
        if not entry:
            continue
        transaction = entry['transaction']
        key = (payment.sheets_workbook_id, receipt.worksheet, transaction['date'].year)
        if key not in sheets:
            sheet = receipt_sheet(config, payment, receipt, transaction['date'])
            sheets[key] = tracker_categories(sheet) if sheet is not None else {}
        new = sheets[key].get(build_transaction_key(transaction))
        if not new or new == old or len(new) > 200 or new.startswith('='):
            continue
        version = sha256(json.dumps([key, payment.id, entry['clearance'], schedule.id, old, new]).encode()).hexdigest()
        changes.append(dict(schedule=schedule, old=old, new=new, version=version,
                            worksheet=receipt.worksheet, date=transaction['date']))
    return changes
