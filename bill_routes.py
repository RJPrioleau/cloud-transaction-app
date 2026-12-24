"""Manual entry of individual bill obligations; no payments or reservations."""
from calendar import monthrange
from datetime import date, timedelta
from hashlib import sha256
import json
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from gspread.exceptions import SpreadsheetNotFound, WorksheetNotFound
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy import update
from category_renames import category_changes

from bill_summary_sheet import bill_summary_preview, planned_bill_rows, planned_debt_rows, tracked_savings_rows
from budget_sheet import open_budget_worksheet, worksheet_write_lock
from bill_repository import (
    compact_bill_rows, create_bill, update_bill, list_bills, set_subscription_state, recurring_payment_history,
)
from bill_models import BillOccurrence, BillSchedule, SubscriptionSchedule
from subscription_repository import configure_schedule, convert_bill_schedule, outgoing_forecast
from monthly_bill_repository import (
    edit_bill_schedule, enable_monthly_bill, confirm_month_amount, amount_basis_text, rename_bill_schedule,
    stop_bill_schedule,
)
from sqlalchemy import select, update
from account_repository import latest_balances, list_accounts
from account_models import PaymentAccount
from import_models import ImportBatch, ImportMovement, ImportRow
from import_repository import evidence
from account_summary_sheet import opening_balance_changes, opening_balance_rows
from database import create_database_engine, session_scope
from debt_bill_repository import save_debt_bill_link
from debt_repository import DEBT_TYPES, create_debt, optional_date, record_debt_balance
from expense_budget import expense_sheet_preview, month_plan
from income_repository import income_forecast, list_income_sources, parse_net_cents, net_amount_text
from income_summary_sheet import income_summary_preview
from summary_type_sheet import summary_type_preview
from transaction_processor import MONTH_CHOICES
from workbook_routing import WorkbookDestination, annual_destination, december_cutover

bills = Blueprint("bills", __name__)


@bills.route("/bills/<bill_id>/track-debt", methods=["GET", "POST"])
def track_debt(bill_id):
    token_key = "track_debt_token_" + bill_id
    token = session.setdefault(token_key, secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        abort(400)
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                if request.method == "POST":
                    db.execute(update(BillOccurrence).where(BillOccurrence.id == bill_id)
                               .values(name=BillOccurrence.name))
                bill = db.get(BillOccurrence, bill_id)
                if bill is None or bill.kind != "bill" or (bill.bill_schedule and bill.bill_schedule.frequency != "monthly"):
                    abort(404)
                if bill.debt_plan:
                    return redirect(url_for("debts.inventory", debt_id=bill.debt_plan.debt_id), code=303)
                schedule = bill.bill_schedule
                regular = schedule.starting_estimate_cents if schedule else bill.amount_cents
                if request.method == "POST":
                    if request.form.get("confirm") != "yes":
                        raise ValueError("Confirm that this bill is the debt's regular monthly payment.")
                    if schedule is None:
                        if request.form.get("make_monthly") != "yes":
                            raise ValueError("Confirm monthly recurrence to track this one-time bill as a debt.")
                        schedule = enable_monthly_bill(db, bill, regular, confirmed=True)
                    debt = create_debt(db, dict(
                        name=bill.name, debt_type=request.form.get("debt_type", ""),
                        next_due_date=bill.due_date.isoformat(), apr=request.form.get("apr", ""),
                        minimum_payment=request.form.get("minimum_payment", ""),
                        original_amount=request.form.get("original_amount", ""),
                        remaining_term_months=request.form.get("remaining_term_months", ""),
                        interest_method=request.form.get("interest_method", ""),
                        new_purchases_expected="unknown",
                    ), request_key=token)
                    balance = parse_net_cents(request.form.get("balance", ""))
                    if balance is not None:
                        record_debt_balance(db, debt.id, balance,
                            optional_date(request.form.get("balance_date", ""), "balance date"),
                            request.form.get("balance_note", "").strip() or "Lender balance entered when linking the bill.",
                            request_key=token)
                    save_debt_bill_link(db, debt.id, schedule.id, regular, expected_revision=0,
                                        request_key=token, note="Existing bill confirmed as the regular payment.",
                                        confirmed=True)
                    debt_id = debt.id
            if request.method == "POST":
                session.pop(token_key, None)
                return redirect(url_for("debts.inventory", debt_id=debt_id), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
        except IntegrityError:
            error, status = "This bill changed while saving. Reopen it and review the current debt link.", 409
        with session_scope(engine) as db:
            bill = db.get(BillOccurrence, bill_id)
            if bill is None:
                abort(404)
            regular = bill.bill_schedule.starting_estimate_cents if bill.bill_schedule else bill.amount_cents
        values = request.form if request.method == "POST" else {
            "minimum_payment": net_amount_text(bill.amount_cents if bill.amount_confirmed_at else regular),
            "balance_date": date.today().isoformat(),
        }
        return render_template("track_bill_as_debt.html", bill=bill, regular=regular, values=values,
                               token=token, kinds=DEBT_TYPES, money=net_amount_text,
                               today=date.today().isoformat(), error=error), status
    except SQLAlchemyError:
        current_app.logger.exception("Could not link bill to a new debt")
        return "Debt setup is unavailable. Check the database connection.", 503
    finally:
        engine.dispose()


def previous_summary_sheet(config, test_workbook, month):
    previous = month - timedelta(days=1)
    try:
        if test_workbook:
            return test_workbook.worksheet(MONTH_CHOICES[previous.month - 1])
        destination = annual_destination(config, previous)
        return destination.open(open_budget_worksheet, config.get("BUDGET_CREDENTIALS_FILE"))
    except (SpreadsheetNotFound, WorksheetNotFound):
        return None
    except ValueError as invalid:
        if str(invalid).startswith("No budget workbook is configured"):
            return None
        raise


@bills.post("/bills/remember-sheet-name")
def remember_sheet_name():
    payment_id = request.form.get("payment_id", type=int)
    token = session.get("payment_sheet_token" if payment_id else "bill_summary_token")
    if not token or not secrets.compare_digest(token, request.form.get("token", "")):
        abort(400)
    choice = request.form.get("choice")
    schedule_id = request.form.get("schedule_id")
    if choice not in ("remember", "keep") or not schedule_id:
        abort(400)
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        with session_scope(engine) as db:
            changes = category_changes(db, current_app.config, schedule_id=schedule_id)
            change = next((c for c in changes if c["version"] == request.form.get("version")), None)
            if not change:
                return "The category changed. Reload the preview before deciding.", 409
            if choice == "remember":
                model = type(change["schedule"])
                result = db.execute(update(model).where(model.id == schedule_id,
                    model.sheets_category == change["old"]).values(sheets_category=change["new"]))
                if result.rowcount != 1:
                    raise ValueError("Stale default")
            else:
                session["kept_categories"] = (session.get("kept_categories", []) + [change["version"]])[-20:]
    except Exception:
        return "Could not verify the category. Reload the preview and try again.", 503
    finally:
        engine.dispose()
    session["category_decision"] = ("Saved the new category for future payments and monthly setup."
                                    if choice == "remember" else "Kept the existing category for now.")
    if payment_id:
        return redirect(url_for("funding.payment_sheet", payment_id=payment_id), code=303)
    return redirect(url_for("bills.summary_sheets", month=request.form.get("month"),
                            setup=request.form.get("setup")), code=303)


@bills.route("/bills/sheets", methods=["GET", "POST"])
def summary_sheets():
    month_text = request.args.get("month", date.today().strftime("%Y-%m"))
    setup = request.args.get("setup") == "1"
    labels = {"bill":"Bills", "subscription":"Subscriptions", "debt":"Debt", "savings":"Savings"}
    if setup:
        labels = {"opening":"Opening balances", "income":"Income", **labels, "expense":"Expenses"}
    forecast = []
    selected = set(request.args.getlist("section"))
    if not selected and "choose" not in request.args:
        selected = {"opening"} if setup else set(labels)
    if not selected.issubset(labels):
        abort(400)
    try:
        month = date.fromisoformat(month_text + "-01")
        if not 1900 <= month.year < 9999:
            raise ValueError
    except ValueError:
        abort(400)
    token = session.setdefault("bill_summary_token", secrets.token_urlsafe(32))
    config = current_app.config
    if request.method == "POST" and (
        not secrets.compare_digest(token, request.form.get("token", "")) or request.form.get("confirm") != "yes"
    ):
        abort(400)
    engine = create_database_engine(config.get("DATABASE_URL"))
    entries, version, destination, error, status = [], "", None, None, 200
    has_debt_rows = False
    payoff_year = None
    openings, types = [], []
    renames, rename_error = [], False
    try:
        if config.get("SANDBOX_WORKSPACE") and not config.get("SHEETS_TEST_WORKBOOK"):
            raise ValueError("Use the Sheets test workspace to verify a demo workbook.")
        cutoff = december_cutover(config)
        start = cutoff if cutoff and cutoff.replace(day=1) == month else month
        days = monthrange(month.year, month.month)[1] - start.day + 1
        test_workbook = config.get("SHEETS_TEST_WORKBOOK")
        if test_workbook:
            destination = WorkbookDestination(test_workbook.name, MONTH_CHOICES[month.month - 1],
                                              test_workbook.spreadsheet_id)
        else:
            destination = annual_destination(config, start)
            payoff_year = 2027 if destination.month == "DEC 26" else month.year
        # Forecast may materialize estimates. Close without committing the preview transaction.
        with Session(engine) as db:
            if not selected:
                raise ValueError("Select at least one section to preview.")
            if selected.intersection({"bill", "subscription", "debt"}):
                obligations = outgoing_forecast(db, start, days)["rows"]
                forecast.extend(row for row in planned_bill_rows(db, obligations) if row["kind"] in selected)
                if "debt" in selected:
                    forecast.extend(planned_debt_rows(db, obligations, start, start + timedelta(days=days)))
            if "savings" in selected:
                forecast.extend(tracked_savings_rows(db))
            has_debt_rows = any(row["kind"] == "debt" for row in forecast)
            if request.method == "GET" and forecast:
                try:
                    renames = category_changes(db, config, names={row["name"] for row in forecast})
                except Exception:
                    rename_error = True
            if "opening" in selected:
                accounts = list_accounts(db)
                balances = latest_balances(db, before=month)
            if "income" in selected:
                income = income_forecast(db, month, monthrange(month.year, month.month)[1])["rows"]
                wsp_reimbursement = any(source.name.strip().casefold() == "wsp"
                                        for source in list_income_sources(db))
            if "expense" in selected:
                expenses = month_plan(db, month, date.today().replace(day=1))
        with worksheet_write_lock:
            sheet = (test_workbook.worksheet(destination.month) if test_workbook else
                     destination.open(open_budget_worksheet, config.get("BUDGET_CREDENTIALS_FILE")))
            entries, changes, version = bill_summary_preview(sheet, forecast, destination.label)
            income_version = expense_version = ""
            if "opening" in selected:
                openings = opening_balance_rows(sheet, accounts, balances)
            if "income" in selected and (income or wsp_reimbursement):
                income_entries, income_changes, income_version, _ = income_summary_preview(
                    sheet, income, sheet.spreadsheet_id, destination.month,
                    include_wsp_reimbursement=wsp_reimbursement, preserve=True)
                entries.extend(("Income", *entry) for entry in income_entries)
                changes.extend(income_changes)
            if "expense" in selected and expenses:
                expense_changes, expense_entries, expense_version = expense_sheet_preview(
                    sheet, expenses, (sheet.spreadsheet_id, destination.month), preserve=True)
                entries.extend(("Expenses", number, name, None, cents)
                               for number, name, _, cents in expense_entries)
                changes.extend(expense_changes)
            if setup and selected - {"opening", "income"}:
                previous = previous_summary_sheet(config, test_workbook, month)
                if previous is not None:
                    types, type_changes = summary_type_preview(sheet, previous, entries,
                        sections={labels[key] for key in selected})
                    changes.extend(type_changes)
            version = sha256(json.dumps([destination.workbook_id, destination.month, month_text, setup,
                sorted(selected), version, income_version, expense_version, openings, types]).encode()).hexdigest()
            if request.method == "POST":
                if version != request.form.get("version"):
                    raise ValueError("The preview changed. Review the latest rows before filling the summaries.")
                opening_changes = opening_balance_changes(openings, request.form) if setup else []
                changes.extend(opening_changes)
                if not changes:
                    raise ValueError("No summary changes to save.")
                sheet.batch_update(changes, raw=True)
                session["bill_summary_message"] = (
                    f"Saved {len(entries) + len(opening_changes)} summary rows in {destination.label}."
                    + (f" Carried forward {len(types)} Type values." if types else "")
                )
                return redirect(url_for("bills.summary_sheets", month=month_text,
                                        setup="1" if setup else None, section=sorted(selected)), code=303)
    except ValueError as invalid:
        error, status = str(invalid), 400
    except Exception as unavailable:
        current_app.logger.warning("Monthly summaries unavailable (%s)", type(unavailable).__name__)
        error, status = "Could not confirm the Sheets operation. Check access and reload the preview.", 503
    finally:
        engine.dispose()
    return render_template("bill_summary_sheet.html", month_text=month_text, destination=destination,
                           entries=entries, token=token, version=version, error=error,
                           has_debt_rows=has_debt_rows, payoff_year=payoff_year,
                           rollovers=[r for r in forecast if r.get("rollover")],
                           setup=setup, openings=openings, types=types, values=request.form, labels=labels, selected=selected,
                           renames=renames, rename_error=rename_error,
                           message=session.pop("bill_summary_message", None), money=net_amount_text), status


@bills.route("/bills/<bill_id>/payment-fee", methods=["GET", "POST"])
def payment_fee(bill_id):
    token = session.setdefault("bill_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen Bills and try again.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error = None
    try:
        with session_scope(engine) as db:
            if request.method == "POST":
                db.execute(update(PaymentAccount).values(name=PaymentAccount.name))
            bill = db.get(BillOccurrence, bill_id)
            if bill is None:
                abort(404)
            setting = bill
            if bill.bill_schedule_id:
                setting = db.get(BillSchedule, bill.bill_schedule_id)
            elif bill.subscription_schedule_id:
                setting = db.get(SubscriptionSchedule, bill.subscription_schedule_id)
            saved_fee = net_amount_text(setting.default_fee_cents)
            fee = request.form.get("fee", saved_fee)
            autopay = setting.autopay
            if request.method == "POST":
                try:
                    if request.form.get("previous_fee") != saved_fee:
                        raise ValueError("The default fee changed. Review the current setting before saving again.")
                    previous_autopay = request.form.get("previous_autopay")
                    if previous_autopay is not None and previous_autopay != ("yes" if autopay else "no"):
                        raise ValueError("Autopay changed. Review the current setting before saving again.")
                    if previous_autopay is not None:
                        autopay = request.form.get("autopay") == "yes"
                    amount = parse_net_cents(fee)
                    if amount is None:
                        raise ValueError("Enter the default fee, including zero.")
                    setting.default_fee_cents = amount
                    setting.autopay = autopay
                except ValueError as invalid:
                    error = str(invalid)
        if request.method == "POST" and not error:
            return redirect(url_for("bills.index"), code=303)
        return render_template("bill_payment_fee.html", name=setting.name, fee=fee,
                               saved_fee=saved_fee, autopay=autopay, saved_autopay=setting.autopay,
                               token=token, error=error), 400 if error else 200
    except SQLAlchemyError:
        current_app.logger.exception("Bill payment fee unavailable")
        return render_template("bills.html", unavailable=True), 503
    finally:
        engine.dispose()


@bills.route("/bills", methods=["GET", "POST"])
@bills.route("/bills/<bill_id>/edit", methods=["GET", "POST"])
def index(bill_id=None):
    view = request.args.get("view", "overview")
    if view not in ("overview", "bills", "subscriptions", "occurrences"):
        abort(404)
    token = session.setdefault("bill_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen Bills and try again.", 400
    error = None
    status = 200
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    imported_values = {}
    try:
        try:
            with session_scope(engine) as db:
                editing = db.get(BillOccurrence, bill_id) if bill_id else None
                if bill_id and editing is None:
                    abort(404)
                if request.method == "POST":
                    try:
                        due = date.fromisoformat(request.form.get("due_date", ""))
                    except ValueError:
                        raise ValueError("Enter a valid bill due date (YYYY-MM-DD).") from None
                    raw_buffer = request.form.get("funding_buffer_days", "").strip()
                    try:
                        buffer_days = int(raw_buffer) if raw_buffer else 3
                    except ValueError:
                        raise ValueError("Funding buffer must be a nonnegative whole number of calendar days.") from None
                    amount = parse_net_cents(request.form.get("amount", ""))
                    if amount is None:
                        raise ValueError("Bill amount is required.")
                    fields = dict(name=request.form.get("name", ""), amount_cents=amount,
                                  due_date=due, funding_buffer_days=buffer_days,
                                  kind=request.form.get("kind", "bill"),
                                  payment_account_id=request.form.get("payment_account_id", "") or None)
                    if editing:
                        update_bill(db, editing, **fields)
                    else:
                        created = create_bill(db, **fields)
                        recurrence = request.form.get("recurrence", "once")
                        if recurrence != "once":
                            if created.kind == "bill":
                                enable_monthly_bill(db, created, amount, confirmed=True, frequency=recurrence)
                            else:
                                configure_schedule(db, created, recurrence, amount, due, confirmed=True)
                else:
                    from_import = request.args.get("from_import", type=int)
                    if not editing and from_import is not None:
                        bank_row = db.get(ImportRow, from_import)
                        if bank_row is None or not bank_row.bank_posted:
                            abort(404)
                        item = evidence(bank_row)
                        movement = db.get(ImportMovement, bank_row.movement_id) if bank_row.movement_id else None
                        if item["amount"] is None or item["amount"] >= 0 or (movement and movement.kind != "transaction"):
                            abort(404)
                        imported_values = dict(name=item["description"][:200],
                                               amount=net_amount_text(-item["amount"]),
                                               payment_account_id=db.get(ImportBatch, bank_row.batch_id).account_id)
                    records = list_bills(db)
                    accounts = list_accounts(db)
                    schedules = list(db.scalars(select(SubscriptionSchedule).order_by(SubscriptionSchedule.name)))
                    representatives = {r.subscription_schedule_id: r.id for r in records if r.subscription_schedule_id}
            if request.method == "POST":
                return redirect(url_for("bills.index"), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
            with session_scope(engine) as db:
                editing = db.get(BillOccurrence, bill_id) if bill_id else None
                records = list_bills(db)
                accounts = list_accounts(db)
                schedules = list(db.scalars(select(SubscriptionSchedule).order_by(SubscriptionSchedule.name)))
                representatives = {r.subscription_schedule_id: r.id for r in records if r.subscription_schedule_id}
        values = request.form if request.method == "POST" else imported_values
        if editing and request.method == "GET":
            values = dict(name=editing.name, amount=net_amount_text(editing.amount_cents),
                          due_date=editing.due_date.isoformat(), funding_buffer_days=str(editing.funding_buffer_days),
                          kind=editing.kind, payment_account_id=editing.payment_account_id or "")
        display_rows = records if view == "occurrences" else compact_bill_rows(records, date.today())
        return render_template("bills.html", bills=display_rows, view=view, token=token, error=error,
                               values=values, editing=editing, accounts=accounts,
                               covering_bills={r.id: r.name for r in records if r.kind == "bill"},
                               schedules=schedules, representatives=representatives,
                               amount_basis_text=amount_basis_text,
                               net_amount_text=net_amount_text), status
    except SQLAlchemyError:
        current_app.logger.exception("Bill database unavailable")
        return render_template("bills.html", unavailable=True), 503
    finally:
        engine.dispose()


def billing_month(value):
    try:
        if len(value) == 7:
            return date.fromisoformat(value + "-01")
    except ValueError:
        pass
    raise ValueError("Choose a valid billing month (YYYY-MM).")


@bills.route("/bills/<bill_id>/monthly", methods=["GET", "POST"])
def monthly(bill_id):
    token_key = "monthly_bill_token_" + bill_id
    token = session.setdefault(token_key, secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen monthly bill history.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                record = db.get(BillOccurrence, bill_id)
                if record is None or record.kind != "bill":
                    abort(404)
                saved = db.get(BillSchedule, record.bill_schedule_id) if record.bill_schedule_id else None
                if request.method == "POST":
                    action = request.form.get("action")
                    if action == "convert_subscription":
                        if saved is None:
                            raise ValueError("Use Edit to change the type of a one-time bill.")
                        convert_bill_schedule(db, record, saved, confirmed=request.form.get("confirm_convert") == "yes")
                    elif action == "rename":
                        if saved is None:
                            raise ValueError("Use Edit to rename a one-time bill.")
                        rename_bill_schedule(db, saved, request.form.get("name", ""),
                                             request.form.get("previous_name", ""))
                    elif action == "edit_schedule":
                        if saved is None:
                            raise ValueError("Use Edit to change a one-time bill.")
                        try:
                            due_day = int(request.form.get("due_day", ""))
                            previous_day = int(request.form.get("previous_due_day", ""))
                        except ValueError:
                            raise ValueError("Enter a due day from 1 to 31.") from None
                        edit_bill_schedule(db, saved, due_day, request.form.get("payment_account_id") or None,
                                           previous_day, request.form.get("previous_payment_account_id") or None)
                    elif saved is None:
                        enable_monthly_bill(db, record, parse_net_cents(request.form.get("starting_estimate", "")),
                                            confirmed=request.form.get("confirm") == "yes",
                                            frequency=request.form.get("frequency", "monthly"))
                    elif action == "stop_recurrence":
                        month = billing_month(request.form.get("last_owed_month", ""))
                        previous = request.form.get("previous_last_owed_month", "")
                        stop_bill_schedule(db, saved, month, billing_month(previous) if previous else None,
                                           confirmed=request.form.get("confirm_stop") == "yes")
                    else:
                        month = billing_month(request.form.get("month", ""))
                        confirm_month_amount(db, saved, month, parse_net_cents(request.form.get("amount", "")),
                                             confirmed=request.form.get("confirm") == "yes",
                                             existing_bill_id=request.form.get("existing_bill_id") or None)
            if request.method == "POST":
                session.pop(token_key, None)
                if action == "convert_subscription":
                    return redirect(url_for("bills.recurrence", bill_id=bill_id), code=303)
                if action == "rename":
                    return redirect(url_for("bills.index"), code=303)
                if action == "edit_schedule":
                    return redirect(url_for("bills.index", _anchor=f"bill-{bill_id}"), code=303)
                return redirect(url_for("bills.monthly", bill_id=bill_id), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
        with session_scope(engine) as db:
            record = db.get(BillOccurrence, bill_id)
            saved = db.get(BillSchedule, record.bill_schedule_id) if record.bill_schedule_id else None
            charges = list(db.scalars(select(BillOccurrence).where(
                BillOccurrence.bill_schedule_id == saved.id).order_by(BillOccurrence.bill_month))) if saved else []
            unlinked = list(db.scalars(select(BillOccurrence).where(
                BillOccurrence.kind == "bill", BillOccurrence.bill_schedule_id.is_(None)
            ).order_by(BillOccurrence.due_date, BillOccurrence.name))) if saved else []
            payments = recurring_payment_history(db, saved) if saved else []
            accounts = list_accounts(db) if saved else []
        values = request.form if request.method == "POST" else dict(
            starting_estimate=net_amount_text(record.amount_cents), month=date.today().strftime("%Y-%m"))
        return render_template("monthly_bill.html", record=record, saved=saved, charges=charges,
                               unlinked=unlinked, values=values, token=token, error=error, payments=payments,
                               accounts=accounts,
                               net_amount_text=net_amount_text, amount_basis_text=amount_basis_text), status
    except SQLAlchemyError:
        current_app.logger.exception("Monthly bill database unavailable")
        return render_template("bills.html", unavailable=True), 503
    finally:
        engine.dispose()


@bills.route("/bills/<bill_id>/subscription", methods=["GET", "POST"])
def subscription(bill_id):
    token_key = "subscription_token_" + bill_id
    if request.method == "GET":
        session[token_key] = secrets.token_urlsafe(32)
    token = session.get(token_key)
    if request.method == "POST" and (not token or not secrets.compare_digest(token, request.form.get("token", ""))):
        return "Form expired. Reopen Subscription settings and try again.", 400
    error, status = None, 200
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        try:
            with session_scope(engine) as db:
                record = db.get(BillOccurrence, bill_id)
                if record is None or record.kind != "subscription":
                    abort(404)
                if record.subscription_schedule_id:
                    return redirect(url_for("bills.recurrence", bill_id=bill_id), code=303)
                parents = [r for r in list_bills(db) if r.kind == "bill"]
                if request.method == "POST":
                    state = request.form.get("state", "")
                    amount, due = None, None
                    if state == "active":
                        amount = parse_net_cents(request.form.get("amount", ""))
                        try:
                            due = date.fromisoformat(request.form.get("due_date", ""))
                        except ValueError:
                            raise ValueError("Confirm a valid next charge date.") from None
                    responsibility = request.form.get("charge_responsibility")
                    set_subscription_state(
                        db, record, state,
                        charge_is_owed={"owed": True, "not_owed": False}.get(responsibility),
                        covered_by_bill_id=request.form.get("covered_by_bill_id") or None,
                        confirm_no_charge=request.form.get("confirm_no_charge") == "yes",
                        amount_cents=amount, due_date=due,
                        confirm_activation=request.form.get("confirm_activation") == "yes",
                        coverage_label=request.form.get("coverage_label"),
                    )
            if request.method == "POST":
                session.pop(token_key, None)
                return redirect(url_for("bills.index"), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
            with session_scope(engine) as db:
                record = db.get(BillOccurrence, bill_id)
                parents = [r for r in list_bills(db) if r.kind == "bill"]
        values = request.form if request.method == "POST" else dict(
            state=record.subscription_state, charge_responsibility="owed" if record.charge_is_owed else "not_owed",
            covered_by_bill_id=record.covered_by_bill_id or "", amount=net_amount_text(record.amount_cents),
            due_date=record.due_date.isoformat(), coverage_label=record.coverage_label or "")
        return render_template("subscription_settings.html", record=record, parents=parents,
                               values=values, token=token, error=error), status
    except SQLAlchemyError:
        current_app.logger.exception("Subscription settings unavailable")
        return render_template("bills.html", unavailable=True), 503
    finally:
        engine.dispose()


@bills.route("/bills/<bill_id>/recurrence", methods=["GET", "POST"])
def recurrence(bill_id):
    token = session.setdefault("recurrence_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen recurrence settings.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                record = db.get(BillOccurrence, bill_id)
                if record is None or record.kind != "subscription":
                    abort(404)
                saved = db.get(SubscriptionSchedule, record.subscription_schedule_id) if record.subscription_schedule_id else None
                if request.method == "POST":
                    try:
                        anchor = date.fromisoformat(request.form.get("anchor_date", ""))
                    except ValueError:
                        raise ValueError("Enter a valid first or next charge date.") from None
                    try:
                        buffer_days = int(request.form.get("funding_buffer_days", "3"))
                    except ValueError:
                        raise ValueError("Funding buffer must be a nonnegative whole number.") from None
                    configure_schedule(db, record, request.form.get("frequency"),
                                       parse_net_cents(request.form.get("amount", "")), anchor,
                                       first_out_of_pocket=request.form.get("first_out_of_pocket") == "yes",
                                       state=request.form.get("state", "active"),
                                       coverage_label=request.form.get("coverage_label"),
                                       covered_by_bill_id=request.form.get("covered_by_bill_id") or None,
                                       confirmed=request.form.get("confirm") == "yes",
                                       name=request.form.get("name", saved.name if saved else record.name),
                                       funding_buffer_days=buffer_days,
                                       payment_account_id=request.form.get("payment_account_id", saved.payment_account_id if saved else record.payment_account_id) or None)
            if request.method == "POST":
                session.pop("recurrence_form_token", None)
                return redirect(url_for("bills.index"), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
        with session_scope(engine) as db:
            record = db.get(BillOccurrence, bill_id)
            saved = db.get(SubscriptionSchedule, record.subscription_schedule_id) if record.subscription_schedule_id else None
            parents = [r for r in list_bills(db) if r.kind == "bill"]
            accounts = list_accounts(db)
        values = request.form if request.method == "POST" else dict(
            frequency=saved.frequency if saved else "monthly", state=saved.state if saved else record.subscription_state,
            first_out_of_pocket="yes" if saved and saved.first_out_of_pocket else "",
            amount=net_amount_text(saved.amount_cents if saved else record.amount_cents),
            anchor_date=(saved.anchor_date if saved else record.due_date).isoformat(),
            coverage_label=(saved.coverage_label if saved else record.coverage_label) or "",
            covered_by_bill_id=(saved.covered_by_bill_id if saved else record.covered_by_bill_id) or "",
            name=saved.name if saved else record.name,
            funding_buffer_days=str(saved.funding_buffer_days if saved else record.funding_buffer_days),
            payment_account_id=(saved.payment_account_id if saved else record.payment_account_id) or "")
        return render_template("subscription_recurrence.html", record=record, saved=saved, parents=parents,
                               values=values, token=token, error=error, accounts=accounts), status
    except SQLAlchemyError:
        current_app.logger.exception("Subscription recurrence unavailable")
        return render_template("bills.html", unavailable=True), 503
    finally:
        engine.dispose()
