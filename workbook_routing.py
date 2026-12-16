"""Choose the annual budget workbook and month from a posted date."""
from dataclasses import dataclass
from datetime import date, datetime
import re

from transaction_processor import MONTH_CHOICES


@dataclass(frozen=True)
class WorkbookDestination:
    workbook: str
    month: str
    workbook_id: str | None = None

    @property
    def label(self):
        return f"{self.workbook} / {self.month}"

    def open(self, opener, credentials):
        if self.workbook_id:
            return opener(credentials, self.workbook, self.month, spreadsheet_id=self.workbook_id)
        return opener(credentials, self.workbook, self.month)


def annual_destination(config, posted_date):
    if isinstance(posted_date, datetime):
        posted_date = posted_date.date()
    year = posted_date.year
    month = MONTH_CHOICES[posted_date.month - 1]
    if year == 2026 and month == "DEC" and config.get("BUDGET_DEC_2026_CUTOVER"):
        cutoff = december_cutover(config)
        if posted_date >= cutoff:
            year, month = 2027, "DEC 26"
    workbooks = config.get("BUDGET_WORKBOOK_IDS", {})
    workbook_id = workbooks.get(str(year))
    if workbook_id:
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", workbook_id):
            raise ValueError(f"Configure a valid Google spreadsheet ID for {year} before posting to {month}.")
        if any(other != str(year) and other_id == workbook_id for other, other_id in workbooks.items()):
            raise ValueError(f"The {year} workbook is also configured for another year. Use distinct annual workbooks.")
        return WorkbookDestination(f"{year} budget workbook", month, workbook_id)
    legacy = config.get("BUDGET_SPREADSHEET_NAME")
    if year == 2026 and legacy:
        return WorkbookDestination(legacy, month)
    raise ValueError(f"No budget workbook is configured for {year}. Set BUDGET_SPREADSHEET_ID_{year} before posting to {month}.")


def december_cutover(config):
    value = config.get("BUDGET_DEC_2026_CUTOVER")
    if not value:
        return None
    try:
        cutoff = date.fromisoformat(value)
        if cutoff.year == 2026 and cutoff.month == 12:
            return cutoff
    except ValueError:
        pass
    raise ValueError("Configure the DEC 26 cutover as a December 2026 date (YYYY-MM-DD).")


def destination_workbook_year(destination, posted_date):
    return 2027 if destination.month == "DEC 26" else posted_date.year
