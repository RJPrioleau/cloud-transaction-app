"""Draft calendar interface; database access is limited to calendar requests."""
from datetime import date
import calendar as year_calendar
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from gspread.exceptions import GSpreadException
from google.auth.exceptions import GoogleAuthError
from sqlalchemy.exc import SQLAlchemyError

from budget_sheet import open_budget_worksheet, worksheet_write_lock
from database import create_database_engine, session_scope
from income_deposits import received_deposits
from income_summary_sheet import income_summary_preview
from income_models import IncomeSource, OfficialPayDate
from project_income import FEDERAL_FIELDS, MONEY_FIELDS, active_project, project_plans, save_project, wage_estimate
from subscription_repository import outgoing_forecast
from monthly_bill_repository import amount_basis_text
from transaction_processor import MONTH_CHOICES
from income_repository import (
    create_income_source, create_official_pay_date,
    list_income_sources, list_official_pay_dates,
    parse_net_cents, net_amount_text, expected_net_cents,
    income_forecast,
)

income = Blueprint("income", __name__)


@income.route("/income/forecast/sheets", methods=["GET", "POST"])
def forecast_sheets():
    months = MONTH_CHOICES
    year_text = request.args.get("year", str(date.today().year))
    month = request.args.get("month", months[date.today().month - 1])
    if not year_text.isascii() or not year_text.isdecimal() or len(year_text) != 4:
        abort(400)
    year = int(year_text)
    months = ["DEC 26", *months] if year == 2027 else months
    if not 1900 <= year < 9999 or month not in months:
        abort(400)
    token = session.setdefault("income_summary_token", secrets.token_urlsafe(32))
    if request.method == "POST" and (not secrets.compare_digest(token, request.form.get("token", ""))
                                     or request.form.get("confirm") != "yes"):
        abort(400)
    entries, version, error, status, written = [], "", None, 200, 0
    duplicate_descriptions = False
    if request.args.get("month"):
        workbook_id = current_app.config.get("BUDGET_WORKBOOK_IDS", {}).get(year_text)
        test_workbook = current_app.config.get("SHEETS_TEST_WORKBOOK")
        try:
            if current_app.config.get("SANDBOX_WORKSPACE"):
                if test_workbook is None:
                    raise ValueError("Use the Sheets test app to preview a test workbook.")
                if month == "DEC 26":
                    raise ValueError("DEC 26 is available in the configured 2027 workbook.")
                workbook_id = test_workbook.spreadsheet_id
            if not workbook_id:
                raise ValueError(f"Configure BUDGET_SPREADSHEET_ID_{year} to use this workbook.")
            if month == "DEC 26":
                start = date(2026, 12, 1)
                days = (date(2027, 1, 1) - start).days
            else:
                number = MONTH_CHOICES.index(month) + 1
                start = date(year, number, 1)
                days = year_calendar.monthrange(year, number)[1]
            engine = create_database_engine(current_app.config.get("DATABASE_URL"))
            try:
                with session_scope(engine) as db:
                    forecast_rows = income_forecast(db, start, days)["rows"] if days > 0 else []
            finally:
                engine.dispose()
            with worksheet_write_lock:
                sheet = (test_workbook.worksheet(month) if test_workbook else open_budget_worksheet(
                    current_app.config.get("BUDGET_CREDENTIALS_FILE"), None, month, spreadsheet_id=workbook_id))
                entries, changes, version, duplicate_descriptions = income_summary_preview(
                    sheet, forecast_rows, workbook_id, month)
                if request.method == "POST":
                    if version != request.form.get("version") or not changes:
                        raise ValueError("The preview changed. Review the current entries before saving.")
                    sheet.batch_update(changes, raw=True)
                    written, entries = len(entries), []
                    session.pop("income_summary_token", None)
        except ValueError as invalid:
            error, status = str(invalid), 400
        except (GSpreadException, GoogleAuthError, OSError, SQLAlchemyError) as unavailable:
            current_app.logger.warning("Income Summary unavailable (%s)", type(unavailable).__name__)
            error, status = "Check the workbook access, month tab, and local configuration, then reload the preview.", 503
    return render_template("income_summary_sheet.html", months=months, month=month, year=year,
                           entries=entries, version=version, token=token, error=error, written=written,
                           duplicate_descriptions=duplicate_descriptions,
                           reviewed=bool(request.args.get("month")), money=net_amount_text), status


@income.route("/income/<source_id>/project", methods=["GET", "POST"])
def project(source_id):
    token = session.setdefault("income_form_token", secrets.token_urlsafe(32))
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error = None
    invalid_field = None
    fields = MONEY_FIELDS | FEDERAL_FIELDS
    try:
        if request.method == "POST":
            if not secrets.compare_digest(token, request.form.get("token", "")):
                abort(400)
            try:
                effective = calendar_date("effective_from", required=True)
                first = calendar_date("per_diem_first_date")
                values = {}
                for field, label in fields.items():
                    try:
                        values[field] = parse_net_cents(request.form.get(field, ""))
                    except ValueError:
                        invalid_field = field
                        raise ValueError(
                            f"{label} needs a nonnegative number with up to two decimal places. "
                            "Enter digits and a decimal point only."
                        ) from None
                try:
                    days = int(request.form.get("per_diem_days", ""))
                except ValueError:
                    raise ValueError("Enter zero to seven eligible per diem days per week.") from None
                with session_scope(engine) as db:
                    if db.get(IncomeSource, source_id) is None:
                        abort(404)
                    save_project(db, source_id, effective, values, days, first)
                session.pop("income_form_token", None)
                return redirect(url_for("income.project", source_id=source_id, effective=effective), code=303)
            except ValueError as invalid:
                error = str(invalid)
        with session_scope(engine) as db:
            source = db.get(IncomeSource, source_id)
            if source is None:
                abort(404)
            plans = project_plans(db, source_id)
        selected = next((plan for plan in plans if str(plan.effective_from) == request.args.get("effective")),
                        plans[0] if plans else None)
        values = request.form if error else {
            field: net_amount_text(getattr(selected, field)) if selected else "" for field in fields}
        if not error:
            values.update(effective_from=selected.effective_from if selected else date.today(),
                          per_diem_days=selected.per_diem_days if selected else 0,
                          per_diem_first_date=(selected.per_diem_first_date or "") if selected else "")
        return render_template("income_project.html", source=source, plans=plans, values=values,
                               fields=fields, federal_fields=FEDERAL_FIELDS,
                               estimate=wage_estimate(selected) if selected else None,
                               weekly_per_diem=selected.per_diem_daily * selected.per_diem_days if selected else None,
                               token=token, error=error, invalid_field=invalid_field,
                               money=net_amount_text), 400 if error else 200
    except SQLAlchemyError as unavailable:
        current_app.logger.error("Project income unavailable (%s)", type(unavailable).__name__)
        return "Project income is unavailable. Check the database connection and migration status.", 503
    finally:
        engine.dispose()

@income.route("/income/forecast", methods=["GET", "POST"])
def forecast():
    # Reserve the static path so POST cannot match /income/<source_id>.
    if request.method == "POST":
        abort(405)
    raw_days = request.args.get("days", "90")
    try:
        days = int(raw_days)
        if not 1 <= days <= 365:
            raise ValueError
    except ValueError:
        return render_template(
            "income_forecast.html", projection=None, days=raw_days,
            error="Choose a whole number of days from 1 to 365.",
        ), 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        with session_scope(engine) as db:
            projection = income_forecast(db, date.today(), days)
            outgoing = outgoing_forecast(db, projection['start'], days)
        return render_template("income_forecast.html", projection=projection, outgoing=outgoing, days=days, net_amount_text=net_amount_text, amount_basis_text=amount_basis_text)
    except SQLAlchemyError:
        current_app.logger.exception("Income forecast database unavailable")
        return render_template("income_calendar.html", unavailable=True), 503
    finally:
        engine.dispose()


@income.route("/income/<source_id>/paydates", methods=["GET", "POST"])
def select_paydates(source_id):
    token = session.setdefault("income_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(
        token, request.form.get("token", "")
    ):
        return "Form expired. Reopen the income calendar and try again.", 400
    try:
        year = int(request.values.get("year", date.today().year))
        if not 1 <= year <= 9999:
            raise ValueError
    except (ValueError, TypeError):
        return "Choose a year from 1 to 9999.", 400

    selected = set(request.form.getlist("pay_dates"))
    error = None
    status = 200
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        with session_scope(engine) as db:
            source = db.get(IncomeSource, source_id)
            if source is None:
                abort(404)
            existing = {item.official_pay_date for item in list_official_pay_dates(db, source_id)}
            if request.method == "POST":
                try:
                    if not selected:
                        raise ValueError("Select at least one pay date.")
                    try:
                        parsed = {date.fromisoformat(value) for value in selected}
                    except ValueError:
                        raise ValueError("Select valid calendar dates.") from None
                    if any(day.year != year for day in parsed):
                        raise ValueError("Select dates within the displayed year.")
                except ValueError as invalid:
                    error = str(invalid)
                    status = 400
                else:
                    for day in sorted(parsed - existing):
                        create_official_pay_date(db, source_id, day)
        if request.method == "POST" and not error:
            return redirect(url_for("income.select_paydates", source_id=source_id, year=year), code=303)
        months = [
            (year_calendar.month_name[month], [
                [date(year, month, day) if day else None for day in week]
                for week in year_calendar.Calendar(firstweekday=6).monthdayscalendar(year, month)
            ]) for month in range(1, 13)
        ]
        return render_template(
            "income_year.html", source=source, year=year, months=months,
            existing=existing, selected=selected, token=token, error=error,
        ), status
    except SQLAlchemyError:
        current_app.logger.exception("Income calendar database unavailable")
        return render_template("income_calendar.html", unavailable=True), 503
    finally:
        engine.dispose()


def calendar_date(field, required=False):
    value = request.form.get(field, "").strip()
    if not value and not required:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Enter a valid calendar date (YYYY-MM-DD).") from None


@income.route("/income", methods=["GET", "POST"])
@income.route("/income/<source_id>", methods=["GET", "POST"])
def calendar(source_id=None):
    token = session.setdefault("income_form_token", secrets.token_urlsafe(32))
    error = None
    status = 200
    if request.method == "POST" and not secrets.compare_digest(
        token, request.form.get("token", "")
    ):
        return "Form expired. Reopen the income calendar and try again.", 400

    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        try:
            with session_scope(engine) as db:
                source = db.get(IncomeSource, source_id) if source_id else None
                if source_id and source is None:
                    abort(404)
                if request.method == "POST":
                    if source is None:
                        created = create_income_source(db, request.form.get("name", ""))
                        destination = created.id
                    else:
                        action = request.form.get("action", "add_date")
                        if action == "set_default":
                            source.expected_net_cents = parse_net_cents(request.form.get("expected_net", ""))
                        elif action == "set_override":
                            payday = db.get(OfficialPayDate, request.form.get("payday_id", ""))
                            if payday is None or payday.income_source_id != source.id:
                                abort(404)
                            payday.expected_net_override_cents = parse_net_cents(request.form.get("expected_net", ""))
                        elif action == "add_date":
                            create_official_pay_date(
                                db, source.id, calendar_date("official_pay_date", required=True),
                                calendar_date("pay_period_start"), calendar_date("pay_period_end"),
                                request.form.get("source_reference"),
                            )
                        else:
                            raise ValueError("Choose a valid income action.")
                        destination = source.id
                else:
                    sources = list_income_sources(db)
                    dates = list_official_pay_dates(db, source_id) if source else []
                    deposits = received_deposits(db, source_id) if source else []
                    plans = project_plans(db, source_id) if source else []
            if request.method == "POST":
                return redirect(url_for("income.calendar", source_id=destination), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
            with session_scope(engine) as db:
                source = db.get(IncomeSource, source_id) if source_id else None
                sources = list_income_sources(db)
                dates = list_official_pay_dates(db, source_id) if source else []
                deposits = received_deposits(db, source_id) if source else []
                plans = project_plans(db, source_id) if source else []
        return render_template(
            "income_calendar.html", sources=sources, source=source, dates=dates, deposits=deposits,
            token=token, error=error, values=request.form,
            net_amount_text=net_amount_text, expected_net_cents=expected_net_cents, plans=plans,
            paydays={day.id: day for day in dates}, active_project=active_project,
        ), status
    except SQLAlchemyError:
        current_app.logger.exception("Income calendar database unavailable")
        return render_template("income_calendar.html", unavailable=True), 503
    finally:
        engine.dispose()
