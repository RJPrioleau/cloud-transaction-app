"""Manage saved expense targets and preview their Sheets updates."""
from datetime import date
from decimal import Decimal
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from google.auth.exceptions import GoogleAuthError
from gspread.exceptions import GSpreadException
from requests.exceptions import RequestException
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from budget_sheet import open_budget_worksheet, worksheet_write_lock
from database import create_database_engine, session_scope
from expense_budget import (expense_actuals, expense_sheet_preview, month_plan, next_month,
                            prior_months, suggested_target, validate_expense_category)
from expense_models import ExpenseCategory, ExpenseTarget
from income_repository import net_amount_text, parse_net_cents
from workbook_routing import annual_destination, december_cutover


expenses = Blueprint("expenses", __name__)
SHEET_ERRORS = (GSpreadException, GoogleAuthError, OSError, RequestException)


def open_month(month):
    config = current_app.config
    if config.get("SANDBOX_WORKSPACE"):
        raise ValueError("Expense categories can be tested locally in the sandbox. Sheets access uses the main app.")
    cutoff = december_cutover(config)
    routing_date = cutoff if cutoff and month == cutoff.replace(day=1) else month
    destination = annual_destination(config, routing_date)
    return destination.open(open_budget_worksheet, config.get("BUDGET_CREDENTIALS_FILE")), destination


def required_amount(field):
    amount = parse_net_cents(request.form.get(field, ""))
    if amount is None:
        raise ValueError("Enter a planned amount, or use zero to track spending without a target.")
    return amount


def save_budget(db, action, month, current):
    if action == "add":
        name = request.form.get("name", "").strip()
        key = validate_expense_category(name)
        if db.scalar(select(ExpenseCategory).where(ExpenseCategory.match_name == key)):
            raise ValueError("That category already exists. Use its starting budget controls.")
        db.add(ExpenseCategory(name=name, match_name=key, default_cents=required_amount("amount"),
                               starts_month=current))
    elif action in ("default", "retire", "restore"):
        category_id = request.form.get("category", type=int)
        category = db.get(ExpenseCategory, category_id) if category_id else None
        if category is None:
            raise ValueError("Choose an existing expense category.")
        if action == "default":
            category.default_cents = required_amount("amount")
        elif action == "retire":
            category.retired_month = category.retired_month or next_month(current)
        else:
            category.retired_month = None
    elif action == "save_month" and month >= current:
        plan = month_plan(db, month, current)
        if not plan:
            raise ValueError("Add an expense category before saving a month.")
        for category, saved in plan:
            amount = required_amount(f"target_{category.id}")
            if saved is None:
                db.add(ExpenseTarget(category_id=category.id, month=month, planned_cents=amount))
            else:
                saved.planned_cents = amount
    else:
        raise ValueError("Choose an available budget action.")


@expenses.route("/expenses", methods=["GET", "POST"])
def index():
    current = date.today().replace(day=1)
    month_text = request.args.get("month", current.strftime("%Y-%m"))
    try:
        month = date.fromisoformat(month_text + "-01")
        if not 1901 <= month.year <= 9998:
            raise ValueError
    except ValueError:
        abort(400)
    token = session.setdefault("expense_budget_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        abort(400)
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    status, error = 200, None
    display, version, destination_label = [], "", ""
    actuals, histories = {}, []
    actual_error = None
    sheet_checked = False
    values = {}
    action = request.form.get("action", "")
    view = request.args.get("view", "")
    reduction_text = request.args.get("reduction", "5")
    try:
        try:
            if request.method == "POST" and action != "write_sheet":
                with session_scope(engine) as db:
                    save_budget(db, action, month, current)
                session["expense_budget_message"] = "Monthly targets saved." if action == "save_month" else "Categories updated."
                return redirect(url_for("expenses.index", month=month_text), code=303)
            if view == "actuals":
                hundredths = parse_net_cents(reduction_text)
                if hundredths is None or hundredths > 10000:
                    raise ValueError("Enter a reduction from 0 to 100 percent.")
                reduction = Decimal(hundredths) / 100
                try:
                    actuals = expense_actuals(open_month(month)[0])
                except (ValueError, *SHEET_ERRORS):
                    actual_error = "Actual spending for this month could not be read from Sheets."
                cutoff = december_cutover(current_app.config)
                for previous in prior_months(month):
                    if previous >= current or (cutoff and cutoff.day > 1 and previous == cutoff.replace(day=1)):
                        histories.append({})
                    else:
                        try:
                            histories.append(expense_actuals(open_month(previous)[0]))
                        except (ValueError, *SHEET_ERRORS):
                            histories.append({})
            if view == "sheet" or action == "write_sheet":
                if month < current:
                    raise ValueError("Choose this month or a future month to update its Expenses Summary.")
                with worksheet_write_lock, session_scope(engine) as db:
                    plan = month_plan(db, month, current)
                    if not plan or any(target is None for _, target in plan):
                        raise ValueError("Save the monthly targets before previewing the Expenses Summary.")
                    sheet, destination = open_month(month)
                    destination_label = destination.label
                    changes, display, version = expense_sheet_preview(
                        sheet, plan, (destination.workbook_id, destination.label))
                    sheet_checked = True
                    if request.method == "POST":
                        if (action != "write_sheet" or request.form.get("confirm") != "yes"
                                or version != request.form.get("version") or not changes):
                            raise ValueError("Review and confirm the current Sheets preview before applying it.")
                        sheet.batch_update(changes, raw=True)
                        session["expense_budget_message"] = f"Expenses Summary updated for {destination.label}."
                        return redirect(url_for("expenses.index", month=month_text), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
            if action == "save_month":
                values = request.form
        except SHEET_ERRORS as unavailable:
            current_app.logger.warning("Expense workbook unavailable (%s)", type(unavailable).__name__)
            error, status = "The Sheets operation could not be confirmed. Reload the preview to check the workbook.", 503
        with session_scope(engine) as db:
            categories = db.scalars(select(ExpenseCategory).order_by(ExpenseCategory.id)).all()
            plan = month_plan(db, month, current)
        rows = []
        for category, saved in plan:
            actual = actuals.get(category.match_name)
            planned = saved.planned_cents if saved else category.default_cents
            suggestion = suggested_target([period.get(category.match_name) for period in histories], reduction) if histories else None
            rows.append(dict(category=category, planned=planned, actual=actual, suggestion=suggestion,
                             entered=values.get(f"target_{category.id}", net_amount_text(planned))))
        return render_template("expense_budget.html", rows=rows, categories=categories, current=current,
                               month=month, month_text=month_text, reduction=reduction_text, token=token,
                               display=display, version=version, destination=destination_label, error=error,
                               actual_error=actual_error, show_actuals=view == "actuals", sheet_checked=sheet_checked,
                               message=session.pop("expense_budget_message", None), money=net_amount_text), status
    except SQLAlchemyError as unavailable:
        current_app.logger.warning("Expense budgets unavailable (%s)", type(unavailable).__name__)
        return "Expense budgets are unavailable. Check the database and migration status.", 503
    finally:
        engine.dispose()
