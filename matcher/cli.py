"""Command line: python -m matcher.cli <command> --help"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
from pathlib import Path

from .data import load_dataset
from .parse import parse_text
from .requirement import ValidationError
from .service import MatchingService
from .store import Store

BUYER_A = {"material": "aluminium", "process": "CNC machining", "quantity": 1000,
           "certifications": ["ISO 9001"], "within_weeks": 6}
BUYER_B = {"material": "stainless steel", "process": "sheet metal", "quantity": 1500,
           "certifications": ["ISO 9001"], "within_weeks": 6}


def format_result(res: dict) -> str:
    r = res["requirement"]
    out = [
        f"Request: {r['quantity']:,} x {r['material']} / {r['process_asked']}"
        + (f", certs {', '.join(r['certifications'])}" if r["certifications"] else "")
        + (f", within {r['within_weeks']} wks" if r["within_weeks"] else "")
        + (f" incl. {r['transit_weeks']} wks shipping" if r["transit_weeks"] else ""),
        f"As of {r['as_of']} | dataset {res['dataset_version']}",
        "", res["summary"], "",
        "How suppliers were narrowed down:",
    ]
    for f in res["funnel"]:
        out.append(f"  {f['step']:<40} {('-' + str(f['removed'])) if 'removed' in f else '':>6}"
                   f"  -> {f['remaining']}")
    for w in res.get("input_warnings", []):
        out.append(f"  note: {w}")

    def block(title, entries, ranked=False):
        if not entries:
            return
        out.extend(["", title])
        for e in entries:
            head = f"#{e['rank']:<3}" if ranked else " -  "
            out.append(f"{head} {e['uid']:<9} {e['name']:<42} score {e['score']:>5}  "
                       f"{e['location']}")
            for line in e["fit"]:
                out.append(f"        + {line}")
            for line in e["failed"]:
                out.append(f"        x {line}")
            for line in e["warnings"]:
                out.append(f"        ! {line}")
            top = sorted(e["score_breakdown"], key=lambda b: -b["points"])
            out.append("        score: " + ", ".join(f"{b['factor']} {b['points']}" for b in top))

    block("MATCHES", res["matches"], ranked=True)
    block("NEEDS CONFIRMATION (lead time unknown)", res["needs_confirmation"])
    block("NEAR MISSES (one requirement not met)", res["near_misses"])
    out.extend(["", "Assumptions:"] + [f"  - {a}" for a in res["assumptions"]])
    return "\n".join(out)


def _service(args) -> MatchingService:
    db = getattr(args, "db", None)
    return MatchingService(load_dataset(args.csv), Store(db) if db else
                           Store(Path(tempfile.mkdtemp()) / "cli.db"))


def cmd_match(args):
    payload = {"material": args.material, "process": args.process, "quantity": args.quantity,
               "certifications": args.cert or [], "within_weeks": args.within_weeks,
               "needed_by": args.needed_by, "transit_weeks": args.transit_weeks,
               "as_of": args.as_of, "limit": args.limit, "min_export_years": args.min_export_years}
    res = _service(args).match({k: v for k, v in payload.items() if v is not None})
    print(json.dumps(res, indent=2) if args.json else format_result(res))


def cmd_parse(args):
    parsed = parse_text(args.text)
    print(json.dumps(parsed, indent=2))
    if args.run:
        draft = dict(parsed["draft"], as_of=args.as_of) if args.as_of else parsed["draft"]
        print()
        print(format_result(_service(args).match(draft)))


def cmd_scenario(args):
    svc = _service(args)
    a = dict(BUYER_A, as_of=args.as_of)
    b = dict(BUYER_B, as_of=args.as_of)
    ra, rb = svc.match(a), svc.match(b)
    print("=== Buyer A: ~1,000 aluminium CNC parts, ISO 9001, within 6 weeks ===")
    print(ra["summary"])
    print("=== Buyer B: ~1,500 stainless sheet-metal parts, ISO 9001, within 6 weeks ===")
    print(rb["summary"], "->", ", ".join(f"{m['uid']} {m['name']}" for m in rb["matches"]))
    plan = svc.allocate([{"label": "Buyer A", "requirement": a}, {"label": "Buyer B", "requirement": b}])
    print("\n=== Both arrive at once ===")
    print(plan["rule"])
    for c in plan["contested_suppliers"]:
        print(f"Contested: {c['uid']} {c['name']} is suitable for {' and '.join(c['wanted_by'])}: "
              f"{c['combined_quantity']:,} units wanted, {c['capacity_per_month']:,}/month available.")
    for p in plan["plan"]:
        rec = p["recommended"]
        print(f"- {p['buyer']}: {p['number_of_suitable_suppliers']} suitable, served "
              f"#{p['served_in_position']} -> {rec['uid'] + ' ' + rec['name'] if rec else 'none'} "
              f"({p['outcome']})")

    # Live version of the same race: both buyers try to hold the same supplier.
    store = svc.store
    req_b = svc.create_request(b)["request"]["id"]
    req_a = svc.create_request(a)["request"]["id"]
    shared = plan["contested_suppliers"][0]["uid"] if plan["contested_suppliers"] else None
    if shared:
        a_view = svc.get_request(req_a)["result"]
        a_all = svc.match(dict(a, limit=50))["matches"]
        entry = next(m for m in a_all if m["uid"] == shared)
        a_view_entry = svc.store and engine_view(svc, req_a, shared)
        print(f"\nInteractive view: Buyer A sees {shared} at rank {entry['rank']} of "
              f"{a_view['total_matches']}, with these warnings:")
        for w in a_view_entry["warnings"]:
            print(f"  ! {w}")
        h = svc.hold(req_b, shared)
        print(f"Buyer B holds {shared}: {h['quantity']:,} units until {h['expires_at']}")
        try:
            svc.hold(req_a, shared)
        except Exception as e:
            print(f"Buyer A then tries to hold it: refused, {e}")


def engine_view(svc, rid, uid):
    """The match entry for one supplier as a stored request sees it (with live warnings)."""
    from . import engine
    from .requirement import validate_requirement
    req, _ = validate_requirement(dict(svc.store.get_request(rid)["requirement"], limit=50))
    res = engine.annotate_availability(engine.match(req, svc.dataset), svc.store.held_elsewhere(rid),
                                       svc._sole_option_for(rid), svc.dataset)
    return next(m for m in res["matches"] if m["uid"] == uid)


def cmd_data_report(args):
    ds = load_dataset(args.csv)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["row", "manufacturer_id", "field", "problem", "action"])
        for i in ds.issues:
            w.writerow([i.row if i.row is not None else "all", i.manufacturer_id, i.field,
                        i.problem, i.action])
    from collections import Counter
    print(f"{ds.raw_rows} rows read, {len(ds.suppliers)} suppliers after cleaning "
          f"(dataset {ds.version}).")
    import re
    for (field, action), n in sorted(Counter((i.field, re.sub(r"VM\d+(-\d+)?", "another ID",
                                                              i.action.split(';')[0].split(':')[0]))
                                             for i in ds.issues if i.row).items()):
        print(f"  {n:>3}  {field}: {action}")
    print(f"Full list written to {args.out}")


def cmd_allocate(args):
    try:
        raw = sys.stdin.read() if args.buyers_file == "-" else Path(args.buyers_file).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError([{"field": "buyers_file", "message": f"cannot read file: {exc}"}])
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ValidationError([{"field": "buyers_file", "message": "not valid JSON"}])
    buyers = data.get("buyers") if isinstance(data, dict) else data
    plan = _service(args).allocate(buyers)
    if args.json:
        print(json.dumps(plan, indent=2))
        return
    print(plan["rule"])
    for c in plan["contested_suppliers"]:
        print(f"Contested: {c['uid']} {c['name']} wanted by {' and '.join(c['wanted_by'])}: "
              f"{c['combined_quantity']:,} units wanted, {c['capacity_per_month']:,}/month available.")
    for p in plan["plan"]:
        rec = p["recommended"]
        print(f"- {p['buyer']}: {p['number_of_suitable_suppliers']} suitable, served "
              f"#{p['served_in_position']} -> {rec['uid'] + ' ' + rec['name'] if rec else 'none'} "
              f"({p['outcome']})")


def cmd_serve(args):
    from .server import serve
    serve(args.host, args.port, args.csv, args.db)


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m matcher.cli",
                                description="Match buyer requirements to manufacturers.")
    p.add_argument("--csv", default=str(Path(__file__).resolve().parent.parent / "data" / "manufacturers.csv"))
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("match", help="find suppliers for a requirement")
    m.add_argument("--material", required=True)
    m.add_argument("--process", required=True)
    m.add_argument("--quantity", required=True)
    m.add_argument("--cert", action="append", help="repeat for several, e.g. --cert 'ISO 9001'")
    m.add_argument("--within-weeks")
    m.add_argument("--needed-by", help="YYYY-MM-DD")
    m.add_argument("--transit-weeks", help="shipping time to allow for")
    m.add_argument("--min-export-years")
    m.add_argument("--as-of", help="YYYY-MM-DD (default today)")
    m.add_argument("--limit", default=10)
    m.add_argument("--json", action="store_true")
    m.set_defaults(func=cmd_match)

    pr = sub.add_parser("parse", help="turn a free-text request into fields")
    pr.add_argument("text")
    pr.add_argument("--run", action="store_true", help="also run the match")
    pr.add_argument("--as-of")
    pr.set_defaults(func=cmd_parse)

    s = sub.add_parser("scenario", help="the two-buyer scenario from the brief")
    s.add_argument("--as-of", default="2026-12-05")
    s.set_defaults(func=cmd_scenario)

    al = sub.add_parser("allocate", help="allocate suppliers across competing buyers from JSON")
    al.add_argument("--buyers-file", required=True, help="JSON file (or '-' for stdin)")
    al.add_argument("--db", default=None, help="optional SQLite file to respect active holds")
    al.add_argument("--json", action="store_true")
    al.set_defaults(func=cmd_allocate)

    d = sub.add_parser("data-report", help="list every data problem and what was done")
    d.add_argument("--out", default="reports/data_issues.csv")
    d.set_defaults(func=cmd_data_report)

    sv = sub.add_parser("serve", help="start the web app")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--db", default=None, help="SQLite file (default var/veridia.db)")
    sv.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    try:
        args.func(args)
    except ValidationError as e:
        print("Request not accepted:", file=sys.stderr)
        for err in e.errors:
            print(f"  {err['field']}: {err['message']}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
