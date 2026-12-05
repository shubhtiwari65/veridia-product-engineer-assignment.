import json
import random
import unittest
from dataclasses import replace
from datetime import date, timedelta

from matcher.data import Dataset, clean_rows
from matcher.engine import eligible, match, run_checks
from tests.helpers import BUYER_B, DATASET, req, row


def tiny(*rows):
    sups, issues = clean_rows(list(rows))
    return Dataset(tuple(sups), tuple(issues), "test", "test", len(rows))


class TestBriefScenarios(unittest.TestCase):

    def test_buyer_a(self):
        res = match(req(), DATASET)
        self.assertEqual(res["total_matches"], 33)
        self.assertEqual(len(res["matches"]), 10)

    def test_buyer_b_has_exactly_one_option(self):
        res = match(req(**{**BUYER_B}), DATASET)
        self.assertEqual([m["uid"] for m in res["matches"]], ["VM1006"])

    def test_vm1006_suits_both_buyers(self):
        self.assertIn("VM1006", [e["uid"] for e in eligible(req(), DATASET)])


class TestDeterminism(unittest.TestCase):

    def test_same_request_same_answer(self):
        a = json.dumps(match(req(), DATASET), sort_keys=True)
        b = json.dumps(match(req(), DATASET), sort_keys=True)
        self.assertEqual(a, b)

    def test_row_order_does_not_matter(self):
        shuffled = list(DATASET.suppliers)
        random.Random(7).shuffle(shuffled)
        other = replace(DATASET, suppliers=tuple(shuffled))
        self.assertEqual(match(req(limit=50), DATASET)["matches"],
                         match(req(limit=50), other)["matches"])

    def test_answer_depends_on_as_of_not_the_clock(self):
        # VM1101 holds ISO 9001 that expired on 2026-10-25.
        s = DATASET.by_uid()["VM1101"]
        early = req(material="titanium", process="CNC milling", quantity=1500, as_of="2026-09-01")
        late = req(material="titanium", process="CNC milling", quantity=1500, as_of="2026-12-05")
        self.assertTrue(all(c.ok for c in run_checks(early, s)))
        self.assertFalse(all(c.ok for c in run_checks(late, s)))


class TestCertificateTiming(unittest.TestCase):
    """The certificate must be valid on the day the parts are ready, not just today."""

    def _ok(self, expiry):
        ds = tiny(row(certification_expiry=expiry))          # lead time 4 weeks
        return match(req(as_of="2026-12-05"), ds)["total_matches"] == 1

    def test_boundary(self):
        ready = date(2026, 12, 5) + timedelta(weeks=4)
        self.assertTrue(self._ok(ready.isoformat()))
        self.assertFalse(self._ok((ready - timedelta(days=1)).isoformat()))
        self.assertFalse(self._ok("2026-11-30"))             # already expired

    def test_lapse_within_a_year_warns_about_repeat_batches(self):
        res = match(req(), tiny(row(certification_expiry="2027-06-01")))
        self.assertTrue(any("repeat batches" in w for w in res["matches"][0]["warnings"]))


class TestBuckets(unittest.TestCase):

    def test_unknown_lead_time_needs_confirmation_not_ranked(self):
        res = match(req(), tiny(row(lead_time_weeks="", lead_time_days="")))
        self.assertEqual(res["total_matches"], 0)
        self.assertEqual(len(res["needs_confirmation"]), 1)

    def test_near_miss_explains_the_one_failure(self):
        res = match(req(quantity=6000), tiny(row()))
        self.assertEqual(res["near_misses"][0]["failed"], ["6,000 is outside its order range 100-5,000"])

    def test_wrong_material_is_not_a_near_miss(self):
        self.assertEqual(match(req(), tiny(row(materials="brass")))["near_misses"], [])

    def test_quantity_boundaries_inclusive(self):
        ds = tiny(row())
        self.assertEqual(match(req(quantity=100), ds)["total_matches"], 1)
        self.assertEqual(match(req(quantity=5000), ds)["total_matches"], 1)
        self.assertEqual(match(req(quantity=99), ds)["total_matches"], 0)

    def test_transit_time_reduces_allowed_lead_time(self):
        ds = tiny(row(lead_time_weeks="4", lead_time_days="28"))
        self.assertEqual(match(req(within_weeks=6, transit_weeks=2), ds)["total_matches"], 1)
        self.assertEqual(match(req(within_weeks=6, transit_weeks=3), ds)["total_matches"], 0)


class TestScoring(unittest.TestCase):

    def test_every_match_passes_every_check(self):
        res = match(req(limit=50), DATASET)
        by_uid = DATASET.by_uid()
        for m in res["matches"]:
            self.assertTrue(all(c.ok for c in run_checks(req(), by_uid[m["uid"]])), m["uid"])

    def test_breakdown_adds_up_and_is_bounded(self):
        for m in match(req(limit=50), DATASET)["matches"]:
            self.assertTrue(0 <= m["score"] <= 100)
            self.assertAlmostEqual(sum(b["points"] for b in m["score_breakdown"]), m["score"], delta=0.35)

    def test_sorted_best_first(self):
        scores = [m["score"] for m in match(req(limit=50), DATASET)["matches"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_impossible_on_time_value_does_not_win(self):
        good = row(manufacturer_id="VM1", on_time_delivery_pct="96")
        bogus = row(manufacturer_id="VM2", name="Bogus Ltd", city="Chennai", on_time_delivery_pct="142.6")
        res = match(req(), tiny(good, bogus))
        self.assertEqual([m["uid"] for m in res["matches"]], ["VM1", "VM2"])

    def test_funnel_accounts_for_everyone(self):
        res = match(req(), DATASET)
        self.assertEqual(res["funnel"][-1]["remaining"], res["total_matches"])
        removed = sum(f.get("removed", 0) for f in res["funnel"])
        self.assertEqual(len(DATASET.suppliers) - removed, res["total_matches"])


if __name__ == "__main__":
    unittest.main()
