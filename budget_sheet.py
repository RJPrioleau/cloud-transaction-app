from threading import Lock

import gspread
from google.oauth2.service_account import Credentials

from transaction_processor import (
    BUDGET_NAME_COL, START_ROW, build_existing_transaction_key, build_transaction_key,
    split_new_and_duplicate_transactions,
)


worksheet_write_lock = Lock()


class WorksheetConflict(ValueError):
    """A cleared payment could not be posted and no worksheet write was attempted."""


def clear_test_imports(worksheet):
    """Clear constant import values in TEST rows 69–383, preserving formulas."""
    if worksheet.title != "TEST":
        raise ValueError("Reset is available only for the TEST worksheet.")

    rows = worksheet.get("H69:P383", value_render_option="FORMULA")
    ranges = []
    for column, offset in (("H", 0), ("I", 1), ("K", 3), ("O", 7), ("P", 8)):
        run_start = None
        for row_number in range(69, 385):
            row = rows[row_number - 69] if row_number <= 383 and row_number - 69 < len(rows) else []
            value = row[offset] if offset < len(row) else ""
            clearable = value not in ("", None) and not (
                isinstance(value, str) and value.startswith("=")
            )
            if clearable and run_start is None:
                run_start = row_number
            elif not clearable and run_start is not None:
                ranges.append(f"{column}{run_start}:{column}{row_number - 1}")
                run_start = None

    if ranges:
        worksheet.batch_clear(ranges)
    return len(ranges)


def open_budget_worksheet(credentials_path, spreadsheet_name, month, *, spreadsheet_id=None):
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
    ]
    if not spreadsheet_id:
        scopes.append("https://www.googleapis.com/auth/drive")
    credentials = Credentials.from_service_account_file(credentials_path, scopes=scopes)
    client = gspread.authorize(credentials)
    client.set_timeout((5, 20))
    spreadsheet = client.open_by_key(spreadsheet_id) if spreadsheet_id else client.open(spreadsheet_name)
    return spreadsheet.worksheet(month)


def import_transactions_to_worksheet(worksheet, transactions):
    results = import_transaction_groups([("", worksheet, transactions)])
    return results[0][1:]


def import_transaction_groups(groups, review=None):
    """Read and prepare all destinations before applying any worksheet writes."""
    with worksheet_write_lock:
        plans = []
        for label, worksheet, transactions in groups:
            try:
                rows = worksheet.get_all_values()
                added, duplicates = split_new_and_duplicate_transactions(rows[START_ROW - 1:], transactions)
                updates = build_transaction_batch_updates(find_first_empty_transaction_row(rows), added)
            except Exception as unavailable:
                if not label:
                    raise
                raise ValueError(f"Could not check {label}. No worksheet writes were attempted.") from unavailable
            plans.append((label, worksheet, updates, added, duplicates))

        if review is not None:
            review([item for _, _, _, added, _ in plans for item in added])

        results = []
        for label, worksheet, updates, added, duplicates in plans:
            if updates:
                try:
                    worksheet.batch_update(updates)
                except Exception as unavailable:
                    if len(plans) == 1:
                        raise
                    completed = ", ".join(item[0] for item in results if item[1]) or "none"
                    raise ValueError(f"Could not confirm the write to {label}. Confirmed writes: {completed}. "
                                     "Review that destination before retrying. Later groups were not attempted.") from unavailable
            results.append((label, added, duplicates))
    return results


def post_cleared_payment(worksheet, transaction, expected_category=None):
    """Post a single withdrawal or explicitly correct one matching category cell."""
    with worksheet_write_lock:
        rows = worksheet.get_all_values()
        key = build_transaction_key(transaction)
        matches = [(number, row[BUDGET_NAME_COL - 1])
                   for number, row in enumerate(rows[START_ROW - 1:], START_ROW)
                   if len(row) >= 16 and build_existing_transaction_key(row) == key]
        if len(matches) > 1:
            raise WorksheetConflict("Multiple rows match this withdrawal. Review those rows in Sheets before proceeding.")
        if not matches:
            if expected_category is not None:
                raise WorksheetConflict("The matching row changed or moved. Review the withdrawal again before posting.")
            number = find_first_empty_transaction_row(rows)
            worksheet.batch_update(build_transaction_batch_updates(number, [transaction]))
            return "added", number, None

        number, category = matches[0]
        if category == transaction["budget_name"]:
            return "existing", number, category
        if expected_category is None or category != expected_category:
            return "conflict", number, category
        cell = f"I{number}"
        raw = worksheet.get(cell, value_render_option="FORMULA")
        raw_category = raw[0][0] if raw and raw[0] else ""
        if raw_category != expected_category or str(raw_category).startswith("="):
            raise WorksheetConflict("The category cell changed or contains a formula. Review it directly in Sheets.")
        worksheet.batch_update([{"range": cell, "values": [[transaction["budget_name"]]]}])
        return "updated", number, category


def find_first_empty_transaction_row(existing_rows, start_row=69):
    """Find the first blank date cell using the already-fetched worksheet rows."""
    for row_number, row in enumerate(existing_rows[start_row - 1:], start_row):
        if len(row) < 8 or not row[7]:
            return row_number
    return max(start_row, len(existing_rows) + 1)


def build_transaction_batch_updates(start_row, transactions):
    if not transactions:
        return []

    end_row = start_row + len(transactions) - 1

    return [
        {
            "range": f"H{start_row}:H{end_row}",
            "values": [[item["date"].strftime("%m/%d/%Y")] for item in transactions],
        },
        {
            "range": f"I{start_row}:I{end_row}",
            "values": [[item["budget_name"]] for item in transactions],
        },
        {
            "range": f"K{start_row}:K{end_row}",
            "values": [[item["amount"]] for item in transactions],
        },
        {
            "range": f"O{start_row}:O{end_row}",
            "values": [[item["account"]] for item in transactions],
        },
        {
            "range": f"P{start_row}:P{end_row}",
            "values": [[item["description"]] for item in transactions],
        },
    ]
