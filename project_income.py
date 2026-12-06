"""Project wage estimates and a separate weekly per diem projection."""
from datetime import timedelta

from sqlalchemy import select

from income_models import ProjectIncomePlan


MAX_CENTS = 9223372036854775807
MONEY_FIELDS = {
    "hourly_cents": "Hourly wage ($)",
    "weekly_hour_hundredths": "Expected hours per week",
    "stub_gross": "Pay stub gross wages ($)",
    "stub_taxes": "Pay stub taxes withheld ($)",
    "stub_benefits": "Pay stub benefits deductions ($)",
    "stub_other": "Pay stub other deductions ($)",
    "stub_net": "Pay stub take-home wages ($)",
    "check_benefits": "Expected benefits per check ($)",
    "check_other": "Expected other deductions per check ($)",
    "per_diem_daily": "Per diem daily amount ($)",
}
FEDERAL_FIELDS = {
    "stub_federal_taxable": "Pay stub federal taxable wages ($)",
    "stub_federal_tax": "Pay stub federal income tax withheld ($)",
    "check_federal_exempt": "Federal-exempt portion of fixed deductions ($)",
    "retirement_basis_points": "Traditional 401(k) contribution (%)",
}


def _rounded(numerator, denominator):
    return (2 * numerator + denominator) // (2 * denominator)


def wage_estimate(plan):
    gross = _rounded(plan.hourly_cents * plan.weekly_hour_hundredths * 2, 100)
    deductions = plan.check_benefits + plan.check_other
    federal, federal_wages, retirement = None, None, None
    if plan.stub_federal_taxable is not None:
        retirement = _rounded(gross * plan.retirement_basis_points, 10_000)
        federal_wages = max(0, gross - plan.check_federal_exempt - retirement)
        federal = _rounded(federal_wages * plan.stub_federal_tax, plan.stub_federal_taxable)
        other_taxes = _rounded(gross * (plan.stub_taxes - plan.stub_federal_tax), plan.stub_gross)
        taxes = federal + other_taxes
        deductions += retirement
    else:
        taxes = other_taxes = _rounded(gross * plan.stub_taxes, plan.stub_gross)
    return dict(gross=gross, taxes=taxes, deductions=deductions, net=max(0, gross - taxes - deductions),
                federal=federal, federal_wages=federal_wages, other_taxes=other_taxes, retirement=retirement)


def project_plans(db, source_id=None):
    query = select(ProjectIncomePlan).order_by(ProjectIncomePlan.effective_from.desc())
    if source_id is not None:
        query = query.where(ProjectIncomePlan.source_id == source_id)
    return list(db.scalars(query))


def active_project(plans, payday):
    return next((plan for plan in plans if plan.effective_from <= payday), None)


def save_project(db, source_id, effective_from, values, days, first_date):
    if any(values[field] is None for field in MONEY_FIELDS):
        raise ValueError("Enter all amounts and weekly hours. Use zero where an amount does not apply.")
    if not 0 <= days <= 7:
        raise ValueError("Enter zero to seven eligible per diem days per week.")
    if not 0 <= values["weekly_hour_hundredths"] <= 16800:
        raise ValueError("Weekly hours must be between zero and 168.")
    if not values["stub_gross"] or values["stub_gross"] != sum(
            values[field] for field in ("stub_taxes", "stub_benefits", "stub_other", "stub_net")):
        raise ValueError("Pay stub gross wages must equal taxes, deductions, and take-home wages combined.")
    if first_date and first_date < effective_from:
        raise ValueError("The first per diem deposit must be on or after the project start date.")
    federal = {field: values.get(field) for field in FEDERAL_FIELDS}
    if any(value is not None for value in federal.values()):
        if any(value is None for value in federal.values()):
            raise ValueError("Enter all four federal and 401(k) fields, or leave all four blank.")
        taxable, withheld, exempt, retirement = (federal[field] for field in FEDERAL_FIELDS)
        if not 0 < taxable <= values["stub_gross"] or withheld > min(taxable, values["stub_taxes"]):
            raise ValueError("Check the federal wages and withholding against the same pay stub totals.")
        if exempt > values["check_benefits"] + values["check_other"]:
            raise ValueError("Federal-exempt fixed deductions cannot exceed total fixed deductions.")
        if not 0 <= retirement <= 10_000:
            raise ValueError("Enter a 401(k) contribution percentage from zero to 100.")
    plan = db.get(ProjectIncomePlan, (source_id, effective_from))
    if plan is None:
        plan = ProjectIncomePlan(source_id=source_id, effective_from=effective_from)
        db.add(plan)
    for field, value in {**values, **federal}.items():
        setattr(plan, field, value)
    plan.per_diem_days = days
    plan.per_diem_first_date = first_date
    if wage_estimate(plan)["gross"] > MAX_CENTS or plan.per_diem_daily * days > MAX_CENTS:
        raise ValueError("Projected income exceeds the supported monetary range.")


def per_diem_rows(source, plans, start, end):
    rows, undated = [], False
    for index, plan in enumerate(plans):
        lower = max(start, plan.effective_from)
        upper = min(end, plans[index - 1].effective_from) if index else end
        amount = plan.per_diem_daily * plan.per_diem_days
        if lower >= upper or not amount:
            continue
        first = plan.per_diem_first_date
        if first is None:
            undated = True
            continue
        offset = max(0, (lower - first).days)
        day = first + timedelta(days=((offset + 6) // 7) * 7)
        while day < upper:
            rows.append(dict(source_id=source.id, source_name=f"{source.name} per diem", date=day,
                             amount=amount, override=False, received=None, kind="per_diem"))
            day += timedelta(days=7)
    return rows, undated
