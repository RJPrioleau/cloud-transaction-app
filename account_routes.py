"""Manual account/vault setup and balance history; no bank connection."""
from datetime import date
from hashlib import sha256
from pathlib import Path
import secrets
from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for
from sqlalchemy.exc import SQLAlchemyError
from account_models import PaymentAccount, AccountFundingChange, AccountTransfer
from sqlalchemy import select, or_, func
from sqlalchemy.orm import Session
from account_repository import (create_account, delete_account, rename_account, list_accounts, update_account,
                                record_balance, balance_history, latest_balances,
                                change_funding_policy, funding_overview, set_aside_totals, active_bill_commitments)
from database import create_database_engine, session_scope
from income_repository import parse_net_cents, net_amount_text
from transfer_repository import record_transfer
from movement_review import MAX_BYTES, read_movement_csv, identify_file_account, build_movement_preview
from import_models import ImportRow

accounts = Blueprint("accounts", __name__)


@accounts.route("/imports/review", methods=["GET", "POST"])
def movement_review():
    token = session.setdefault("movement_review_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen CSV movement preview.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status, preview, filename = None, 200, None, ""
    try:
        with Session(engine, autoflush=False) as db:
            records = list_accounts(db)
            if request.method == "POST":
                try:
                    uploaded = request.files.get("file")
                    if uploaded is None or not uploaded.filename:
                        raise ValueError("Choose a CSV export to preview.")
                    filename = uploaded.filename
                    if Path(filename).suffix.casefold() != ".csv":
                        raise ValueError("Movement preview currently accepts CSV exports only.")
                    selected_id = request.form.get("file_account_id", "")
                    selected = next((a for a in records if a.id == selected_id), None) if selected_id else identify_file_account(filename, records)
                    if selected is None:
                        raise ValueError("The filename does not identify one saved account reliably. Select the file's account below and choose the CSV again.")
                    rows = read_movement_csv(uploaded.stream.read(MAX_BYTES + 1))
                    dates = [row['date'] for row in rows if row['date']]
                    transfers = list(db.scalars(select(AccountTransfer).where(
                        AccountTransfer.transfer_date >= min(dates), AccountTransfer.transfer_date <= max(dates),
                        or_(AccountTransfer.source_id == selected.id, AccountTransfer.destination_id == selected.id)
                    ))) if dates else []
                    preview = build_movement_preview(rows, selected, records, transfers)
                    preview['account_basis'] = 'Selected explicitly for this file' if selected_id else 'Identified from filename and saved account name'
                except ValueError as invalid:
                    error, status = str(invalid), 400
        def amount_text(cents, signed=False):
            if cents is None:
                return 'Invalid / missing'
            prefix = '-' if cents < 0 else '+' if signed and cents > 0 else ''
            return prefix + '$' + net_amount_text(abs(cents))
        return render_template("movement_review.html", accounts=records, preview=preview, token=token,
                               error=error, filename=filename, values=request.form,
                               amount_text=amount_text), status
    except SQLAlchemyError:
        current_app.logger.exception("CSV movement preview database unavailable")
        return render_template("accounts.html", unavailable=True), 503
    finally:
        engine.dispose()


@accounts.route("/accounts/transfers", methods=["GET", "POST"])
def transfers():
    token = session.setdefault("transfer_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen Transfers.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                if request.method == "POST":
                    source = request.form.get("source_id", "")
                    destination = request.form.get("destination_id", "")
                    try:
                        day = date.fromisoformat(request.form.get("transfer_date", ""))
                    except ValueError:
                        raise ValueError("Enter a valid transfer date (YYYY-MM-DD).") from None
                    try:
                        source_version = int(request.form.get("balance_version_" + source, ""))
                        destination_version = int(request.form.get("balance_version_" + destination, ""))
                    except ValueError:
                        raise ValueError("Choose two accounts with recorded starting balances; reopen Transfers if balances were just added.") from None
                    record_transfer(db, source, destination, parse_net_cents(request.form.get("amount", "")),
                                    day, sha256(token.encode()).hexdigest(), source_version, destination_version,
                                    confirmed=request.form.get("confirm_transfer") == "yes",
                                    override_protection=request.form.get("override_protection") == "yes",
                                    note=request.form.get("note"))
            if request.method == "POST":
                session.pop("transfer_form_token", None)
                return redirect(url_for("accounts.transfers"), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
        with session_scope(engine) as db:
            records = list_accounts(db)
            balances = latest_balances(db)
            history = list(db.scalars(select(AccountTransfer).order_by(
                AccountTransfer.transfer_date.desc(), AccountTransfer.id.desc()).limit(100)))
        values = request.form.to_dict() if request.method == "POST" else dict(transfer_date=date.today().isoformat())
        # Every failed attempt must be reviewed again, including refreshed balances.
        values.pop("confirm_transfer", None)
        values.pop("override_protection", None)
        return render_template("account_transfers.html", accounts=records, balances=balances,
                               names={a.id: a.name for a in records}, history=history, values=values,
                               error=error, token=token, today=date.today().isoformat(),
                               net_amount_text=net_amount_text), status
    except SQLAlchemyError:
        current_app.logger.exception("Transfer database unavailable")
        return render_template("accounts.html", unavailable=True), 503
    finally:
        engine.dispose()


@accounts.route("/accounts", methods=["GET", "POST"])
@accounts.route("/accounts/<account_id>/rename", methods=["POST"])
def index(account_id=None):
    token = session.setdefault("account_form_token", secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen Payment accounts and try again.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                if request.method == "POST":
                    if account_id:
                        account = db.get(PaymentAccount, account_id)
                        if account is None:
                            abort(404)
                        rename_account(db, account, request.form.get("name", ""))
                    else:
                        created = create_account(db, request.form.get("name", ""),
                                                 request.form.get("kind", "account"), request.form.get("purpose"))
                        amount = parse_net_cents(request.form.get("balance", ""))
                        if amount is not None:
                            save_balance_form(db, created, amount)
                else:
                    records = list_accounts(db)
                    balances = latest_balances(db)
                    set_asides = set_aside_totals(db)
                    pending_import_rows = db.scalar(select(func.count()).select_from(ImportRow).where(
                        ImportRow.state=='pending',ImportRow.bank_posted.is_(True)))
            if request.method == "POST":
                session.pop("account_form_token", None)
                return redirect(url_for("accounts.index"), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
            with session_scope(engine) as db:
                records = list_accounts(db)
                balances = latest_balances(db)
                set_asides = set_aside_totals(db)
                pending_import_rows = db.scalar(select(func.count()).select_from(ImportRow).where(
                    ImportRow.state=='pending',ImportRow.bank_posted.is_(True)))
        return render_template("accounts.html", accounts=records, token=token, error=error,
                               values=request.form, renaming=account_id, balances=balances,
                               overview=funding_overview(records, balances, set_asides), set_asides=set_asides,
                               pending_import_rows=pending_import_rows,
                               today=date.today().isoformat(), net_amount_text=net_amount_text), status
    except SQLAlchemyError:
        current_app.logger.exception("Payment accounts unavailable")
        return render_template("accounts.html", unavailable=True), 503
    finally:
        engine.dispose()


@accounts.get("/accounts/set-asides")
@accounts.get("/accounts/<account_id>/set-asides")
def bill_set_asides(account_id=None):
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    try:
        with session_scope(engine) as db:
            account = db.get(PaymentAccount, account_id) if account_id else None
            if account_id and account is None:
                abort(404)
            commitments = active_bill_commitments(db, account_id)
        return render_template("account_set_asides.html", account=account, commitments=commitments,
                               total=sum(row["cents"] for row in commitments), money=net_amount_text)
    except SQLAlchemyError:
        current_app.logger.exception("Bill set-asides unavailable")
        return render_template("accounts.html", unavailable=True), 503
    finally:
        engine.dispose()


def save_balance_form(db, account, amount):
    if request.form.get("confirm_balance") != "yes":
        raise ValueError("Confirm that the balance is the amount held in this account or vault on that date.")
    try:
        as_of = date.fromisoformat(request.form.get("balance_date", ""))
    except ValueError:
        raise ValueError("Enter a valid balance date (YYYY-MM-DD).") from None
    record_balance(db, account, amount, as_of, request.form.get("note"))


@accounts.route("/accounts/<account_id>", methods=["GET", "POST"])
def detail(account_id):
    lab_cycle = request.args.get("lab_cycle")
    lab_context = ({"lab_cycle": lab_cycle, "lab_default": request.args.get("lab_default", "")}
                   if lab_cycle in ("current", "next") else {})
    lab_url = (url_for("funding.lab", cycle=lab_cycle, default=lab_context["lab_default"])
               if lab_context else None)
    token_key = "account_detail_token_" + account_id
    token = session.setdefault(token_key, secrets.token_urlsafe(32))
    if request.method == "POST" and not secrets.compare_digest(token, request.form.get("token", "")):
        return "Form expired. Reopen this account or vault.", 400
    engine = create_database_engine(current_app.config.get("DATABASE_URL"))
    error, status = None, 200
    try:
        try:
            with session_scope(engine) as db:
                account = db.get(PaymentAccount, account_id)
                if account is None:
                    abort(404)
                if request.method == "POST":
                    action = request.form.get("action")
                    if action == "details":
                        update_account(db, account, request.form.get("name", ""),
                                       request.form.get("kind", "account"), request.form.get("purpose"))
                    elif action == "balance":
                        amount = parse_net_cents(request.form.get("balance", ""))
                        if amount is None:
                            raise ValueError("Enter the recorded balance; zero is allowed.")
                        save_balance_form(db, account, amount)
                    elif action == "funding":
                        change_funding_policy(db, account, request.form.get("funding_policy"),
                                              confirmed=request.form.get("confirm_funding") == "yes")
                    elif action == "delete":
                        delete_account(db, account, confirmed=request.form.get("confirm_delete") == "yes")
                    else:
                        raise ValueError("Choose Save details or Record balance.")
            if request.method == "POST":
                session.pop(token_key, None)
                if action == "delete":
                    return redirect(url_for("accounts.index"), code=303)
                if action == "balance" and lab_url:
                    session["bill_lab_message"] = "Balance recorded."
                    return redirect(lab_url, code=303)
                return redirect(url_for("accounts.detail", account_id=account_id, **lab_context), code=303)
        except ValueError as invalid:
            error, status = str(invalid), 400
        with session_scope(engine) as db:
            account = db.get(PaymentAccount, account_id)
            history = balance_history(db, account_id)
            funding_history = list(db.scalars(select(AccountFundingChange).where(
                AccountFundingChange.account_id == account_id).order_by(AccountFundingChange.id.desc())))
        values = request.form if request.method == "POST" else {}
        return render_template("account_detail.html", account=account, history=history, values=values,
                               token=token, error=error, today=date.today().isoformat(),
                               net_amount_text=net_amount_text, funding_history=funding_history,
                               lab_url=lab_url), status
    except SQLAlchemyError:
        current_app.logger.exception("Account balance history unavailable")
        return render_template("accounts.html", unavailable=True), 503
    finally:
        engine.dispose()
