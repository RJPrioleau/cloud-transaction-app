"""Hold pending upload rows server-side until the browser confirms categories."""
from collections import OrderedDict
from dataclasses import dataclass, field
import secrets
from threading import Lock
from time import monotonic

from category_rules import normalized_description
from expense_budget import validate_expense_category


class ReviewRequired(Exception):
    def __init__(self, indices):
        self.indices = tuple(indices)


@dataclass
class PendingUpload:
    transactions: list
    mode: str
    file_count: int
    indices: tuple
    started: float = field(default_factory=monotonic)
    lock: Lock = field(default_factory=Lock)


pending = OrderedDict()
pending_lock = Lock()
REVIEW_LIFETIME = 30 * 60


def queue_review(upload, previous_id):
    with pending_lock:
        pending.pop(previous_id, None)
        expired = [key for key, item in pending.items() if monotonic() - item.started >= REVIEW_LIFETIME]
        for key in expired:
            pending.pop(key, None)
        while len(pending) >= 32:
            pending.popitem(last=False)
        key = secrets.token_urlsafe(32)
        pending[key] = upload
        return key


def get_review(key):
    with pending_lock:
        item = pending.get(key)
        if item and monotonic() - item.started < REVIEW_LIFETIME:
            return item
        pending.pop(key, None)
        return None


def finish_review(key):
    with pending_lock:
        pending.pop(key, None)


def require_categories(transactions, approved):
    indexes = {id(item): index for index, item in enumerate(transactions)}

    def check(new_rows):
        unmatched = [indexes[id(item)] for item in new_rows
                     if item["budget_name"] == "MISC" and indexes[id(item)] not in approved]
        if unmatched:
            raise ReviewRequired(unmatched)

    return check


def categorize_row(transaction, index, values, rules, new_categories, *, allow_saving=True):
    category = values.get(f"category_{index}", "").strip()
    if not category or len(category) > 200 or any(c in category for c in "\r\n"):
        raise ValueError("Choose a category for every row. Use MISC to leave a row uncategorized.")
    transaction["budget_name"] = category
    if values.get(f"add_category_{index}") == "yes" and allow_saving:
        if category.casefold() == "misc":
            raise ValueError("Choose a name other than MISC for a new expense category.")
        key = validate_expense_category(category)
        new_categories.setdefault(key, category)
    if values.get(f"remember_{index}") == "yes" and allow_saving:
        prefix = normalized_description(values.get(f"prefix_{index}", ""))
        description = normalized_description(transaction["description"])
        if (not prefix or len(prefix) > 200 or not description.startswith(prefix)
                or category.casefold() == "misc"):
            raise ValueError("A rule needs a category and a prefix matching the start of the bank description.")
        if prefix in rules and rules[prefix] != category:
            raise ValueError("Choose one category for each remembered description prefix.")
        rules[prefix] = category


def apply_review(upload, values):
    transactions = [dict(item) for item in upload.transactions]
    rules, new_categories = {}, {}
    for index in upload.indices:
        categorize_row(transactions[index], index, values, rules, new_categories, allow_saving=upload.mode != "TEST")
    return transactions, rules, new_categories
