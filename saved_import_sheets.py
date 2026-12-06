"""Post reviewed saved movements through the shared Sheets duplicate checks."""
from collections import defaultdict
from pathlib import Path
import re
from threading import Lock

from sqlalchemy import select

from account_models import PaymentAccount
from budget_sheet import import_transaction_groups, open_budget_worksheet
from category_rules import normalized_description, persist_review_choices
from database import session_scope
from import_models import ImportMovement, ImportRow, SavedImportSheetPost
from import_repository import evidence
from movement_review import account_candidates
from transaction_processor import MONTH_CHOICES, detect_account_from_filename, detect_budget_name
from workbook_routing import WorkbookDestination, annual_destination, destination_workbook_year


saved_sheet_lock = Lock()
SUMMARY_NAMES = ("B19:B31", "H19:H46", "H52:H64", "O19:O64", "U19:U37", "U43:U64")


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
    ready, complete, pending = [], [], 0
    seen = set()
    rows = db.execute(select(ImportRow, ImportMovement, SavedImportSheetPost)
        .outerjoin(ImportMovement, ImportRow.movement_id == ImportMovement.id)
        .outerjoin(SavedImportSheetPost, SavedImportSheetPost.movement_id == ImportMovement.id)
        .where(ImportRow.batch_id == batch.id, ImportRow.bank_posted.is_(True))
        .order_by(ImportRow.row_number))
    for row, movement, receipt in rows:
        if row.state == "pending":
            pending += 1
            continue
        if row.state == "duplicate" or movement.id in seen:
            continue
        item = evidence(row)
        if movement.kind == "transfer" and (batch.account_id != movement.source_id or item["amount"] >= 0):
            continue
        if receipt and receipt.outcome:
            complete.append((row.row_number, receipt))
            seen.add(movement.id)
            continue
        if receipt and receipt.row_id != row.id:
            continue
        posted = item.get("posted_date") or item["date"]
        amount = abs(item["amount"]) / 100
        category = detect_budget_name(item["description"], amount)
        if movement.kind == "transfer" and db.get(PaymentAccount, movement.destination_id).name.casefold() == "52-week plan":
            category = "52-week Plan"
        elif movement.kind == "transfer" and (
            item["type"].strip().casefold() == "roundup" or re.match(r"^Roundup\b", item["description"], re.IGNORECASE)
        ):
            category = "Round up Transfer"
        elif category == "MISC":
            description = normalized_description(item["description"])
            category = next((rule.category for rule in rules if description.startswith(rule.prefix)), "")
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
        ready.append(dict(row=row, receipt=receipt, destination=destination, error=error,
                          transaction=dict(date=posted, amount=amount, description=item["description"],
                                           account=label or account.name, budget_name=category)))
        seen.add(movement.id)
    return ready, complete, pending


def write_saved_entries(engine, config, entries, rules, categories):
    groups = defaultdict(list)
    for entry in entries:
        groups[entry["destination"]].append(entry)
    opened = []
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
        opened.append((destination.label, worksheet, [entry["transaction"] for entry in group]))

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

    results = import_transaction_groups(opened, review=pin_attempts)
    outcomes = {id(item): result for _, added, duplicates in results
                for result, items in (("added", added), ("existing", duplicates)) for item in items}
    with session_scope(engine) as db:
        for entry in entries:
            post = db.get(SavedImportSheetPost, entry["row"].movement_id)
            post.outcome = outcomes[id(entry["transaction"])]
    return sum(len(added) for _, added, _ in results), sum(len(duplicates) for _, _, duplicates in results)
