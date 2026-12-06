"""Controls exposed only by the separate local sandbox server."""
import re
import secrets

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for


sandbox = Blueprint("sandbox", __name__, url_prefix="/sandbox")


def configure_sandbox(app, workspace, test_workbook=None):
    app.config.update(SANDBOX_WORKSPACE=workspace, DATABASE_URL=workspace.database_url,
                      SHEETS_TEST_WORKBOOK=test_workbook,
                      SESSION_COOKIE_NAME="cloud_transaction_sheets_test" if test_workbook else
                      "cloud_transaction_sandbox",
                      BUDGET_SPREADSHEET_NAME=test_workbook.name if test_workbook else "Sandbox budget",
                      BUDGET_CREDENTIALS_FILE=None)
    app.register_blueprint(sandbox)

    @app.before_request
    def isolate_legacy_upload():
        if request.endpoint == "home":
            return redirect(url_for("sandbox.index"))
        if request.endpoint in {"upload", "confirm_upload_categories", "reset_test", "download"}:
            abort(404)

    @app.after_request
    def label_sandbox(response):
        if response.mimetype == "text/html" and not response.direct_passthrough:
            banner = render_template("sandbox_banner.html")
            body = re.sub(r"<body(?:\s[^>]*)?>", lambda match: match[0] + banner,
                          response.get_data(as_text=True), count=1, flags=re.IGNORECASE)
            response.set_data(body)
        return response


def workspace():
    current = current_app.config["SANDBOX_WORKSPACE"]
    if current_app.config["DATABASE_URL"] != current.database_url:
        abort(503)
    return current


@sandbox.get("/")
def index():
    current = workspace()
    workbook = current_app.config.get("SHEETS_TEST_WORKBOOK")
    token = session.setdefault("sandbox_form_token", secrets.token_urlsafe(32))
    return render_template("sandbox.html", scenario_date=current.scenario_date(),
                           rows=[] if workbook else current.posted_rows(), test_workbook=workbook,
                           token=token, message=session.pop("sandbox_message", None))


@sandbox.post("/scenario")
def change_scenario():
    expected = session.get("sandbox_form_token", "")
    if not expected or not secrets.compare_digest(expected, request.form.get("token", "")):
        abort(400)
    current = workspace()
    action = request.form.get("action")
    if action == "reset":
        if request.form.get("confirm") != "yes":
            return "Confirm that you want to clear the sandbox.", 400
        current.reset()
        session.clear()
        session["sandbox_message"] = "Sandbox cleared. Load the demo again whenever you want a fresh run."
    elif action == "seed":
        try:
            current.seed()
        except ValueError as invalid:
            return str(invalid), 409
        session["sandbox_message"] = "Demo accounts, paydays, and bills are ready."
    else:
        abort(400)
    return redirect(url_for("sandbox.index"), code=303)


@sandbox.get("/exports/<stage>")
def export(stage):
    if stage not in ("pending", "posted"):
        abort(404)
    content = workspace().demo_export(stage, tagged=bool(current_app.config.get("SHEETS_TEST_WORKBOOK")))
    if content is None:
        abort(404)
    filename_stage = "before" if stage == "pending" else "posted"
    return current_app.response_class(
        content, mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="Demo-Checking-{filename_stage}.csv"'},
    )
