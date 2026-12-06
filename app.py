import os
import webbrowser
import threading
import secrets
from budget_sheet import clear_test_imports, import_transaction_groups, open_budget_worksheet, worksheet_write_lock
from upload_processing import process_uploaded_files
from upload_report import (
    build_budget_summary,
    build_misc_review,
    append_upload_log_csv,
    write_transaction_report_csv,
    build_upload_log_row,
    build_transaction_report_html,
)
from flask import Flask, render_template, request, send_from_directory, session
from datetime import datetime
from income_routes import income
from bill_routes import bills
from account_routes import accounts
from import_routes import imports
from debt_routes import debts
from funding_routes import funding
from expense_routes import expenses
from transaction_processor import MONTH_CHOICES
from workbook_routing import WorkbookDestination, annual_destination


SPREADSHEET_NAME = os.environ.get(
    "BUDGET_SPREADSHEET_NAME",
    "ANNUAL-BUDGET 2026 (MAR - Present)",
)
CREDENTIALS_FILE = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "credentials.json")
ALLOWED_EXTENSIONS = {".csv", ".xlsx"}



def open_browser():
    webbrowser.open("http://127.0.0.1:5000")
app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(BUDGET_SPREADSHEET_NAME=SPREADSHEET_NAME, BUDGET_CREDENTIALS_FILE=CREDENTIALS_FILE,
                  BUDGET_WORKBOOK_IDS={key.removeprefix("BUDGET_SPREADSHEET_ID_"): value
                                       for key, value in os.environ.items()
                                       if key.startswith("BUDGET_SPREADSHEET_ID_")},
                  DEBT_SNOWBALL_SPREADSHEET_ID=os.environ.get("DEBT_SNOWBALL_SPREADSHEET_ID"))
app.register_blueprint(income)
app.register_blueprint(bills)
app.register_blueprint(accounts)
app.register_blueprint(imports)
app.register_blueprint(debts)
app.register_blueprint(funding)
app.register_blueprint(expenses)

@app.route("/")
def home():
    return render_template("upload.html")


@app.route("/reset-test", methods=["GET", "POST"])
def reset_test():
    if request.method == "GET":
        token = secrets.token_urlsafe(32)
        session["reset_test_token"] = token
        return render_template("reset_test.html", token=token)

    expected_token = session.pop("reset_test_token", None)
    if (
        not expected_token
        or not secrets.compare_digest(expected_token, request.form.get("token", ""))
        or request.form.get("confirmed") != "yes"
        or request.form.get("month", "TEST") != "TEST"
    ):
        return "Reset was not confirmed. Open Reset TEST and confirm again.", 400

    if not os.path.isfile(CREDENTIALS_FILE):
        return render_template(
            "missing_credentials.html", credentials_path=CREDENTIALS_FILE
        ), 400

    try:
        worksheet = open_budget_worksheet(CREDENTIALS_FILE, SPREADSHEET_NAME, "TEST")
        with worksheet_write_lock:
            cleared_ranges = clear_test_imports(worksheet)
        return render_template("reset_test.html", completed=True, changed=bool(cleared_ranges))
    except Exception as error:
        return render_template("upload_error.html", error_message=str(error)), 500


@app.route("/upload", methods=["POST"])
def upload():
    try:
        files = request.files.getlist("file")

        if not files or files[0].filename == "":
            return "No file selected. Please select at least one file."

        mode = request.form.get("month", "AUTO")
        if mode not in ("AUTO", "TEST", *MONTH_CHOICES):
            return "Choose posted-date routing or the TEST worksheet.", 400

        upload_folder = "uploads"
        report_folder = "reports"
        log_folder = "logs"

        os.makedirs(upload_folder, exist_ok=True)
        os.makedirs(report_folder, exist_ok=True)
        os.makedirs(log_folder, exist_ok=True)

        all_transactions, validation_error = process_uploaded_files(
            files, upload_folder, mode, ALLOWED_EXTENSIONS
        )
        if validation_error is not None:
            return validation_error

        # ===== GOOGLE SHEETS =====
        if not os.path.isfile(CREDENTIALS_FILE):
            return render_template(
                "missing_credentials.html", credentials_path=CREDENTIALS_FILE
            )

        groups = {}
        for transaction in all_transactions:
            destination = (WorkbookDestination(SPREADSHEET_NAME, "TEST") if mode == "TEST" else
                           annual_destination(app.config, transaction["date"]))
            groups.setdefault(destination, []).append(transaction)
        if not groups:
            return render_template("upload_error.html", error_message="No eligible transactions were found."), 400
        sheets, resolved_years = [], {}
        for destination, transactions in groups.items():
            try:
                worksheet = destination.open(open_budget_worksheet, CREDENTIALS_FILE)
            except Exception as unavailable:
                raise ValueError(f"Could not open {destination.label}. No worksheet writes were attempted.") from unavailable
            resolved_id = getattr(worksheet, "spreadsheet_id", None)
            if isinstance(resolved_id, str) and mode != "TEST":
                year = transactions[0]["date"].year
                if resolved_years.setdefault(resolved_id, year) != year:
                    raise ValueError("Two years resolve to the same workbook. No worksheet writes were attempted.")
            sheets.append((destination.label, worksheet, transactions))

        new_transactions, duplicate_transactions, destinations = [], [], []
        for label, added, duplicates in import_transaction_groups(sheets):
            destinations.append(dict(label=label, added=len(added), duplicates=len(duplicates)))
            new_transactions.extend(added)
            duplicate_transactions.extend(duplicates)
        month = next(iter(groups)).month if len(groups) == 1 else "MULTI"

        total_added_amount = sum(float(item["amount"]) for item in new_transactions)
        total_duplicate_amount = sum(float(item["amount"]) for item in duplicate_transactions)

        # ===== REPORT FILE =====
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        report_filename = f"transaction_report_{month}_{timestamp}.csv"
        report_path = os.path.join(report_folder, report_filename)

        write_transaction_report_csv(report_path, new_transactions, duplicate_transactions)

        # ===== LOGGING =====
        log_file_path = os.path.join(log_folder, "upload_log.csv")
        append_upload_log_csv(
            log_file_path,
            build_upload_log_row(
                datetime.now(),
                month,
                len(files),
                len(all_transactions),
                len(new_transactions),
                len(duplicate_transactions),
                report_filename,
            ),
        )

        # ===== HTML OUTPUT =====
        report_html = build_transaction_report_html(
            new_transactions,
            duplicate_transactions,
        )

        return render_template(
            "report.html",
            processed_count=len(all_transactions),
            file_count=len(files),
            month=month,
            destinations=destinations,
            added_count=len(new_transactions),
            duplicate_count=len(duplicate_transactions),
            total_added_amount=total_added_amount,
            total_duplicate_amount=total_duplicate_amount,
            report_html=report_html,
            budget_summary=build_budget_summary(new_transactions, duplicate_transactions),
            misc_review=build_misc_review(new_transactions, duplicate_transactions),
            report_filename=report_filename,
        )

    except Exception as e:
        return render_template(
            "upload_error.html", error_message=str(e)
        )

@app.route("/download/<filename>")
def download_file(filename):
    return send_from_directory("reports", filename, as_attachment=True)

if __name__ == "__main__":
    if os.environ.get("PORT") is None:
        threading.Timer(1.5, open_browser).start()

    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)


