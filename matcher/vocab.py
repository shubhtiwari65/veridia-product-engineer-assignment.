"""Controlled vocabulary for materials, processes and certifications.

Buyers write "aluminum", "Al 6061", "ISO9001:2015" or "CNC machining".
The dataset uses one spelling per value. Everything a buyer types is
mapped onto the dataset's spelling here, in one place, so the matcher
never compares raw strings.
"""

from __future__ import annotations

import re

# Canonical values exactly as they appear in the dataset.
MATERIALS = [
    "aluminium", "stainless steel", "mild steel", "cast iron", "titanium",
    "copper", "brass", "nylon", "ABS",
]
PROCESSES = [
    "CNC milling", "CNC turning", "grinding", "EDM", "sheet metal",
    "welding", "forging", "casting", "injection moulding",
]
CERTIFICATIONS = ["ISO 9001", "ISO 14001", "ISO 13485", "IATF 16949", "AS9100"]

# Buyer wording -> canonical material.
MATERIAL_ALIASES = {
    "aluminium": "aluminium", "aluminum": "aluminium", "alu": "aluminium",
    "al": "aluminium", "aluminium alloy": "aluminium", "aluminum alloy": "aluminium",
    "al 6061": "aluminium", "6061": "aluminium", "7075": "aluminium",
    "stainless steel": "stainless steel", "stainless": "stainless steel",
    "ss": "stainless steel", "ss304": "stainless steel", "ss316": "stainless steel",
    "inox": "stainless steel", "edelstahl": "stainless steel",
    "mild steel": "mild steel", "ms": "mild steel", "carbon steel": "mild steel",
    "low carbon steel": "mild steel",
    "cast iron": "cast iron", "ci": "cast iron",
    "titanium": "titanium", "ti": "titanium",
    "copper": "copper", "cu": "copper",
    "brass": "brass",
    "nylon": "nylon", "pa6": "nylon", "polyamide": "nylon",
    "abs": "ABS",
}

# Words that name more than one material. We refuse to guess.
AMBIGUOUS_MATERIALS = {
    "steel": ["stainless steel", "mild steel"],
    "metal": MATERIALS[:7],
    "plastic": ["nylon", "ABS"],
}

# Buyer wording -> one or more canonical processes.
# "Machined to order" covers both CNC processes; the buyer rarely cares which.
PROCESS_ALIASES = {
    "cnc milling": ["CNC milling"], "milling": ["CNC milling"], "milled": ["CNC milling"],
    "cnc turning": ["CNC turning"], "turning": ["CNC turning"], "turned": ["CNC turning"],
    "lathe": ["CNC turning"],
    "cnc": ["CNC milling", "CNC turning"], "cnc machining": ["CNC milling", "CNC turning"],
    "machining": ["CNC milling", "CNC turning"], "machined": ["CNC milling", "CNC turning"],
    "machined to order": ["CNC milling", "CNC turning"],
    "grinding": ["grinding"],
    "edm": ["EDM"], "wire edm": ["EDM"], "electrical discharge machining": ["EDM"],
    "sheet metal": ["sheet metal"], "sheet-metal": ["sheet metal"],
    "sheet metal fabrication": ["sheet metal"], "fabrication": ["sheet metal"],
    "stamping": ["sheet metal"], "laser cutting": ["sheet metal"],
    "welding": ["welding"], "welded": ["welding"],
    "forging": ["forging"], "forged": ["forging"],
    "casting": ["casting"], "castings": ["casting"], "cast": ["casting"],
    "die casting": ["casting"], "forgings": ["forging"], "stampings": ["sheet metal"],
    "weldments": ["welding"], "machined parts": ["CNC milling", "CNC turning"],
    "injection moulding": ["injection moulding"], "injection molding": ["injection moulding"],
    "moulding": ["injection moulding"], "molding": ["injection moulding"],
}


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).strip().lower().replace("_", " "))


def canonical_material(text: str) -> str | None:
    return MATERIAL_ALIASES.get(_key(text))


def ambiguous_material(text: str) -> list[str] | None:
    return AMBIGUOUS_MATERIALS.get(_key(text))


def canonical_processes(text: str) -> list[str] | None:
    key = _key(text)
    if key in PROCESS_ALIASES:
        return list(PROCESS_ALIASES[key])
    # Exact canonical name in any case ("cnc MILLING").
    for p in PROCESSES:
        if p.lower() == key:
            return [p]
    return None


def process_label(processes: list[str]) -> str:
    """Display name for a process list: two CNC processes read as 'CNC machining'."""
    if sorted(processes) == ["CNC milling", "CNC turning"]:
        return "CNC machining"
    return processes[0]


def canonical_certification(text: str) -> str | None:
    """'ISO9001', 'iso 9001:2015', 'IATF-16949', 'AS 9100D' -> dataset spelling."""
    key = re.sub(r"[\s\-_]", "", str(text).upper())
    key = re.sub(r":\d{4}$", "", key)          # ISO 9001:2015 -> ISO9001
    if key.startswith("AS9100"):
        return "AS9100"
    for cert in CERTIFICATIONS:
        if cert.replace(" ", "") == key:
            return cert
    return None
