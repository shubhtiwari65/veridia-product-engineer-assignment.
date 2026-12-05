"""The matcher: hard checks, then a transparent score, then explanations.

`match()` is a pure function of (requirement, dataset). It reads no clock
and no shared state, so the same request on the same dataset always gives
the same answer in the same order. Live capacity holds are added afterwards
as annotations (see `annotate_availability`) and never reorder results.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .data import Dataset, Supplier
from .requirement import Requirement

# Scoring weights. They add up to 1, so a score is out of 100.
# Reliability leads because the buyer named delivery speed and quality;
# lead-time slack is next because a late batch is the commonest failure.
WEIGHTS = {
    "reliability": 0.35,     # on-time delivery record
    "lead_time": 0.25,       # spare weeks before the deadline
    "cert_headroom": 0.15,   # how long the certificate stays valid after the parts are ready
    "capacity": 0.10,        # how much of a month's capacity this order uses
    "export": 0.10,          # years of export experience
    "audit": 0.05,           # how recent the last audit is
}
assert abs(sum(WEIGHTS.values()) - 1) < 1e-9

NEUTRAL = 0.5                # used when a value is unknown: neither rewarded nor punished
RENEWAL_WARNING_DAYS = 365   # repeat batches: warn if certificates lapse within a year


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def ready_date(req: Requirement, s: Supplier) -> date | None:
    if s.lead_time_weeks is None:
        return None
    return req.as_of + timedelta(weeks=s.lead_time_weeks)


def run_checks(req: Requirement, s: Supplier) -> list[Check]:
    """Every hard requirement, in the order a buyer would think of them."""
    checks: list[Check] = []

    has_m = req.material in s.materials
    checks.append(Check("material", has_m,
                        f"Works {req.material}" if has_m else f"Does not work {req.material}"))

    procs = [p for p in req.processes if p in s.processes]
    checks.append(Check("process", bool(procs),
                        f"Offers {' and '.join(procs)}" if procs
                        else f"Does not offer {' or '.join(req.processes)}"))

    # A certificate must still be valid on the day the parts are ready.
    # If lead time is unknown, check against the latest acceptable ready date.
    ready = ready_date(req, s)
    if ready is None and req.production_weeks_allowed is not None:
        ready = req.as_of + timedelta(weeks=req.production_weeks_allowed)
    check_on = ready or req.as_of
    for cert in req.certifications:
        if cert not in s.certifications:
            checks.append(Check("certification", False, f"Does not hold {cert}"))
        elif s.cert_expiry is None:
            checks.append(Check("certification", False, f"{cert} expiry unknown: cannot verify"))
        elif s.cert_expiry < check_on:
            when = "already expired" if s.cert_expiry < req.as_of else "expires before parts are ready"
            checks.append(Check("cert_expiry", False,
                                f"{cert} valid until {s.cert_expiry}: {when} ({check_on})"))
        else:
            months = (s.cert_expiry - check_on).days // 30
            checks.append(Check("certification", True,
                                f"{cert} valid until {s.cert_expiry} ({months} months after parts are ready)"))

    in_range = s.min_order <= req.quantity <= s.max_order
    checks.append(Check("quantity", in_range,
                        f"Takes {req.quantity:,} (accepts {s.min_order:,}-{s.max_order:,})" if in_range
                        else f"{req.quantity:,} is outside its order range {s.min_order:,}-{s.max_order:,}"))

    allowed = req.production_weeks_allowed
    if allowed is not None:
        if s.lead_time_weeks is None:
            checks.append(Check("lead_time_unknown", False, "Lead time not on record"))
        elif s.lead_time_weeks <= allowed:
            spare = allowed - s.lead_time_weeks
            checks.append(Check("lead_time", True,
                                f"Lead time {s.lead_time_weeks} wks: ready {ready_date(req, s)}, "
                                f"{spare} wk{'s' if spare != 1 else ''} to spare"))
        else:
            checks.append(Check("lead_time", False,
                                f"Lead time {s.lead_time_weeks} wks is over the {allowed} wks available"))

    if req.min_export_years:
        ok = s.export_years >= req.min_export_years
        checks.append(Check("export", ok, f"{s.export_years} years exporting"
                            + ("" if ok else f" (need {req.min_export_years})")))
    return checks


def score(req: Requirement, s: Supplier) -> tuple[float, list[dict]]:
    parts = {}

    if s.on_time_pct is None:
        parts["reliability"] = (NEUTRAL, "on-time record unknown: neutral")
    else:
        # The dataset spans about 78-99%; 75% scores 0 and 100% scores 1.
        parts["reliability"] = (_clamp((s.on_time_pct - 75) / 25), f"{s.on_time_pct:.1f}% on time")

    allowed = req.production_weeks_allowed
    if s.lead_time_weeks is None:
        parts["lead_time"] = (NEUTRAL, "lead time unknown: neutral")
    elif allowed is not None:
        parts["lead_time"] = (_clamp((allowed - s.lead_time_weeks) / allowed),
                              f"{s.lead_time_weeks} of {allowed} wks used")
    else:
        parts["lead_time"] = (_clamp(1 - s.lead_time_weeks / 16), f"{s.lead_time_weeks} wks")

    if req.certifications and not set(req.certifications) <= set(s.certifications):
        parts["cert_headroom"] = (0.0, "required certificate not held")
    elif req.certifications and s.cert_expiry:
        start = ready_date(req, s) or req.as_of
        months = (s.cert_expiry - start).days / 30.4
        parts["cert_headroom"] = (_clamp(months / 24), f"{max(months, 0):.0f} months of validity left")
    elif req.certifications:
        parts["cert_headroom"] = (0.0, "expiry unknown")
    else:
        parts["cert_headroom"] = (1.0, "no certificate required")

    use = req.quantity / s.capacity_per_month
    parts["capacity"] = (_clamp(1 - use), f"order is {use:.0%} of {s.capacity_per_month:,}/month")
    parts["export"] = (_clamp(s.export_years / 15), f"{s.export_years} years exporting")

    if s.last_audit is None:
        parts["audit"] = (NEUTRAL, "audit date unknown")
    else:
        age = (req.as_of - s.last_audit).days
        parts["audit"] = (_clamp(1 - (age - 365) / 365), f"last audit {s.last_audit}")

    total = 0.0
    breakdown = []
    for factor, weight in WEIGHTS.items():
        value, detail = parts[factor]
        points = 100 * weight * value
        total += points
        breakdown.append({"factor": factor, "weight": weight, "value": round(value, 3),
                          "points": round(points, 1), "detail": detail})
    return round(total, 6), breakdown


def _situational_warnings(req: Requirement, s: Supplier) -> list[str]:
    w = []
    ready = ready_date(req, s)
    if req.certifications and s.cert_expiry and ready and \
            (s.cert_expiry - ready).days < RENEWAL_WARNING_DAYS:
        w.append(f"Certificates lapse on {s.cert_expiry}, within a year of the first batch: "
                 "confirm renewal before planning repeat batches.")
    if req.quantity > s.capacity_per_month:
        w.append(f"Order is more than one month of this supplier's stated capacity "
                 f"({s.capacity_per_month:,}/month).")
    elif req.quantity > 0.8 * s.capacity_per_month:
        w.append(f"Order uses {req.quantity / s.capacity_per_month:.0%} of monthly capacity: "
                 "little room for other customers or a second batch.")
    if s.min_order == s.max_order:
        w.append(f"Only accepts orders of exactly {s.min_order:,} units.")
    if s.also_listed_as:
        w.append("Also listed in the data as " + "; ".join(s.also_listed_as) + " (merged).")
    return w


def _entry(req: Requirement, s: Supplier, checks: list[Check]) -> dict:
    total, breakdown = score(req, s)
    ready = ready_date(req, s)
    return {
        "uid": s.uid,
        "manufacturer_id": s.manufacturer_id,
        "name": s.name,
        "location": f"{s.city}, {s.state}",
        "contact": {"email": s.contact_email, "website": s.website},
        "score": round(total, 1),
        "_sort": total,
        "ready_by": ready.isoformat() if ready else None,
        "estimated_arrival": (ready + timedelta(weeks=req.transit_weeks)).isoformat()
        if ready and req.transit_weeks else None,
        "lead_time_weeks": s.lead_time_weeks,
        "capacity_per_month": s.capacity_per_month,
        "certifications": list(s.certifications),
        "fit": [c.detail for c in checks if c.ok],
        "failed": [c.detail for c in checks if not c.ok],
        "score_breakdown": breakdown,
        "warnings": list(s.data_warnings) + _situational_warnings(req, s),
    }


def _ordered(entries: list[dict]) -> list[dict]:
    # Highest score first; ties broken by uid so the order never varies.
    return sorted(entries, key=lambda e: (-e["_sort"], e["uid"]))


def eligible(req: Requirement, dataset: Dataset) -> list[dict]:
    """Every supplier that passes all hard checks, best first (no limit)."""
    out = []
    for s in dataset.suppliers:
        checks = run_checks(req, s)
        if all(c.ok for c in checks):
            total, _ = score(req, s)
            out.append({"uid": s.uid, "name": s.name, "score": round(total, 1), "_sort": total,
                        "capacity_per_month": s.capacity_per_month})
    out = _ordered(out)
    for e in out:
        del e["_sort"]
    return out


FUNNEL_ORDER = ["material", "process", "certification", "quantity", "lead_time", "export"]


def match(req: Requirement, dataset: Dataset) -> dict:
    matches, confirm, near = [], [], []
    funnel_fail = {k: 0 for k in FUNNEL_ORDER}

    for s in dataset.suppliers:
        checks = run_checks(req, s)
        failed = [c for c in checks if not c.ok]

        # Funnel: count each supplier at the first check it fails.
        groups = {"cert_expiry": "certification", "lead_time_unknown": "lead_time"}
        first = next((groups.get(c.name, c.name) for c in checks if not c.ok), None)
        if first:
            funnel_fail[first] += 1

        if not failed:
            matches.append(_entry(req, s, checks))
        elif len(failed) == 1 and failed[0].name == "lead_time_unknown":
            confirm.append(_entry(req, s, checks))
        elif len(failed) == 1 and failed[0].name not in ("material", "process"):
            # Right material and process, one thing off: worth showing.
            near.append(_entry(req, s, checks))

    matches, confirm, near = _ordered(matches), _ordered(confirm), _ordered(near)
    for i, m in enumerate(matches, 1):
        m["rank"] = i
    for e in matches + confirm + near:
        del e["_sort"]

    remaining = len(dataset.suppliers)
    funnel = [{"step": "all suppliers (after de-duplication)", "remaining": remaining}]
    for step in FUNNEL_ORDER:
        if step == "export" and not req.min_export_years:
            continue
        if step == "lead_time" and req.within_weeks is None:
            continue
        if step == "certification" and not req.certifications:
            continue
        remaining -= funnel_fail[step]
        funnel.append({"step": step, "removed": funnel_fail[step], "remaining": remaining})

    shown = matches[: req.limit]
    if matches:
        summary = (f"{len(matches)} supplier{'s meet' if len(matches) != 1 else ' meets'} every requirement"
                   + (f"; showing the top {len(shown)}." if len(matches) > len(shown) else "."))
    else:
        summary = "No supplier meets every requirement. See near misses for what to relax."
    if confirm:
        summary += f" {len(confirm)} more may qualify but have no lead time on record."

    return {
        "summary": summary,
        "requirement": req.to_dict(),
        "dataset_version": dataset.version,
        "total_matches": len(matches),
        "matches": shown,
        "needs_confirmation": confirm[:5],
        "near_misses": near[:5],
        "funnel": funnel,
        "assumptions": [
            f"Answer computed as of {req.as_of}. The same request with the same as_of gives the same answer.",
            "Lead time is production time: parts are ready lead-time weeks after as_of.",
            (f"{req.transit_weeks} weeks of shipping are subtracted from the deadline."
             if req.transit_weeks else
             "No shipping time allowed for: the deadline is treated as the ready-to-ship date. "
             "Set transit_weeks if the deadline means delivered."),
            "A required certificate must still be valid on the day the parts are ready.",
            "One expiry date per supplier is applied to all its certificates (the data has no more detail).",
            "Unknown values score as neutral (0.5) and are flagged, never guessed.",
        ],
    }


def annotate_availability(result: dict, held_elsewhere: dict[str, int],
                          sole_option_for: dict[str, list[str]], dataset: Dataset) -> dict:
    """Add live capacity information without changing the order of results."""
    by_uid = dataset.by_uid()
    qty = result["requirement"]["quantity"]
    for bucket in ("matches", "needs_confirmation", "near_misses"):
        for e in result[bucket]:
            cap = by_uid[e["uid"]].capacity_per_month
            held = held_elsewhere.get(e["uid"], 0)
            e["availability"] = {
                "held_by_other_buyers": held,
                "unheld_capacity": max(cap - held, 0),
                "can_hold": cap - held >= qty,
            }
            if held and cap - held < qty:
                e["warnings"].append(f"{held:,} units of this month's capacity are on hold for other "
                                     "buyers: a hold for this order would currently fail.")
            others = sole_option_for.get(e["uid"])
            if others:
                e["warnings"].append(
                    "This is the only matching supplier for another open request "
                    f"({', '.join(others)}). Prefer an alternative if one suits you.")
    return result
