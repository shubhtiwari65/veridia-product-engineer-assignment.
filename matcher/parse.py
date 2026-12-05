"""Free text -> a draft requirement for the buyer to confirm.

This is the one place AI is used. Buyers describe needs loosely ("about 1k
alu parts, ISO9001, need them in Germany within six weeks"), and turning
that into fields is a language task where a model helps.

Guard rails:
* The model only proposes a draft. Its output is filtered to known fields
  and goes through the same validator as a hand-filled form.
* The draft is shown back to the buyer to confirm; nothing is searched
  automatically from model output.
* Ranking never uses a model, so results stay deterministic and explainable.
* Without an API key, a rule-based parser does the same job (less
  flexibly), so the tool works offline and in tests.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Callable

from . import vocab

DRAFT_FIELDS = {"material", "process", "quantity", "certifications", "within_weeks",
                "needed_by", "destination", "transit_weeks"}

NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "a": 1, "a couple of": 2, "a few": 3,
}
COUNTRIES = ["Germany", "United States", "USA", "United Kingdom", "UK", "France", "Italy",
             "Netherlands", "Spain", "Sweden", "Poland", "Japan", "Canada", "Mexico", "India"]


def _find_alias(text: str, aliases) -> tuple[str, str] | None:
    """Longest alias that appears as whole words in text -> (alias, value)."""
    low = text.lower()
    for alias in sorted(aliases, key=len, reverse=True):
        if len(alias) <= 2:          # 'al', 'ss', 'ms' are too risky in free text
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", low):
            return alias, aliases[alias]
    return None


def parse_rules(text: str) -> tuple[dict, list[str]]:
    draft: dict = {}
    notes: list[str] = []
    t = " " + text + " "

    m = _find_alias(t, vocab.MATERIAL_ALIASES)
    if m:
        draft["material"] = m[1]
        # Remove the material phrase so 'cast iron' is not also read as 'casting'
        # and '6061' is not read as a quantity.
        t = re.sub(rf"(?i)(?<![a-z0-9]){re.escape(m[0])}(?![a-z0-9])", " ", t)
    else:
        amb = _find_alias(re.sub(r"(?i)sheet[- ]metal", " ", t), vocab.AMBIGUOUS_MATERIALS)
        notes.append(f"Material '{amb[0]}' is ambiguous: choose one of {amb[1]}." if amb
                     else "No material found.")

    p = _find_alias(t, {k: k for k in vocab.PROCESS_ALIASES})
    if p:
        draft["process"] = vocab.process_label(vocab.PROCESS_ALIASES[p[0]])
    else:
        notes.append("No process found.")

    certs = []
    for pat in (r"ISO\s*-?\s*(9001|14001|13485)", r"IATF\s*-?\s*16949", r"AS\s*-?\s*9100[A-D]?"):
        for hit in re.finditer(pat, t, re.I):
            c = vocab.canonical_certification(hit.group(0))
            if c and c not in certs:
                certs.append(c)
    if certs:
        draft["certifications"] = certs
    elif re.search(r"certif|quality", t, re.I):
        notes.append("Certification mentioned but not named: which one (e.g. ISO 9001)?")

    # Deadline: "within 6 weeks", "in six weeks", "2 months", "by 2027-01-31"
    num = r"\b(\d+|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"
    d = re.search(rf"{num}\s*(weeks?|wks?|months?)\b", t, re.I)
    if d:
        n = d.group(1).lower()
        n = int(n) if n.isdigit() else NUMBER_WORDS[n]
        draft["within_weeks"] = n * 4 if d.group(2).lower().startswith("month") else n
        if d.group(2).lower().startswith("month"):
            notes.append(f"Read '{d.group(0).strip()}' as {draft['within_weeks']} weeks.")
    date_hit = re.search(r"\b(20\d\d-\d\d-\d\d)\b", t)
    if date_hit and "within_weeks" not in draft:
        draft["needed_by"] = date_hit.group(1)

    # Quantity: strip cert numbers, dates and durations, then take a number.
    q_text = re.sub(r"(ISO|IATF|AS)\s*-?\s*\d+[A-D]?(:\d{4})?", " ", t, flags=re.I)
    q_text = re.sub(r"\b(6061|6082|7075|2024|304|316)\b", " ", q_text)   # alloy grades
    q_text = re.sub(r"\b20\d\d-\d\d-\d\d\b", " ", q_text)
    q_text = re.sub(rf"{num}\s*(weeks?|wks?|months?|days?)\b", " ", q_text, flags=re.I)
    q = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b|thousand)?", q_text, re.I)
    if q:
        n = float(q.group(1).replace(",", ""))
        if q.group(2):
            n *= 1000
        draft["quantity"] = int(n)
    elif re.search(r"\b(a )?few thousand\b", t, re.I):
        draft["quantity"] = 3000
        notes.append("Read 'a few thousand' as 3,000 per batch: please confirm.")
    else:
        notes.append("No quantity found.")

    for c in COUNTRIES:
        if re.search(rf"\b{re.escape(c)}\b", t, re.I):
            draft["destination"] = c
            break
    if draft.get("destination") and draft["destination"] != "India" and "within_weeks" in draft:
        notes.append("Deadline read as ready-to-ship. If it means delivered to "
                     f"{draft['destination']}, add shipping time (transit_weeks).")
    return draft, notes


SYSTEM_PROMPT = """You extract a manufacturing purchase requirement from a buyer's message.
Reply with one JSON object and nothing else. Use only these keys, omitting any you cannot find:
material (one of: aluminium, stainless steel, mild steel, cast iron, titanium, copper, brass, nylon, ABS),
process (one of: CNC milling, CNC turning, CNC machining, grinding, EDM, sheet metal, welding, forging,
casting, injection moulding), quantity (integer per order), certifications (list, e.g. ["ISO 9001"]),
within_weeks (integer), needed_by (YYYY-MM-DD), destination (country), transit_weeks (integer,
only if the buyer states shipping time). Never guess a value the message does not support.
Add a key "notes" with a list of short questions about anything ambiguous."""


def _call_anthropic(text: str) -> str:
    body = json.dumps({
        "model": os.environ.get("VERIDIA_LLM_MODEL", "claude-haiku-5-5"),
        "max_tokens": 400,
        "temperature": 0,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": text[:2000]}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body, method="POST",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read())
    return "".join(block.get("text", "") for block in data.get("content", []))


def parse_text(text: str, llm: Callable[[str], str] | None = None) -> dict:
    """Returns {"draft": {...}, "notes": [...], "method": "llm" | "rules"}."""
    text = str(text or "").strip()
    if not text:
        return {"draft": {}, "notes": ["Describe what you need, e.g. "
                                       "'1,000 aluminium CNC parts, ISO 9001, within 6 weeks'."],
                "method": "rules"}
    draft, notes = parse_rules(text)
    if llm is None and os.environ.get("ANTHROPIC_API_KEY"):
        llm = _call_anthropic
    if llm is None:
        return {"draft": draft, "notes": notes, "method": "rules"}
    try:
        raw = llm(text)
        obj = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        model_notes = [str(n) for n in obj.get("notes", []) if isinstance(n, str)][:5]
        cleaned = {k: v for k, v in obj.items() if k in DRAFT_FIELDS and v not in (None, "", [])}
        # Model values win where present; rule-based values fill the gaps.
        return {"draft": {**draft, **cleaned}, "notes": model_notes or notes, "method": "llm"}
    except Exception as exc:  # network, quota, malformed JSON: fall back, say so
        return {"draft": draft, "notes": notes + [f"AI parser unavailable ({type(exc).__name__}); "
                                                  "used rule-based parser."], "method": "rules"}
