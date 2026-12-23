"""Preview editable opening balances for the Accounts Summary."""
from decimal import Decimal
import re

from movement_review import account_candidates, label_key, signed_cents


def opening_balance_rows(sheet, accounts, balances):
    headers = sheet.get("B88:C88")
    if not headers or list(headers[0]) != ["ACCOUNT", "INITIAL BAL."]:
        raise ValueError("The Accounts Summary headers do not match the budget template.")
    rows = []
    labels = sheet.get("B89:B100")
    stored = sheet.get("C89:C100", value_render_option="FORMULA")
    for offset, cells in enumerate(labels):
        if not cells or not isinstance(cells[0], str) or not label_key(cells[0]):
            continue
        number = offset + 89
        label = cells[0]
        old = stored[offset][0] if offset < len(stored) and stored[offset] else ""
        alternate = re.fullmatch(r"SoFi Vault \((.+)\)", label, re.IGNORECASE)
        lookup = alternate[1] if alternate else label
        candidates = account_candidates(lookup, accounts)
        if not candidates and label_key(label).startswith("navy fed ") and label_key(label).endswith(" cd"):
            candidates = [account for account in accounts if label_key(account.name) == "navy federal cd"]
        account = candidates[0] if len(candidates) == 1 else None
        snapshot = balances.get(account.id) if account else None
        formula = isinstance(old, str) and old.startswith("=")
        current = Decimal(str(old)) if type(old) in (int, float) else None
        latest = Decimal(snapshot.amount_cents) / 100 if snapshot else None
        initial = f"{latest:.2f}" if latest is not None else ""
        difference = latest - current if latest is not None and current is not None else None
        rows.append(dict(number=number, label=label, old=old, initial=initial, formula=formula,
                         source=snapshot.balance_date.isoformat() if snapshot else None,
                         source_id=snapshot.id if snapshot else None,
                         app=initial, current=f"{current:.2f}" if current is not None else None,
                         difference=f"{difference:+.2f}" if difference is not None else None))
    return rows


def opening_balance_changes(rows, form):
    changes = []
    for row in rows:
        if str(row["number"]) not in form.getlist("update_account"):
            continue
        entered = form.get(f"opening_{row['number']}", "").strip()
        if not entered or row["formula"]:
            continue
        cents = signed_cents(entered)
        if cents is None:
            raise ValueError(f"Enter a valid opening balance for {row['label']}.")
        amount = cents / 100
        if row["old"] != amount:
            changes.append({"range": f"C{row['number']}", "values": [[amount]]})
    return changes
