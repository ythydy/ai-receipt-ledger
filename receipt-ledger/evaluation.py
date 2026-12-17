"""Field-level comparison and aggregation for the labeled receipt dataset.

``evaluate.py`` runs OCR and writes one JSON line per image.  The helpers in
this module turn those per-sample predictions into reproducible metrics:

* merchant comparison ignores whitespace and full-width/half-width forms;
* a second, looser merchant comparison ignores a trailing branch suffix such
  as ``（幸福店）`` so that those cases can be reviewed separately;
* date and amount comparisons use exact day and exact cent equality.

The amount in a labels CSV is an integer number of cents, matching the value
stored by the application.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import json
import re
import unicodedata
from pathlib import Path

FIELDS = ("merchant", "receipt_date", "amount_cents")
BRANCH_SUFFIX = re.compile(r"[（(][^（）()]*[）)]$")


def is_missing(value):
    """Return True for the empty marker used in a labels CSV."""
    return value is None or (isinstance(value, str) and not value.strip())


def normalize_merchant(value):
    """Normalize width and whitespace without changing the merchant name."""
    if is_missing(value):
        return ""
    normalized = unicodedata.normalize("NFKC", str(value)).strip()
    return re.sub(r"\s+", "", normalized)


def merchant_brand(value):
    """Drop a trailing parenthesized branch name, e.g. ``（幸福店）``."""
    normalized = normalize_merchant(value)
    return BRANCH_SUFFIX.sub("", normalized)


def as_cents(value):
    """Convert an integer-cents label or prediction to an int.

    The evaluation format stores amounts in cents.  Decimal values with a
    fractional cent and non-numeric values are invalid and compare as None.
    """
    if is_missing(value) or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().replace(",", "")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount != amount.to_integral_value():
        return None
    return int(amount)


def raw_match(field, expected, actual):
    """The original strict string comparison used by ``evaluate.py``."""
    if is_missing(expected):
        return None
    return actual is not None and str(expected).strip() == str(actual).strip()


def strict_match(field, expected, actual):
    """Compare fields after the normalization rules agreed for this dataset."""
    if field not in FIELDS:
        raise ValueError(f"unknown field: {field}")
    if is_missing(expected):
        return None
    if field == "merchant":
        return normalize_merchant(expected) == normalize_merchant(actual)
    if field == "amount_cents":
        return as_cents(expected) == as_cents(actual) and as_cents(expected) is not None
    if is_missing(actual):
        return False
    return str(expected).strip() == str(actual).strip()


def loose_match(field, expected, actual):
    """Diagnostic comparison for a missing branch suffix.

    A loose match is never reported as a correct recognition.  It only marks
    records that need a human decision because the merchant brand agrees but
    a branch name (inside parentheses or a trailing ``店`` name) is missing or
    different.
    """
    if field != "merchant":
        return strict_match(field, expected, actual)
    if is_missing(expected) or is_missing(actual):
        return None if is_missing(expected) else False
    if strict_match(field, expected, actual):
        return True
    expected_text = normalize_merchant(expected)
    actual_text = normalize_merchant(actual)
    if merchant_brand(expected_text) == merchant_brand(actual_text):
        return True
    # Also accept "brand" versus "brand + branch name" without parentheses.
    for shorter, longer in ((expected_text, actual_text), (actual_text, expected_text)):
        if shorter and longer.startswith(shorter):
            suffix = longer[len(shorter):]
            if suffix.endswith("店") or re.fullmatch(r"[（(].*[）)]", suffix):
                return True
    return False


def sample_judgments(record):
    """Return raw/strict/loose judgments for one ``evaluate.py`` record."""
    reference = record.get("reference") or {}
    predicted = record.get("predicted") or {}
    result = {"raw": {}, "strict": {}, "loose": {}}
    for field in FIELDS:
        expected = reference.get(field)
        actual = predicted.get(field)
        result["raw"][field] = raw_match(field, expected, actual)
        result["strict"][field] = strict_match(field, expected, actual)
        result["loose"][field] = loose_match(field, expected, actual)
    return result


def _rate(correct, total):
    return correct / total if total else None


def summarize(records):
    """Aggregate per-field and three-field metrics for evaluated samples."""
    fields = {
        field: {"total": 0, "raw_correct": 0, "strict_correct": 0, "loose_correct": 0}
        for field in FIELDS
    }
    all_three = {"total": 0, "correct": 0}
    errors = 0
    for record in records:
        if record.get("error"):
            errors += 1
        judgments = sample_judgments(record)
        complete = True
        for field in FIELDS:
            strict = judgments["strict"][field]
            if strict is None:
                complete = False
                continue
            counts = fields[field]
            counts["total"] += 1
            counts["raw_correct"] += int(bool(judgments["raw"][field]))
            counts["strict_correct"] += int(bool(strict))
            counts["loose_correct"] += int(bool(judgments["loose"][field]))
        if complete:
            all_three["total"] += 1
            all_three["correct"] += int(all(bool(judgments["strict"][field]) for field in FIELDS))
    metrics = {
        "samples": len(records),
        "errors": errors,
        "fields": {},
        "all_three": {
            **all_three,
            "accuracy": _rate(all_three["correct"], all_three["total"]),
        },
    }
    for field, counts in fields.items():
        metrics["fields"][field] = {
            **counts,
            "raw_accuracy": _rate(counts["raw_correct"], counts["total"]),
            "strict_accuracy": _rate(counts["strict_correct"], counts["total"]),
            "loose_accuracy": _rate(counts["loose_correct"], counts["total"]),
        }
    return metrics


def load_results(path):
    """Read the JSONL file written by ``evaluate.py``."""
    records = []
    with Path(path).open(encoding="utf-8") as source:
        for line in source:
            if line.strip():
                records.append(json.loads(line))
    return records
