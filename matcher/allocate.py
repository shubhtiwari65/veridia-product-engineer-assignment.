"""What to do when several buyers arrive at once and want the same suppliers.

Rule: serve the buyer with the fewest options first. A buyer with 33
suitable suppliers loses little by skipping one; a buyer with exactly one
loses everything if someone else takes it. Within that order, each buyer
gets their best-ranked supplier that still has capacity. Ties are broken
by the order the requests arrived, so the outcome is deterministic.

This is a recommendation for the sourcing team, not an automatic booking.
"""

from __future__ import annotations

from .data import Dataset
from .engine import eligible
from .requirement import Requirement


def allocate(requests: list[tuple[str, Requirement]], dataset: Dataset,
             held: dict[str, int] | None = None) -> dict:
    held = held or {}
    by_uid = dataset.by_uid()
    options = {label: eligible(req, dataset) for label, req in requests}
    arrival = {label: i for i, (label, _) in enumerate(requests)}
    reqs = dict(requests)

    # Who else could use each supplier, and is there enough capacity for all of them?
    wanted_by: dict[str, list[str]] = {}
    for label, opts in options.items():
        for o in opts:
            wanted_by.setdefault(o["uid"], []).append(label)
    contested = []
    for uid, labels in sorted(wanted_by.items()):
        if len(labels) > 1:
            demand = sum(reqs[l].quantity for l in labels)
            cap = by_uid[uid].capacity_per_month - held.get(uid, 0)
            if demand > cap:
                contested.append({
                    "uid": uid, "name": by_uid[uid].name, "wanted_by": labels,
                    "combined_quantity": demand, "capacity_per_month": cap,
                    "note": "cannot serve all of these buyers this month",
                })

    order = sorted(options, key=lambda l: (len(options[l]), arrival[l]))
    remaining = {uid: s.capacity_per_month - held.get(uid, 0) for uid, s in by_uid.items()}
    taken_by: dict[str, list[str]] = {}
    plan = []
    for label in order:
        req, opts = reqs[label], options[label]
        chosen, passed_over = None, []
        for o in opts:
            if remaining[o["uid"]] >= req.quantity:
                chosen = o
                break
            passed_over.append({"uid": o["uid"], "reason":
                                f"only {remaining[o['uid']]:,} units/month left after allocating to "
                                f"{', '.join(taken_by.get(o['uid'], ['existing holds']))}"})
        if chosen:
            remaining[chosen["uid"]] -= req.quantity
            taken_by.setdefault(chosen["uid"], []).append(label)
        alternatives = [o for o in opts if chosen and o["uid"] != chosen["uid"]
                        and remaining[o["uid"]] >= req.quantity][:3]
        plan.append({
            "buyer": label,
            "served_in_position": len(plan) + 1,
            "number_of_suitable_suppliers": len(opts),
            "recommended": chosen,
            "best_ranked": opts[0] if opts else None,
            "passed_over": passed_over,
            "alternatives": alternatives,
            "outcome": ("no supplier meets every requirement" if not opts else
                        "every suitable supplier is out of capacity" if not chosen else
                        "best-ranked supplier" if chosen is opts[0] else
                        "next best: higher-ranked supplier(s) taken by a buyer with fewer options"),
        })

    plan.sort(key=lambda p: arrival[p["buyer"]])
    return {
        "rule": "Buyers with fewer suitable suppliers are served first; each gets the "
                "highest-ranked supplier that still has capacity.",
        "service_order": order,
        "contested_suppliers": contested,
        "plan": plan,
    }
