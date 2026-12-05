"""Turn whatever the buyer sent into a validated, normalised Requirement.

Bad input never reaches the matcher. Every rejection says which field is
wrong and what would be accepted, so a buyer can fix it without help.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from . import vocab

MAX_QUANTITY = 10_000_000
MAX_WEEKS = 104
KNOWN_FIELDS = {
    "material", "process", "quantity", "certifications", "within_weeks",
    "needed_by", "transit_weeks", "as_of", "destination", "min_export_years", "limit",
}


class ValidationError(Exception):
    def __init__(self, errors: list[dict]):
        self.errors = errors
        super().__init__("; ".join(f"{e['field']}: {e['message']}" for e in errors))


@dataclass(frozen=True)
class Requirement:
    material: str
    processes: tuple[str, ...]
    process_asked: str
    quantity: int
    certifications: tuple[str, ...]
    as_of: date
    within_weeks: int | None      # weeks from as_of until the buyer needs the parts
    transit_weeks: int            # shipping time the buyer wants allowed for
    destination: str | None
    min_export_years: int
    limit: int

    @property
    def production_weeks_allowed(self) -> int | None:
        """Longest supplier lead time that still meets the deadline."""
        if self.within_weeks is None:
            return None
        return self.within_weeks - self.transit_weeks

    @property
    def deadline(self) -> date | None:
        if self.within_weeks is None:
            return None
        return self.as_of + timedelta(weeks=self.within_weeks)

    def to_input(self) -> dict:
        """A payload that validates back to exactly this requirement (used for storage)."""
        return {
            "material": self.material, "process": self.process_asked,
            "quantity": self.quantity, "certifications": list(self.certifications),
            "as_of": self.as_of.isoformat(), "within_weeks": self.within_weeks,
            "transit_weeks": self.transit_weeks, "destination": self.destination,
            "min_export_years": self.min_export_years, "limit": self.limit,
        }

    def to_dict(self) -> dict:
        d = asdict(self)
        d["processes"] = list(self.processes)
        d["certifications"] = list(self.certifications)
        d["as_of"] = self.as_of.isoformat()
        d["deadline"] = self.deadline.isoformat() if self.deadline else None
        d["production_weeks_allowed"] = self.production_weeks_allowed
        return d


def _as_int(value, field: str, errors: list, lo: int, hi: int, allow_none=False):
    if value is None or value == "":
        if allow_none:
            return None
        errors.append({"field": field, "message": "is required"})
        return None
    if isinstance(value, bool):
        errors.append({"field": field, "message": "must be a whole number, not true/false"})
        return None
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").replace("_", "")
        if not re.fullmatch(r"-?\d+(\.0+)?", cleaned):
            errors.append({"field": field, "message": f"'{value}' is not a whole number"})
            return None
        value = float(cleaned)
    if isinstance(value, float):
        if value != int(value):
            errors.append({"field": field, "message": f"{value} is not a whole number"})
            return None
        value = int(value)
    if not isinstance(value, int):
        errors.append({"field": field, "message": "must be a whole number"})
        return None
    if not lo <= value <= hi:
        errors.append({"field": field, "message": f"must be between {lo:,} and {hi:,}; got {value:,}"})
        return None
    return value


def _as_date(value, field: str, errors: list) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        errors.append({"field": field, "message": f"'{value}' is not a date; use YYYY-MM-DD"})
        return None


def validate_requirement(payload: dict, today: date | None = None) -> tuple[Requirement, list[str]]:
    """Returns (requirement, warnings) or raises ValidationError."""
    if not isinstance(payload, dict):
        raise ValidationError([{"field": "request", "message": "must be a JSON object"}])
    today = today or date.today()
    errors: list[dict] = []
    warnings: list[str] = []

    for k in sorted(set(payload) - KNOWN_FIELDS):
        warnings.append(f"Ignored unknown field '{k}'.")

    # as_of: the date the answer is computed for. Fixed per request so that the
    # same request always gives the same answer, however late it is replayed.
    as_of = today
    if payload.get("as_of") not in (None, ""):
        as_of = _as_date(payload["as_of"], "as_of", errors) or today
        if not date(2000, 1, 1) <= as_of <= today + timedelta(days=3 * 365):
            errors.append({"field": "as_of", "message": "must be between 2000-01-01 and 3 years from today"})

    # material
    material = None
    raw_m = str(payload.get("material") or "").strip()
    if not raw_m:
        errors.append({"field": "material", "message": "is required, e.g. 'aluminium'"})
    else:
        material = vocab.canonical_material(raw_m)
        if material is None:
            options = vocab.ambiguous_material(raw_m)
            if options:
                errors.append({"field": "material",
                               "message": f"'{raw_m}' is ambiguous; choose one of {options}"})
            else:
                errors.append({"field": "material",
                               "message": f"unknown material '{raw_m}'; known: {vocab.MATERIALS}"})

    # process
    processes = None
    raw_p = str(payload.get("process") or "").strip()
    if not raw_p:
        errors.append({"field": "process", "message": "is required, e.g. 'CNC machining' or 'sheet metal'"})
    else:
        processes = vocab.canonical_processes(raw_p)
        if processes is None:
            errors.append({"field": "process",
                           "message": f"unknown process '{raw_p}'; known: {vocab.PROCESSES} "
                                      "(or 'CNC machining' for milling or turning)"})

    quantity = _as_int(payload.get("quantity"), "quantity", errors, 1, MAX_QUANTITY)

    # certifications: list or comma-separated string
    certs_in = payload.get("certifications") or []
    if isinstance(certs_in, str):
        certs_in = [c for c in re.split(r"[,;/]| and ", certs_in) if c.strip()]
    if not isinstance(certs_in, list):
        errors.append({"field": "certifications", "message": "must be a list such as ['ISO 9001']"})
        certs_in = []
    certs = []
    for c in certs_in:
        cc = vocab.canonical_certification(str(c))
        if cc is None:
            errors.append({"field": "certifications",
                           "message": f"unknown certification '{c}'; known: {vocab.CERTIFICATIONS}"})
        elif cc not in certs:
            certs.append(cc)

    # deadline: either weeks from as_of, or a calendar date
    within = None
    if payload.get("within_weeks") not in (None, "") and payload.get("needed_by") not in (None, ""):
        errors.append({"field": "needed_by", "message": "give either within_weeks or needed_by, not both"})
    elif payload.get("within_weeks") not in (None, ""):
        within = _as_int(payload["within_weeks"], "within_weeks", errors, 1, MAX_WEEKS)
    elif payload.get("needed_by") not in (None, ""):
        nb = _as_date(payload["needed_by"], "needed_by", errors)
        if nb is not None:
            days = (nb - as_of).days
            if days < 7:
                errors.append({"field": "needed_by",
                               "message": f"{nb} is less than a week after {as_of}; no supplier can make that"})
            else:
                within = min(days // 7, MAX_WEEKS)

    transit = _as_int(payload.get("transit_weeks", 0) or 0, "transit_weeks", errors, 0, 26)
    if within is not None and transit is not None and within - transit < 1:
        errors.append({"field": "transit_weeks",
                       "message": f"{transit} weeks of shipping leaves no time to produce within {within} weeks"})

    min_export = _as_int(payload.get("min_export_years", 0) or 0, "min_export_years", errors, 0, 100)
    limit = _as_int(payload.get("limit", 10) or 10, "limit", errors, 1, 50)

    dest = payload.get("destination")
    dest = str(dest).strip()[:60] if dest not in (None, "") else None

    if within is None and not errors:
        warnings.append("No deadline given: lead time is used for ranking only, not as a filter.")
    if not certs and not errors:
        warnings.append("No certification required: certificate validity is not checked.")

    if errors:
        raise ValidationError(errors)
    return Requirement(
        material=material, processes=tuple(processes), process_asked=raw_p,
        quantity=quantity, certifications=tuple(certs), as_of=as_of,
        within_weeks=within, transit_weeks=transit, destination=dest,
        min_export_years=min_export, limit=limit,
    ), warnings
