"""Assign received income using saved import evidence."""
from sqlalchemy import select

from import_models import ImportMovement
from income_models import IncomeDeposit, IncomeSource


def is_income_candidate(row, movement):
    return (
        row.bank_posted and row.state in ("applied", "included") and movement is not None
        and movement.kind == "transaction" and movement.amount_cents > 0
    )


def assign_deposit(db, row, source_id, *, reimbursement=False, one_time=False):
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    if not is_income_candidate(row, movement):
        raise ValueError("Only a confirmed incoming external movement can be assigned as income.")
    if not source_id or db.get(IncomeSource, source_id) is None:
        raise ValueError("Choose an existing income source.")
    if db.get(IncomeDeposit, movement.id) is not None:
        raise ValueError("This deposit already has an income source.")
    db.add(IncomeDeposit(movement_id=movement.id, income_source_id=source_id,
                         reimbursement=reimbursement, one_time=one_time))


def update_deposit_tags(db, row, *, reimbursement, one_time):
    movement = db.get(ImportMovement, row.movement_id) if row.movement_id else None
    assignment = db.get(IncomeDeposit, movement.id) if is_income_candidate(row, movement) else None
    if assignment is None:
        raise ValueError("Assign the confirmed deposit to an income source before editing its tags.")
    assignment.reimbursement = reimbursement
    assignment.one_time = one_time


def received_deposits(db, source_id):
    return db.execute(
        select(ImportMovement, IncomeDeposit).join(IncomeDeposit, IncomeDeposit.movement_id == ImportMovement.id)
        .where(IncomeDeposit.income_source_id == source_id)
        .order_by(ImportMovement.movement_date.desc(), ImportMovement.id)
    ).all()
