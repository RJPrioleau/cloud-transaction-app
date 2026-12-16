"""Assign received income using saved import evidence."""
from datetime import timedelta

from sqlalchemy import select, update

from import_models import ImportMovement
from income_models import IncomeDeposit, IncomeSource, OfficialPayDate
from income_repository import expected_net_cents
from project_income import project_plans


def is_income_candidate(row, movement):
    return (
        row.bank_posted and row.state in ("applied", "included") and movement is not None
        and movement.kind == "transaction" and movement.amount_cents > 0
    )


def assign_deposit(db, row, source_id, *, reimbursement=False, one_time=False, label=""):
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    if not is_income_candidate(row, movement):
        raise ValueError("Only a confirmed incoming external movement can be assigned as income.")
    if not source_id and one_time:
        label = label.strip()
        if not label or len(label) > 200:
            raise ValueError("Enter a one-time income description up to 200 characters.")
    elif not source_id or db.get(IncomeSource, source_id) is None:
        raise ValueError("Choose an existing income source.")
    if db.get(IncomeDeposit, movement.id) is not None:
        raise ValueError("This deposit already has an income source.")
    db.add(IncomeDeposit(movement_id=movement.id, income_source_id=source_id or None,
                         one_time_label=None if source_id else label,
                         reimbursement=reimbursement, one_time=one_time))


def update_deposit_tags(db, row, *, reimbursement, one_time):
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    assignment = db.get(IncomeDeposit, movement.id) if is_income_candidate(row, movement) else None
    if assignment is None:
        raise ValueError("Assign the confirmed deposit to an income source before editing its tags.")
    if not assignment.income_source_id and not one_time:
        raise ValueError("A deposit without a source must stay marked one-time.")
    if assignment.payday_id and (reimbursement or one_time):
        raise ValueError("Remove the paycheck match before marking this deposit as reimbursement or one-time income.")
    assignment.reimbursement = reimbursement
    assignment.one_time = one_time


def payday_choices(db, assignment, movement):
    used = select(IncomeDeposit.payday_id).where(IncomeDeposit.payday_id.is_not(None),
                                               IncomeDeposit.movement_id != movement.id)
    dates = list(db.scalars(select(OfficialPayDate).where(
        OfficialPayDate.income_source_id == assignment.income_source_id,
        OfficialPayDate.id.not_in(used))))
    dates.sort(key=lambda day: (abs(day.official_pay_date - movement.movement_date), day.official_pay_date, day.id))
    suggested_date = movement.movement_date
    if suggested_date.weekday() == 2:
        suggested_date += timedelta(days=2)
    matches = [day.id for day in dates if day.official_pay_date == suggested_date]
    return dates, matches[0] if len(matches) == 1 else None


def match_deposit_payday(db, row, payday_id, previous):
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    if not is_income_candidate(row, movement):
        raise ValueError("Match a confirmed incoming deposit.")
    db.execute(update(IncomeDeposit).where(IncomeDeposit.movement_id == movement.id)
               .values(income_source_id=IncomeDeposit.income_source_id))
    assignment = db.get(IncomeDeposit, movement.id, populate_existing=True)
    if assignment is None or assignment.reimbursement or assignment.one_time:
        raise ValueError("Match a regular deposit assigned to an income source.")
    if (assignment.payday_id or "") != previous:
        raise ValueError("The paycheck match changed. Review the latest assignment.")
    if not payday_id:
        assignment.payday_id = assignment.matched_expected_cents = None
        return
    if payday_id == assignment.payday_id:
        return
    choices, _ = payday_choices(db, assignment, movement)
    payday = next((day for day in choices if day.id == payday_id), None)
    if payday is None:
        raise ValueError("Choose an unused scheduled payday for the same income source.")
    source = db.get(IncomeSource, assignment.income_source_id)
    assignment.payday_id = payday.id
    assignment.matched_expected_cents = expected_net_cents(source, payday, project_plans(db, source.id))


def received_deposits(db, source_id):
    return db.execute(
        select(ImportMovement, IncomeDeposit).join(IncomeDeposit, IncomeDeposit.movement_id == ImportMovement.id)
        .where(IncomeDeposit.income_source_id == source_id)
        .order_by(ImportMovement.movement_date.desc(), ImportMovement.id)
    ).all()
