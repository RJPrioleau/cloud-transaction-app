"""Plan cell updates for the existing 20-slot Debt Snowball worksheet."""
from hashlib import sha256
import json

import gspread
from google.oauth2.service_account import Credentials
from gspread.utils import rowcol_to_a1
from sqlalchemy import select

from debt_models import DebtAccount, DebtSnowballLink
from debt_repository import latest_debt_balances


SLOT_COUNT = 20
FIELD_LABELS = ("Name", "Balance", "Minimum payment", "APR")


def open_snowball_sheet(credentials_path, workbook_id, workbook_name, *, write=False):
    sheets = "https://www.googleapis.com/auth/spreadsheets"
    scopes = [sheets if write else sheets + ".readonly"]
    if not workbook_id:
        scopes.append("https://www.googleapis.com/auth/drive.metadata.readonly")
    credentials = Credentials.from_service_account_file(credentials_path, scopes=scopes)
    client = gspread.authorize(credentials)
    client.set_timeout(10)
    workbook = client.open_by_key(workbook_id) if workbook_id else client.open(workbook_name)
    return workbook.title, workbook.worksheet("DEBT SNOWBALL")


def snowball_slots(sheet):
    cells = sheet.get("A1:CG25", value_render_option="FORMULA")

    def value(row, column):
        return cells[row - 1][column - 1] if len(cells) >= row and len(cells[row - 1]) >= column else ""

    if value(2, 2) != "DEBT SNOWBALL" or value(22, 2) != "EXTRA MONTHLY PAYMENT":
        raise ValueError("The worksheet headers do not match the Debt Snowball template.")
    slots = []
    for index in range(SLOT_COUNT):
        column = 7 + 4 * index
        if [value(row, column) for row in (19, 20, 21)] != ["BALANCE", "MIN. PAYMENT", "INTEREST RATE"]:
            raise ValueError(f"The input labels for Debt Snowball slot {index + 1} have moved or changed.")
        coordinates = ((6, column), (19, column + 2), (20, column + 2), (21, column + 2))
        values = [value(row, col) for row, col in coordinates]
        slots.append(dict(number=index + 1, values=values,
                          addresses=[rowcol_to_a1(row, col) for row, col in coordinates],
                          protected=any(isinstance(cell, str) and cell.startswith("=") for cell in values)))
    return slots


def snowball_preview(db, workbook_name, sheet):
    slots = snowball_slots(sheet)
    identity = (sheet.spreadsheet_id, sheet.id)
    records = list(db.scalars(select(DebtAccount).order_by(DebtAccount.name, DebtAccount.id)))
    balances = latest_debt_balances(db)
    links = {item.slot: item.debt_id for item in db.scalars(select(DebtSnowballLink).where(
        DebtSnowballLink.workbook_id == identity[0], DebtSnowballLink.sheet_id == identity[1]))}
    debts = {debt.id: debt for debt in records}
    changes = []
    for slot in slots:
        debt = debts.get(links.get(slot["number"]))
        slot["debt"] = {"id": debt.id, "name": debt.name} if debt else None
        if debt is None:
            continue
        balance = balances.get(debt.id)
        proposed = (
            debt.name,
            balance.amount_cents / 100 if balance else None,
            debt.minimum_payment_cents / 100 if debt.minimum_payment_cents is not None else None,
            debt.apr_units / 1_000_000 if debt.apr_units is not None else None,
        )
        slot["balance_date"] = balance.balance_date if balance else None
        slot["fields"] = list(zip(FIELD_LABELS, slot["addresses"], slot["values"], proposed))
        if not slot["protected"]:
            changes.extend({"range": cell, "values": [[new]]} for _, cell, old, new in slot["fields"]
                           if new is not None and (new != old or type(old) is bool))
    version = sha256(json.dumps(
        [identity, workbook_name, sheet.title, [(s["values"], links.get(s["number"]),
            s.get("fields"), s.get("balance_date")) for s in slots]],
        default=str,
    ).encode()).hexdigest()
    return dict(workbook=workbook_name, sheet_title=sheet.title, sheet_url=sheet.url, identity=identity,
                slots=slots, unlinked=[{"id": debt.id, "name": debt.name}
                                       for debt in records if debt.id not in links.values()],
                changes=changes, version=version)


def set_snowball_link(db, preview, action, debt_id, slot_number):
    workbook_id, sheet_id = preview["identity"]
    if action == "unlink":
        stored = db.get(DebtSnowballLink, (workbook_id, sheet_id, debt_id))
        if stored is None:
            raise ValueError("Choose a linked debt.")
        db.delete(stored)
        return
    slot = next((slot for slot in preview["slots"] if slot["number"] == slot_number), None)
    if slot is None or slot["debt"] or slot["protected"]:
        raise ValueError("Choose a free worksheet slot with editable input cells.")
    if not any(debt["id"] == debt_id for debt in preview["unlinked"]):
        raise ValueError("Choose an unlinked app debt.")
    db.add(DebtSnowballLink(workbook_id=workbook_id, sheet_id=sheet_id, debt_id=debt_id, slot=slot_number))
