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
from sqlalchemy.exc import SQLAlchemyError
from bill_funding_lab import cycle_progress, funding_plan
from income_repository import net_amount_text
from database import create_database_engine, session_scope
from income_routes import income
from bill_routes import bills
from account_routes import accounts
from import_routes import imports
from debt_routes import debts
from funding_routes import funding
from expense_routes import expenses
from transaction_processor import CATEGORY_RULES, MONTH_CHOICES
from category_rules import category_choices, load_rules, normalized_description, save_review_choices
from upload_category_review import (PendingUpload, ReviewRequired, apply_review, finish_review,
                                    get_review, queue_review, require_categories)
from workbook_routing import WorkbookDestination, annual_destination, destination_workbook_year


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
                  BUDGET_DEC_2026_CUTOVER=os.environ.get("BUDGET_DEC_2026_CUTOVER"),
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
    cycle = request.args.get("cycle")
    if cycle not in ("previous", "next"):
        cycle = "current"
    plan = progress = None
    engine = create_database_engine(app.config.get("DATABASE_URL"))
    try:
        with session_scope(engine) as db:
            plan = funding_plan(db, cycle, default_id="")
            progress = cycle_progress(plan)
    except (SQLAlchemyError, ValueError) as unavailable:
        app.logger.warning("Dashboard cycle unavailable (%s)", type(unavailable).__name__)
    finally:
        engine.dispose()
    return render_template("upload.html", cycle=cycle, plan=plan, progress=progress, money=net_amount_text)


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

        if (mode != "TEST" and os.path.isfile(CREDENTIALS_FILE)
                and any(transaction["budget_name"] == "MISC" for transaction in all_transactions)):
            learned = load_rules(app.config.get("DATABASE_URL"))
            for transaction in all_transactions:
                if transaction["budget_name"] == "MISC":
                    description = normalized_description(transaction["description"])
                    match = next((rule for rule in learned if description.startswith(rule.prefix)), None)
                    if match:
                        transaction["budget_name"] = match.category
        try:
            return post_upload(all_transactions, mode, len(files))
        except ReviewRequired as review:
            staged = PendingUpload(all_transactions, mode, len(files), review.indices)
            key = queue_review(staged, session.get("upload_category_review"))
            session["upload_category_review"] = key
            return render_category_review(staged, key)

    except Exception as e:
        return render_template(
            "upload_error.html", error_message=str(e)
        )

def post_upload(all_transactions, mode, file_count, *, approved=(), rules=None, new_categories=None):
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
            year = destination_workbook_year(destination, transactions[0]["date"])
            if resolved_years.setdefault(resolved_id, year) != year:
                raise ValueError("Two years resolve to the same workbook. No worksheet writes were attempted.")
        sheets.append((destination.label, worksheet, transactions))

    new_transactions, duplicate_transactions, destinations = [], [], []
    for label, added, duplicates in import_transaction_groups(sheets, review=require_categories(all_transactions, approved)):
        destinations.append(dict(label=label, added=len(added), duplicates=len(duplicates)))
        new_transactions.extend(added)
        duplicate_transactions.extend(duplicates)
    save_review_choices(app.config.get("DATABASE_URL"), rules or {}, new_categories or {})
    month = next(iter(groups)).month if len(groups) == 1 else "MULTI"

    total_added_amount = sum(float(item["amount"]) for item in new_transactions)
    total_duplicate_amount = sum(float(item["amount"]) for item in duplicate_transactions)

    # ===== REPORT FILE =====
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    report_filename = f"transaction_report_{month}_{timestamp}.csv"
    report_path = os.path.join("reports", report_filename)

    write_transaction_report_csv(report_path, new_transactions, duplicate_transactions)

    # ===== LOGGING =====
    log_file_path = os.path.join("logs", "upload_log.csv")
    append_upload_log_csv(
        log_file_path,
        build_upload_log_row(
            datetime.now(),
            month,
            file_count,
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
        file_count=file_count,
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


def render_category_review(staged, key, error=None, status=200):
    choices = {name for _, name in CATEGORY_RULES} | {"Apple Music", "iCloud +", "MISC"}
    if staged.mode != "TEST":
        choices |= category_choices(app.config.get("DATABASE_URL"))
        choices |= {rule.category for rule in load_rules(app.config.get("DATABASE_URL"))}
    return render_template("upload_category_review.html", staged=staged, key=key,
                           choices=sorted(choices, key=str.casefold), values=request.form,
                           error=error), status


@app.post("/upload/review")
def confirm_upload_categories():
    key = session.get("upload_category_review", "")
    if not key or not secrets.compare_digest(key, request.form.get("key", "")):
        return "Upload review expired. Reopen Upload and select your files again.", 400
    staged = get_review(key)
    if staged is None:
        return "Upload review expired. Reopen Upload and select your files again.", 400
    with staged.lock:
        if get_review(key) is not staged:
            return "This review is no longer available. Check the upload report or re-upload the files.", 409
        try:
            transactions, rules, new_categories = apply_review(staged, request.form)
            existing = {rule.prefix: rule.category for rule in load_rules(app.config.get("DATABASE_URL"))} if rules else {}
            if any(prefix in existing and existing[prefix] != category for prefix, category in rules.items()):
                raise ValueError("That prefix already has a different rule. Adjust the prefix or use a one-time category.")
            result = post_upload(transactions, staged.mode, staged.file_count, approved=staged.indices,
                                 rules=rules, new_categories=new_categories)
        except ReviewRequired:
            return render_category_review(staged, key, "The worksheet changed. Re-upload the files to review any newly unmatched rows.", 409)
        except ValueError as invalid:
            return render_category_review(staged, key, str(invalid), 400)
        except Exception:
            app.logger.exception("Reviewed upload could not be confirmed")
            return render_category_review(staged, key, "The upload could not be confirmed. Retry to check for existing rows before posting again.", 503)
        finish_review(key)
        session.pop("upload_category_review", None)
        return result


@app.route("/download/<filename>")
def download_file(filename):
    return send_from_directory("reports", filename, as_attachment=True)

if __name__ == "__main__":
    if os.environ.get("PORT") is None:
        threading.Timer(1.5, open_browser).start()

    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)


