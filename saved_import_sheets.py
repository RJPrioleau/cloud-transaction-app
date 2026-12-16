"""Post reviewed saved movements through the shared Sheets duplicate checks."""
from collections import defaultdict
from datetime import date
from pathlib import Path
from threading import Lock

from sqlalchemy import select

from account_models import PaymentAccount
from bill_funding_models import SentBillPayment, BillPaymentSheetReceipt
from cleared_payment_sheet import payment_schedule
from budget_sheet import import_transaction_groups, open_budget_worksheet
from category_rules import normalized_description, persist_review_choices
from database import session_scope
from import_models import ImportBatch, ImportMovement, ImportRow, SavedImportSheetPost, StatementBalance
from import_repository import evidence
from movement_review import account_candidates, label_key
from transaction_processor import MONTH_CHOICES, detect_account_from_filename, detect_budget_name
from workbook_routing import WorkbookDestination, annual_destination, destination_workbook_year


saved_sheet_lock = Lock()
SUMMARY_NAMES = ("B19:B31", "H19:H46", "H52:H64", "O19:O64", "U19:U37", "U43:U64")
TRANSFER_TRACKER = "Account Transfers Tracker"
TRACKER_DATE_FORMAT = {"type": "DATE", "pattern": "mm/dd/yyyy"}


def destination_categories(config, destination):
    test_workbook = config.get("SHEETS_TEST_WORKBOOK")
    if test_workbook:
        sheet = test_workbook.worksheet(destination.month)
    elif config.get("SANDBOX_WORKSPACE"):
        return []
    else:
        credentials = config.get("BUDGET_CREDENTIALS_FILE")
        if not credentials or not Path(credentials).is_file():
            raise ValueError("Configure Sheets credentials to list the workbook's Budget Names.")
        sheet = destination.open(open_budget_worksheet, credentials)
    return [value for column in sheet.batch_get(SUMMARY_NAMES) for row in column for value in row
            if isinstance(value, str) and value.strip()]


def sheet_entries(db, batch, config, rules):
    account = db.get(PaymentAccount, batch.account_id)
    label = detect_account_from_filename(batch.filename)
    if label and not account_candidates(label, [account]):
        raise ValueError("The CSV filename and selected account imply different Sheets account names.")
    statement_id = db.scalar(select(StatementBalance.id).where(StatementBalance.batch_id == batch.id))
    ready, complete, pending = [], [], 0
    seen = set()
    rows = db.execute(select(ImportRow, ImportMovement, SavedImportSheetPost, SentBillPayment, BillPaymentSheetReceipt)
        .select_from(ImportRow)
        .outerjoin(SentBillPayment, SentBillPayment.cleared_movement_id == ImportRow.movement_id)
        .outerjoin(BillPaymentSheetReceipt, BillPaymentSheetReceipt.payment_id == SentBillPayment.id)
        .outerjoin(ImportMovement, ImportRow.movement_id == ImportMovement.id)
        .outerjoin(SavedImportSheetPost, SavedImportSheetPost.movement_id == ImportMovement.id)
        .where(ImportRow.batch_id == batch.id, ImportRow.bank_posted.is_(True))
        .order_by(ImportRow.row_number))
    for row, movement, receipt, payment, bill_receipt in rows:
        if row.state == "pending":
            pending += 1
            continue
        if row.state == "duplicate" or movement.id in seen:
            continue
        item = evidence(row)
        outgoing = batch.account_id == movement.source_id and item["amount"] < 0
        is_plan_transfer = (movement.kind == "transfer" and
                            db.get(PaymentAccount, movement.destination_id).name.casefold() == "52-week plan")
        tracker = movement.kind == "transfer" and not is_plan_transfer and (
            receipt is None or receipt.category == TRANSFER_TRACKER)
        if movement.kind == "transfer" and not outgoing:
            if not tracker or (receipt and receipt.row_id != row.id):
                continue
            if receipt is None and db.scalar(
                select(ImportRow.id).join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
                .where(ImportRow.movement_id == movement.id, ImportRow.bank_posted.is_(True),
                       ImportRow.state != "duplicate", ImportBatch.account_id == movement.source_id)
                .limit(1)
            ) is not None:
                continue
        if receipt and receipt.outcome:
            complete.append((row.row_number, receipt))
            seen.add(movement.id)
            continue
        if receipt and receipt.row_id != row.id:
            continue
        # The in-app synthetic worksheet only implements the budget transaction table.
        if tracker and config.get("SANDBOX_WORKSPACE") and not config.get("SHEETS_TEST_WORKBOOK"):
            continue
        posted = item.get("posted_date") or item["date"]
        amount = abs(item["amount"]) / 100
        category = detect_budget_name(item["description"], amount)
        if is_plan_transfer:
            category = "52-week Plan"
        elif category == "MISC":
            description = normalized_description(item["description"])
            category = next((rule.category for rule in rules if description.startswith(rule.prefix)), "")
        if payment and not bill_receipt and not receipt:
            schedule = payment_schedule(db, payment)
            category = (schedule.sheets_category if schedule else None) or payment.bill_name
        if receipt:
            category = receipt.category
        destination, error = None, None
        try:
            if item.get("invalid_posted_date"):
                raise ValueError("Correct the invalid posted date before posting this row.")
            if config.get("SANDBOX_WORKSPACE"):
                workbook = config.get("SHEETS_TEST_WORKBOOK")
                destination = WorkbookDestination(
                    workbook.name if workbook else "Sandbox budget", MONTH_CHOICES[posted.month - 1],
                    workbook.spreadsheet_id if workbook else "sandbox")
            else:
                destination = annual_destination(config, posted)
        except ValueError as invalid:
            error = str(invalid)
        transfer_accounts = (db.get(PaymentAccount, movement.source_id),
                             db.get(PaymentAccount, movement.destination_id)) if tracker else None
        ready.append(dict(row=row, receipt=receipt, destination=destination, error=error,
                          statement_included=statement_id is not None,
                          paid_bill=payment.bill_name if payment else None,
                          can_apply_bill=not (payment or receipt or bill_receipt) and movement.kind == "transaction"
                              and movement.amount_cents < 0 and movement.account_id == batch.account_id,
                          transfer_accounts=transfer_accounts,
                          transaction=dict(date=posted, amount=amount, description=item["description"],
                                           account=label or account.name, budget_name=category)))
        seen.add(movement.id)
    return ready, complete, pending


def tracker_account_matches(label, account):
    key = label_key(label)
    if (account.kind == "vault") != ("vault" in key.split()):
        return False
    if account.kind == "vault":
        # Compare the full vault name inside the workbook's SoFi Vault (...) label.
        key = key.removeprefix("sofi vault ")
        return bool(key) and key.removesuffix(" vault") == label_key(account.name).removesuffix(" vault")
    return bool(account_candidates(label, [account]))


def prepare_tracker_write(sheet, entries):
    if sheet.get("B104:E104") != [["DATE", "WITHDRAW", "DEPOSIT", "AMOUNT"]]:
        raise ValueError("The Account Transfers Tracker headers do not match the budget template.")
    labels = [row[0] for row in sheet.get("B89:B100") if row and row[0] != "-"]
    title = sheet.title.replace("'", "''")
    grid = sheet.spreadsheet.fetch_sheet_metadata(params={
        "ranges": f"'{title}'!B105:E138",
        "fields": "sheets(data(rowData(values(userEnteredValue,note))))",
    })
    grids = grid["sheets"][0].get("data", [])
    rows = grids[0].get("rowData", []) if grids else []
    used = {i for i, row in enumerate(rows, 104) if any(
        cell.get("userEnteredValue") or cell.get("note") for cell in row.get("values", []))}
    notes = {cell.get("note") for row in rows for cell in row.get("values", [])}
    available = iter(i for i in range(104, 138) if i not in used)
    requests = []
    for entry in entries:
        note = f"Saved CSV movement {entry['row'].movement_id}"
        if note in notes:
            entry["tracker_outcome"] = "existing"
            continue
        account_names = []
        for account in entry["transfer_accounts"]:
            matches = [label for label in labels if label_key(label) == label_key(account.name)]
            if not matches:
                matches = [label for label in labels if tracker_account_matches(label, account)]
            if len(matches) != 1:
                raise ValueError(f"Add a unique worksheet account label matching {account.name} before posting.")
            account_names.append(matches[0])
        index = next(available, None)
        if index is None:
            raise ValueError("The Account Transfers Tracker has no open rows.")
        transaction = entry["transaction"]
        serial = (transaction["date"] - date(1899, 12, 30)).days
        values = [{"userEnteredValue": {"numberValue": serial}, "note": note},
                  *({"userEnteredValue": {"stringValue": name}} for name in account_names),
                  {"userEnteredValue": {"numberValue": transaction["amount"]}}]
        requests.append({"updateCells": {
            "start": {"sheetId": sheet.id, "rowIndex": index, "columnIndex": 1},
            "rows": [{"values": values}], "fields": "userEnteredValue,note"}})
        requests.append({"repeatCell": {
            "range": {"sheetId": sheet.id, "startRowIndex": index, "endRowIndex": index + 1,
                      "startColumnIndex": 1, "endColumnIndex": 2},
            "cell": {"userEnteredFormat": {"numberFormat": TRACKER_DATE_FORMAT}},
            "fields": "userEnteredFormat.numberFormat"}})
        entry["tracker_outcome"] = "added"
    return requests


def write_saved_entries(engine, config, entries, rules, categories):
    groups = defaultdict(list)
    for entry in entries:
        groups[entry["destination"]].append(entry)
    opened = []
    tracker_writes = []
    resolved_years = {}
    for destination, group in groups.items():
        sandbox = config.get("SHEETS_TEST_WORKBOOK") or config.get("SANDBOX_WORKSPACE")
        credentials = config.get("BUDGET_CREDENTIALS_FILE")
        if sandbox:
            worksheet = sandbox.worksheet(destination.month)
            workbook_id = destination.workbook_id
        else:
            if not credentials or not Path(credentials).is_file():
                raise ValueError("Configure Google Sheets service-account credentials before posting.")
            worksheet = destination.open(open_budget_worksheet, credentials)
            workbook_id = worksheet.spreadsheet_id
            if destination.workbook_id and workbook_id != destination.workbook_id:
                raise ValueError("The opened workbook differs from the previewed destination.")
            year = destination_workbook_year(destination, group[0]["transaction"]["date"])
            if resolved_years.setdefault(workbook_id, year) != year:
                raise ValueError("Two years resolve to the same workbook. Check the annual workbook settings.")
        for entry in group:
            entry["workbook_id"] = workbook_id
        tracker_entries = [entry for entry in group if entry["transfer_accounts"]]
        budget_rows = [entry["transaction"] for entry in group if not entry["transfer_accounts"]]
        if budget_rows:
            opened.append((destination.label, worksheet, budget_rows))
        if tracker_entries:
            tracker_writes.append((worksheet, prepare_tracker_write(worksheet, tracker_entries)))

    def pin_attempts(_new_rows):
        with session_scope(engine) as db:
            for entry in entries:
                row = entry["row"]
                post = db.get(SavedImportSheetPost, row.movement_id)
                expected = (row.id, entry["workbook_id"], entry["destination"].month,
                            entry["transaction"]["budget_name"])
                if post is None:
                    db.add(SavedImportSheetPost(movement_id=row.movement_id, row_id=expected[0],
                                               workbook_id=expected[1], worksheet=expected[2], category=expected[3]))
                elif (post.row_id, post.workbook_id, post.worksheet, post.category) != expected or post.outcome:
                    raise ValueError("A selected row is already posted or tied to a different attempt. Reopen its Sheets review.")
            persist_review_choices(db, rules, categories)

    if opened:
        results = import_transaction_groups(opened, review=pin_attempts)
    else:
        pin_attempts([])
        results = []
    for worksheet, requests in tracker_writes:
        if requests:
            worksheet.spreadsheet.batch_update({"requests": requests})
    outcomes = {id(item): result for _, added, duplicates in results
                for result, items in (("added", added), ("existing", duplicates)) for item in items}
    with session_scope(engine) as db:
        for entry in entries:
            post = db.get(SavedImportSheetPost, entry["row"].movement_id)
            post.outcome = entry.get("tracker_outcome") or outcomes[id(entry["transaction"])]
    return (sum(len(added) for _, added, _ in results)
            + sum(entry.get("tracker_outcome") == "added" for entry in entries),
            sum(len(duplicates) for _, _, duplicates in results)
            + sum(entry.get("tracker_outcome") == "existing" for entry in entries))
