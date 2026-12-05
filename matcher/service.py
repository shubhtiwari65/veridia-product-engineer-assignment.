"""One entry point shared by the web API and the CLI."""

from __future__ import annotations

from datetime import date
from typing import Callable

from . import engine
from .allocate import allocate
from .data import Dataset, load_dataset
from .requirement import ValidationError, validate_requirement
from .store import Store


class MatchingService:
    def __init__(self, dataset: Dataset | None = None, store: Store | None = None,
                 today: Callable[[], date] = date.today):
        self.dataset = dataset or load_dataset()
        self.store = store or Store()
        self.today = today

    # ---- matching -------------------------------------------------------

    def _validate(self, payload: dict):
        return validate_requirement(payload, today=self.today())

    def _sole_option_for(self, exclude_rid: str | None) -> dict[str, list[str]]:
        """Suppliers that are the only full match for some other open request."""
        out: dict[str, list[str]] = {}
        for r in self.store.open_requests():
            if r["id"] == exclude_rid:
                continue
            try:
                req, _ = validate_requirement(r["requirement"], today=self.today())
            except ValidationError:
                continue
            opts = engine.eligible(req, self.dataset)
            if len(opts) == 1:
                out.setdefault(opts[0]["uid"], []).append(r["id"])
        return out

    def _run(self, req, warnings, rid=None) -> dict:
        result = engine.match(req, self.dataset)
        result["input_warnings"] = warnings
        return engine.annotate_availability(
            result, self.store.held_elsewhere(rid), self._sole_option_for(rid), self.dataset)

    def match(self, payload: dict) -> dict:
        """One-off search: nothing is stored."""
        req, warnings = self._validate(payload)
        return self._run(req, warnings)

    # ---- stored requests --------------------------------------------------

    def create_request(self, payload: dict) -> dict:
        req, warnings = self._validate(payload)
        record = self.store.create_request(req.to_input())
        return {"request": record, "result": self._run(req, warnings, record["id"])}

    def revise_request(self, rid: str, payload: dict) -> dict:
        # A revision is a new question asked now: unless the buyer sets as_of,
        # it is answered as of today. The date is stored with the revision.
        req, warnings = self._validate(payload)
        record = self.store.revise_request(rid, req.to_input())
        return {"request": record, "result": self._run(req, warnings, rid),
                "holds_released": [h for h in self.store.holds_for(rid)
                                   if h["release_reason"] and "requirement changed" in h["release_reason"]]}

    def get_request(self, rid: str, revision: int | None = None) -> dict:
        record = self.store.get_request(rid, revision)
        req, warnings = validate_requirement(record["requirement"], today=self.today())
        return {"request": record, "result": self._run(req, warnings, rid),
                "holds": self.store.holds_for(rid)}

    def hold(self, rid: str, supplier_uid: str) -> dict:
        record = self.store.get_request(rid)
        req, _ = validate_requirement(record["requirement"], today=self.today())
        supplier = self.dataset.by_uid().get(supplier_uid)
        if supplier is None:
            raise KeyError(f"unknown supplier '{supplier_uid}'")
        failed = [c.detail for c in engine.run_checks(req, supplier) if not c.ok]
        if failed:
            raise ValueError(f"{supplier_uid} does not meet this request: {'; '.join(failed)}")
        return self.store.place_hold(rid, supplier_uid, req.quantity, supplier.capacity_per_month)

    # ---- several buyers at once -----------------------------------------

    def allocate(self, buyers: list[dict]) -> dict:
        """buyers: [{"label": "Buyer A", "requirement": {...}}, ...]"""
        if not isinstance(buyers, list) or not buyers:
            raise ValidationError([{"field": "buyers", "message": "must be a non-empty list"}])
        reqs, errors = [], []
        for i, b in enumerate(buyers):
            label = str(b.get("label") or f"Buyer {i + 1}") if isinstance(b, dict) else f"Buyer {i + 1}"
            try:
                req, _ = self._validate(b.get("requirement") if isinstance(b, dict) else None)
                reqs.append((label, req))
            except ValidationError as e:
                errors += [{**err, "field": f"{label}.{err['field']}"} for err in e.errors]
        if errors:
            raise ValidationError(errors)
        if len({l for l, _ in reqs}) != len(reqs):
            raise ValidationError([{"field": "label", "message": "buyer labels must be unique"}])
        return allocate(reqs, self.dataset, self.store.held_elsewhere(None))
