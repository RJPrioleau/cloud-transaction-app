"""Prepare one month's forecast for the budget template's Income Summary."""
from datetime import date
import hashlib
import json


DATE_EPOCH = date(1899, 12, 30)
WSP_REIMBURSEMENT = "WSP expense reimbursement"


def income_summary_preview(sheet, forecast, workbook_id, month, *, include_wsp_reimbursement=False, preserve=False):
    headers = sheet.get("B18:E18")
    if not headers or list(headers[0]) != ["DESCRIPTION", "", "DATE", "PLANNED"]:
        raise ValueError("The Income Summary headers do not match the budget template.")

    stored = sheet.get("B19:E31", value_render_option="FORMULA")
    rows = [list(stored[i]) if i < len(stored) else [] for i in range(13)]
    rows = [row + [""] * (4 - len(row)) for row in rows]
    empty = iter(i for i, row in enumerate(rows, 19) if all(value in ("", None) for value in row))
    existing = {(row[0], row[2]) for row in rows}
    descriptions = [row[0] for row in rows if row[0]]
    changes, entries = [], []
    if include_wsp_reimbursement:
        forecast = [row for row in forecast
                    if row["source_name"].strip().casefold() != WSP_REIMBURSEMENT.casefold()]
    wsp_paydays = [row for row in forecast if row["source_name"].strip().casefold() == "wsp"]
    if wsp_paydays:
        forecast = [row for row in forecast if row not in wsp_paydays]
        monthly = dict(min(wsp_paydays, key=lambda row: row["date"]))
        amounts = [row["amount"] for row in wsp_paydays]
        monthly["amount"] = None if None in amounts else sum(amounts)
        forecast.insert(0, monthly)
    for row in forecast:
        name, day, amount = row["source_name"], row["date"], row["amount"]
        serial = (day - DATE_EPOCH).days
        planned = "" if amount is None else amount / 100
        if name.strip().casefold() == "wsp":
            matches = [(number, cells[3]) for number, cells in enumerate(rows, 19)
                       if isinstance(cells[0], str) and cells[0].strip().casefold() == "wsp"]
            if len(matches) > 1:
                raise ValueError("Keep one WSP row in the Income Summary before filling the monthly total.")
            if matches:
                number, current = matches[0]
                if amount is None or current == planned or (preserve and current not in ("", None)):
                    continue
                if isinstance(current, str) and current.startswith("="):
                    raise ValueError("The WSP Planned cell contains a formula. Review it in Sheets before updating.")
                changes.append({"range": f"E{number}", "values": [[planned]]})
                entries.append((number, name, day, amount))
                continue
        if any((name, value) in existing for value in (serial, day.isoformat(), day.strftime("%m/%d/%Y"))):
            continue
        number = next(empty, None)
        if number is None:
            raise ValueError("The Income Summary has no room for all forecast entries. Review the rows in Sheets.")
        changes.extend([
            {"range": f"B{number}", "values": [[name]]},
            {"range": f"D{number}:E{number}", "values": [[serial, planned]]},
        ])
        entries.append((number, name, day, amount))
        descriptions.append(name)
    if include_wsp_reimbursement and not any(
        isinstance(name, str) and name.strip().casefold() == WSP_REIMBURSEMENT.casefold()
        for name in descriptions
    ):
        number = next(empty, None)
        if number is None:
            raise ValueError("The Income Summary has no room for WSP expense reimbursement.")
        changes.append({"range": f"B{number}", "values": [[WSP_REIMBURSEMENT]]})
        entries.append((number, WSP_REIMBURSEMENT, None, None))
    version = hashlib.sha256(json.dumps([workbook_id, month, rows, changes]).encode()).hexdigest()
    return entries, changes, version, len(descriptions) != len(set(descriptions))
