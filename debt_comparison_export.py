"""Build an Excel copy of the reviewed, unsaved debt comparison."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


CURRENCY = '"$"#,##0.00'


def write_table(book, title, headers, rows, *, freeze="A2", widths=(), numeric=None):
    sheet = book.create_sheet(title)
    sheet.freeze_panes = freeze
    sheet.row_dimensions[1].height = 30
    for index in range(1, len(headers) + 1):
        sheet.column_dimensions[get_column_letter(index)].width = widths[index - 1] if index <= len(widths) else 20
    styled = []
    for label in headers:
        cell = WriteOnlyCell(sheet, value=label)
        cell.fill = PatternFill("solid", fgColor="18594D")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        styled.append(cell)
    sheet.append(styled)
    count = 1
    for row in rows:
        values = []
        for index, value in enumerate(row, 1):
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            if numeric and index in numeric and value is not None:
                cell.number_format = numeric[index]
            values.append(cell)
        sheet.append(values)
        count += 1
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{count}"


def dollars(value):
    return None if value is None else value / 100


def comparison_workbook(result, scenarios, selected_month):
    book = Workbook(write_only=True)
    write_table(book, "Overview",
                ("Strategy", "Months modeled", "Payoff established", "Estimated interest", "Estimated payments",
                 "Remaining balance", "Incomplete scenario reason"),
                ((name.capitalize(), r["months"], r["paid_off"], dollars(r["interest_cents"]),
                  dollars(r["paid_cents"]), dollars(r["remaining_cents"]), r["reason"])
                 for name, r in result["results"].items()),
                widths=(17, 18, 20, 21, 21, 22, 78), numeric={k: CURRENCY for k in (4, 5, 6)})
    write_table(book, "Inputs and assumptions", ("Input", "Value"), (
        ("Regular monthly payments", dollars(result["regular_cents"])),
        ("Extra each month", dollars(result["extra_cents"])),
        ("Extra in first month", dollars(result["first_month_extra_cents"])),
        ("Regular monthly envelope", dollars(result["budget_cents"])),
        ("Forecast month", selected_month or None),
        ("Model", "Opening balance × APR ÷ 12. Rates and payments are fixed. No purchases, fees, or promotions."),
        ("Timing", "Months are relative. Incomplete scenarios show totals for the computed window."),
    ), widths=(33, 104), numeric={2: CURRENCY})
    write_table(book, "Starting debts", ("Debt", "Starting balance", "APR", "Regular monthly payment"),
                ((d["name"], dollars(d["balance_cents"]), d["apr_units"] / 1_000_000, dollars(d["payment_cents"]))
                 for d in scenarios), widths=(38, 20, 15, 24),
                numeric={2: CURRENCY, 3: "0.00##%", 4: CURRENCY})
    write_table(book, "Payment priority", ("Strategy", "Priority", "Debt", "Regular monthly payment", "Payoff month"),
                ((name.capitalize(), position, d["name"], dollars(d["payment_cents"]), d["payoff_month"])
                 for name, result_row in result["results"].items()
                 for position, d in enumerate(result_row["order"], 1)),
                widths=(17, 12, 38, 24, 14), numeric={4: CURRENCY})
    detail_money = ("opening_cents", "interest_cents", "regular_cents", "extra_cents", "payment_cents", "closing_cents")
    rollover_money = ("interest_cents", "payment_cents", "rolled_cents", "newly_released_cents",
                      "released_total_cents", "unused_cents", "remaining_cents")
    for name, r in result["results"].items():
        prefix = name.capitalize()
        write_table(book, f"{prefix} allocations",
                    ("Month", "Debt", "Opening", "Interest", "Regular", "Strategy extra", "Total payment", "Closing"),
                    ((month["month"], row["name"], *(dollars(row[key]) for key in detail_money))
                     for month in r["schedule"] for row in month["rows"]),
                    freeze="C2", widths=(10, 38), numeric={k: CURRENCY for k in range(3, 9)})
        write_table(book, f"{prefix} rollover",
                    ("Month", "Interest", "Payments", "Freed payments reused", "Payments newly released",
                     "Total payments released", "Unused envelope", "Remaining balance"),
                    ((month["month"], *(dollars(month[key]) for key in rollover_money)) for month in r["schedule"]),
                    freeze="B2", widths=(10, 16, 16, 24, 24, 24, 20, 22), numeric={k: CURRENCY for k in range(2, 9)})
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return output
