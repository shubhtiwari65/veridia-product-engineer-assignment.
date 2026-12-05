from datetime import date

from matcher.data import load_dataset
from matcher.requirement import validate_requirement

AS_OF = date(2026, 12, 5)
DATASET = load_dataset()

BUYER_A = {"material": "aluminium", "process": "CNC machining", "quantity": 1000,
           "certifications": ["ISO 9001"], "within_weeks": 6, "as_of": "2026-12-05"}
BUYER_B = {"material": "stainless steel", "process": "sheet metal", "quantity": 1500,
           "certifications": ["ISO 9001"], "within_weeks": 6, "as_of": "2026-12-05"}


def req(**overrides):
    payload = dict(BUYER_A, **overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    return validate_requirement(payload, today=AS_OF)[0]


def row(**overrides):
    """A valid CSV row as a dict; override any field."""
    base = {
        "manufacturer_id": "VM9001", "name": "Test Works Pvt Ltd", "country": "India",
        "city": "Pune", "state": "MH", "state_name": "Maharashtra", "full_address": "",
        "contact_email": "a@b.example.com", "website": "www.b.example.com", "founded_year": "2000",
        "employee_count": "120", "company_size": "Small", "capacity_units_per_month": "12000",
        "capacity_tier": "Medium", "processes": "CNC milling;grinding", "primary_process": "CNC milling",
        "process_count": "2", "materials": "aluminium", "certifications": "ISO 9001",
        "certification_count": "1", "certification_expiry": "2028-01-01",
        "last_audit_date": "2026-06-01", "min_order_qty": "100", "max_order_qty": "5000",
        "order_range": "100-5000", "lead_time_weeks": "4", "lead_time_days": "28",
        "export_experience_years": "10", "on_time_delivery_pct": "95.0", "delivery_rating": "A",
        "status": "active",
    }
    base.update(overrides)
    return base
