"""Load the manufacturer CSV and turn it into clean, typed supplier records.

Every problem found is recorded as an Issue with the action taken, so the
cleaning is auditable (see `python -m matcher.cli data-report`). Nothing is
fixed silently: a value we cannot trust is set to "unknown" and the
supplier carries a visible warning, rather than being guessed.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from functools import lru_cache
from pathlib import Path

from . import vocab

DEFAULT_CSV = Path(__file__).resolve().parent.parent / "data" / "manufacturers.csv"

# A certificate expiry date shared by this many suppliers is treated as
# suspicious (bulk-entered or placeholder data). Natural collisions in this
# dataset top out at 7 suppliers per date.
SHARED_EXPIRY_THRESHOLD = 15

# Micro firms (under 50 staff) claiming this many units a month or more.
IMPLAUSIBLE_MICRO_CAPACITY = 26000


@dataclass(frozen=True)
class Supplier:
    uid: str                       # unique key used everywhere in the tool
    manufacturer_id: str           # ID as given in the CSV (not unique!)
    name: str
    city: str
    state: str
    contact_email: str
    website: str
    founded_year: int
    employee_count: int
    company_size: str
    capacity_per_month: int
    processes: tuple[str, ...]
    materials: tuple[str, ...]
    certifications: tuple[str, ...]
    cert_expiry: date | None       # one date for all listed certificates
    last_audit: date | None
    min_order: int
    max_order: int
    lead_time_weeks: int | None    # None = unknown
    export_years: int
    on_time_pct: float | None      # None = missing or impossible value
    source_row: int                # line number in the CSV
    also_listed_as: tuple[str, ...] = ()
    data_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Issue:
    row: int | None                # CSV line number; None = whole dataset
    manufacturer_id: str
    field: str
    problem: str
    action: str


@dataclass(frozen=True)
class Dataset:
    suppliers: tuple[Supplier, ...]
    issues: tuple[Issue, ...]
    version: str                   # hash of the CSV bytes
    source: str
    raw_rows: int

    def by_uid(self) -> dict[str, Supplier]:
        return {s.uid: s for s in self.suppliers}


def _parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text.strip())
    except (ValueError, AttributeError):
        return None


def _parse_int(text: str) -> int | None:
    try:
        return int(float(str(text).strip()))
    except (ValueError, TypeError):
        return None


def _parse_float(text: str) -> float | None:
    try:
        return float(str(text).strip())
    except (ValueError, TypeError):
        return None


_LEGAL_SUFFIX = re.compile(
    r"\b(private limited|pvt\.? ?ltd\.?|ltd\.?|llp|limited|co\.?)\s*$", re.I
)


def base_name(name: str) -> str:
    """'Cauvery Summit Machine Works Pvt. Ltd.' -> 'cauvery summit machine works'."""
    n = name.strip()
    while True:
        stripped = _LEGAL_SUFFIX.sub("", n).strip(" .,")
        if stripped == n:
            break
        n = stripped
    return re.sub(r"\s+", " ", n.lower())


def _split(text: str) -> list[str]:
    return [p.strip() for p in str(text).split(";") if p.strip()]


def _fingerprint(s: Supplier) -> tuple:
    """Everything that describes the business, ignoring ID, name spelling and URLs."""
    return (
        base_name(s.name), s.city, s.founded_year, s.employee_count,
        s.capacity_per_month, s.processes, s.materials, s.certifications,
        s.cert_expiry, s.last_audit, s.min_order, s.max_order,
        s.lead_time_weeks, s.export_years, s.on_time_pct,
    )


def clean_rows(rows: list[dict], start_line: int = 2) -> tuple[list[Supplier], list[Issue]]:
    issues: list[Issue] = []
    parsed: list[Supplier] = []

    def note(line, mid, fld, problem, action):
        issues.append(Issue(line, mid, fld, problem, action))

    for offset, row in enumerate(rows):
        line = start_line + offset
        mid = (row.get("manufacturer_id") or "").strip() or f"ROW{line}"
        warnings: list[str] = []

        status = (row.get("status") or "").strip().lower()
        if status and status != "active":
            note(line, mid, "status", f"status is '{status}'", "excluded")
            continue

        materials, unknown_m = [], []
        for m in _split(row.get("materials", "")):
            c = vocab.canonical_material(m)
            (materials if c else unknown_m).append(c or m)
        processes, unknown_p = [], []
        for p in _split(row.get("processes", "")):
            c = vocab.canonical_processes(p)
            if c and len(c) == 1:
                processes.append(c[0])
            else:
                unknown_p.append(p)
        certs, unknown_c = [], []
        for c in _split(row.get("certifications", "")):
            cc = vocab.canonical_certification(c)
            (certs if cc else unknown_c).append(cc or c)
        for fld, bad in (("materials", unknown_m), ("processes", unknown_p),
                         ("certifications", unknown_c)):
            if bad:
                note(line, mid, fld, f"unrecognised value(s) {bad}", "ignored those values")

        capacity = _parse_int(row.get("capacity_units_per_month"))
        min_q = _parse_int(row.get("min_order_qty"))
        max_q = _parse_int(row.get("max_order_qty"))
        if not materials or not processes or capacity is None or min_q is None or max_q is None:
            note(line, mid, "row", "missing materials, processes, capacity or order range",
                 "excluded: cannot be matched")
            continue
        if min_q > max_q:
            note(line, mid, "order_range", f"min order {min_q} > max order {max_q}",
                 "excluded: order range unusable")
            continue

        weeks = _parse_int(row.get("lead_time_weeks"))
        days = _parse_int(row.get("lead_time_days"))
        if weeks is None and days is not None:
            weeks = -(-days // 7)  # round up
            note(line, mid, "lead_time_weeks", "weeks missing, days present",
                 f"derived {weeks} weeks from {days} days")
        elif weeks is None:
            note(line, mid, "lead_time_weeks", "lead time missing",
                 "kept as unknown; listed under 'needs confirmation', never ranked")
            warnings.append("Lead time not on record: confirm with the supplier.")
        elif days is not None and weeks * 7 != days:
            note(line, mid, "lead_time_days", f"{weeks} weeks but {days} days",
                 "used the longer of the two")
            weeks = max(weeks, -(-days // 7))

        otd = _parse_float(row.get("on_time_delivery_pct"))
        if otd is not None and not (0 <= otd <= 100):
            note(line, mid, "on_time_delivery_pct",
                 f"{otd}% is impossible (rating column says '{row.get('delivery_rating')}')",
                 "treated as unknown; neutral reliability score; rating ignored")
            warnings.append(f"Recorded on-time delivery of {otd}% is impossible: "
                            "treated as unknown.")
            otd = None
        elif otd is None:
            note(line, mid, "on_time_delivery_pct", "missing", "treated as unknown")
            warnings.append("On-time delivery not on record.")

        expiry = _parse_date(row.get("certification_expiry", ""))
        if expiry is None and certs:
            note(line, mid, "certification_expiry", "missing or unreadable date",
                 "certificates treated as unverifiable (fail certificate checks)")
            warnings.append("Certificate expiry unreadable: certificates unverified.")

        size = (row.get("company_size") or "").strip()
        if size == "Micro" and capacity >= IMPLAUSIBLE_MICRO_CAPACITY:
            note(line, mid, "capacity_units_per_month",
                 f"micro firm ({row.get('employee_count')} staff) claims {capacity}/month",
                 "kept; warning shown")
            warnings.append(f"Claims {capacity:,} units/month with "
                            f"{row.get('employee_count')} staff: verify capacity.")

        parsed.append(Supplier(
            uid=mid, manufacturer_id=mid, name=(row.get("name") or "").strip(),
            city=(row.get("city") or "").strip(), state=(row.get("state_name") or "").strip(),
            contact_email=(row.get("contact_email") or "").strip(),
            website=(row.get("website") or "").strip(),
            founded_year=_parse_int(row.get("founded_year")) or 0,
            employee_count=_parse_int(row.get("employee_count")) or 0,
            company_size=size, capacity_per_month=capacity,
            processes=tuple(processes), materials=tuple(materials),
            certifications=tuple(certs), cert_expiry=expiry,
            last_audit=_parse_date(row.get("last_audit_date", "")),
            min_order=min_q, max_order=max_q, lead_time_weeks=weeks,
            export_years=_parse_int(row.get("export_experience_years")) or 0,
            on_time_pct=otd, source_row=line, data_warnings=tuple(warnings),
        ))

    # 1. The same company listed twice under different IDs / name spellings.
    kept: list[Supplier] = []
    first_by_print: dict[tuple, int] = {}
    for s in parsed:
        fp = _fingerprint(s)
        if fp in first_by_print:
            idx = first_by_print[fp]
            orig = kept[idx]
            kept[idx] = replace(orig, also_listed_as=orig.also_listed_as
                                + (f"{s.manufacturer_id} ({s.name})",))
            note(s.source_row, s.manufacturer_id, "row",
                 f"duplicate of {orig.manufacturer_id} '{orig.name}' (row {orig.source_row}); "
                 "only the name suffix differs",
                 f"merged into {orig.manufacturer_id}")
            continue
        first_by_print[fp] = len(kept)
        kept.append(s)

    # 2. One ID used by two different companies: give later ones a suffix.
    seen: Counter = Counter()
    for i, s in enumerate(kept):
        seen[s.manufacturer_id] += 1
        if seen[s.manufacturer_id] > 1:
            new_uid = f"{s.manufacturer_id}-{seen[s.manufacturer_id]}"
            kept[i] = replace(s, uid=new_uid)
            note(s.source_row, s.manufacturer_id, "manufacturer_id",
                 f"ID already used by a different company",
                 f"kept; referred to as {new_uid}")

    # 3. Certificate expiry dates shared by an implausible number of suppliers.
    by_expiry = defaultdict(list)
    for i, s in enumerate(kept):
        if s.cert_expiry:
            by_expiry[s.cert_expiry].append(i)
    for exp, idxs in sorted(by_expiry.items()):
        if len(idxs) >= SHARED_EXPIRY_THRESHOLD:
            for i in idxs:
                s = kept[i]
                kept[i] = replace(s, data_warnings=s.data_warnings + (
                    f"Certificate expiry {exp} is shared by {len(idxs)} suppliers: "
                    "looks bulk-entered, verify the certificate.",))
                note(s.source_row, s.manufacturer_id, "certification_expiry",
                     f"expiry {exp} shared by {len(idxs)} suppliers",
                     "kept; warning shown")

    return kept, issues


DATASET_NOTES = [
    Issue(None, "*", "certification_expiry",
          "one expiry date per supplier, even when several certificates are listed",
          "assumed to apply to every listed certificate"),
    Issue(None, "*", "delivery_rating",
          "derived from on-time %, and contradicts it on rows with impossible values",
          "not used; on-time % is used instead"),
    Issue(None, "*", "status", "every row is 'active'", "carries no information; kept as a filter"),
    Issue(None, "*", "capacity_units_per_month",
          "total monthly capacity, with no record of existing commitments",
          "treated as an upper bound; holds placed through this tool are subtracted"),
]


@lru_cache(maxsize=4)
def _load_cached(path: str, mtime: float) -> Dataset:
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig")
    rows = list(csv.DictReader(text.splitlines()))
    suppliers, issues = clean_rows(rows)
    return Dataset(
        suppliers=tuple(suppliers),
        issues=tuple(DATASET_NOTES + issues),
        version=hashlib.sha256(raw).hexdigest()[:12],
        source=str(path),
        raw_rows=len(rows),
    )


def load_dataset(path: str | Path = DEFAULT_CSV) -> Dataset:
    p = Path(path).resolve()
    return _load_cached(str(p), p.stat().st_mtime)
