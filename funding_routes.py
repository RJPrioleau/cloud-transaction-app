"""Read-only transfer arithmetic, separate from confirmed moves/reservations."""
from flask import Blueprint, current_app, render_template, request
from sqlalchemy.exc import SQLAlchemyError

from database import create_database_engine, session_scope
from funding_checklist import checklist, transfer_totals
from income_repository import net_amount_text

funding = Blueprint('funding', __name__)


@funding.route('/bills/funding', methods=['GET', 'POST'])
def index():
    engine = create_database_engine(current_app.config.get('DATABASE_URL'))
    error, status, preview, totals = None, 200, None, None
    default_id = request.form.get('default_account_id', '')
    selected = set()
    try:
        with session_scope(engine) as db:
            preview = checklist(db)
        selected = (set(request.form.getlist('selected')) if request.method == 'POST' else
                    {r['key'] for r in preview['rows'] if not r['past_due']})
        if request.method == 'POST':
            if not preview['version'] or request.form.get('version') != preview['version']:
                raise ValueError('Bills or the paycheck window changed. Review the refreshed list and calculate again.')
            totals = transfer_totals(preview, default_id, selected)
    except ValueError as invalid:
        error, status = str(invalid), 400
    except SQLAlchemyError as unavailable:
        current_app.logger.error('Bill funding checklist unavailable (%s)', type(unavailable).__name__)
        return 'Bill funding checklist unavailable. Check the database connection and migration status.', 503
    finally:
        engine.dispose()
    return render_template('funding_checklist.html', preview=preview, totals=totals, error=error,
        selected=selected, default_id=default_id, money=net_amount_text), status
