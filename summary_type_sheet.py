"""Carry worksheet Type labels forward by section and description."""
from collections import Counter

from bill_summary_sheet import SECTIONS


TYPE_SECTIONS = [
    (section, header, first, last, left, "M" if dated else right)
    for section, header, first, last, left, _, right, dated in SECTIONS.values()
] + [("Expenses", 18, 19, 64, "O", "S")]


def summary_type_preview(sheet, previous, entries, *, sections=None):
    ranges = [f"{left}{header}:{right}{last}" for _, header, _, last, left, right in TYPE_SECTIONS]
    # Read target formulas so even a formula displaying blank is protected.
    current = sheet.batch_get(ranges, value_render_option="FORMULA")
    prior = previous.batch_get(ranges, value_render_option="UNFORMATTED_VALUE")
    planned = {(section, number): name for section, number, name, _, _ in entries}
    changes, carried = [], []
    for spec, target, source in zip(TYPE_SECTIONS, current, prior):
        section, _, first, last, left, right = spec
        if sections is not None and section not in sections:
            continue
        index = ord(right) - ord(left)
        if any(not rows or len(rows[0]) <= index or rows[0][0] != "DESCRIPTION"
               or rows[0][index] != "TYPE" for rows in (target, source)):
            continue
        source_labels = Counter(description_key(row[0]) for row in source[1:] if row)
        source_types = {
            description_key(row[0]): row[index].strip()
            for row in source[1:] if len(row) > index and isinstance(row[index], str) and row[index].strip()
        }
        destination = []
        for number in range(first, last + 1):
            offset = number - first + 1
            row = target[offset] if offset < len(target) else []
            name = planned.get((section, number), row[0] if row else "")
            destination.append((number, name, row[index] if len(row) > index else ""))
        target_labels = Counter(description_key(name) for _, name, _ in destination)
        for number, name, existing in destination:
            key = description_key(name)
            value = source_types.get(key)
            if key and value and existing in ("", None) and source_labels[key] == target_labels[key] == 1:
                changes.append({"range": f"{right}{number}", "values": [[value]]})
                carried.append((section, number, name, value))
    return carried, changes


def description_key(value):
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""
