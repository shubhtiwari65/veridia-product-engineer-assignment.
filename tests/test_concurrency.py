import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from matcher.allocate import allocate
from matcher.service import MatchingService
from matcher.store import HoldConflict, Store
from tests.helpers import AS_OF, BUYER_A, BUYER_B, DATASET, req


def fresh_service():
    db = Path(tempfile.mkdtemp()) / "t.db"
    return MatchingService(DATASET, Store(db), today=lambda: AS_OF)


class TestRevisions(unittest.TestCase):

    def test_change_creates_revision_and_old_answer_is_replayable(self):
        svc = fresh_service()
        first = svc.create_request(BUYER_A)
        rid = first["request"]["id"]
        svc.revise_request(rid, dict(BUYER_A, quantity=4000))
        v1 = svc.get_request(rid, revision=1)
        v2 = svc.get_request(rid)
        self.assertEqual(v2["request"]["revision"], 2)
        self.assertEqual(v1["result"]["requirement"]["quantity"], 1000)
        self.assertEqual(v2["result"]["requirement"]["quantity"], 4000)
        self.assertEqual(json.dumps(v1["result"]["matches"], sort_keys=True),
                         json.dumps(first["result"]["matches"], sort_keys=True))

    def test_revision_answered_as_of_today_unless_set(self):
        svc = fresh_service()
        rid = svc.create_request(BUYER_A)["request"]["id"]
        later = MatchingService(DATASET, svc.store, today=lambda: AS_OF + timedelta(days=30))
        no_date = {k: v for k, v in BUYER_A.items() if k != "as_of"}
        out = later.revise_request(rid, no_date)
        self.assertEqual(out["result"]["requirement"]["as_of"], "2027-01-04")
        # and the first revision still answers as of its own date
        self.assertEqual(later.get_request(rid, 1)["result"]["requirement"]["as_of"], "2026-12-05")

    def test_revision_releases_old_holds(self):
        svc = fresh_service()
        rid = svc.create_request(BUYER_B)["request"]["id"]
        svc.hold(rid, "VM1006")
        out = svc.revise_request(rid, dict(BUYER_B, within_weeks=8))
        self.assertEqual(len(out["holds_released"]), 1)
        self.assertEqual(svc.store.held_elsewhere(None), {})


class TestHolds(unittest.TestCase):

    def test_two_buyers_racing_for_the_same_capacity(self):
        """20 threads each try to hold 1,000 of VM1006's 1,500 units: exactly one wins."""
        svc = fresh_service()
        rids = [svc.create_request(dict(BUYER_A))["request"]["id"] for _ in range(20)]
        wins, conflicts = [], []
        barrier = threading.Barrier(len(rids))

        def attempt(rid):
            barrier.wait()
            try:
                wins.append(svc.hold(rid, "VM1006"))
            except HoldConflict as e:
                conflicts.append(e)

        threads = [threading.Thread(target=attempt, args=(r,)) for r in rids]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(wins), 1)
        self.assertEqual(len(conflicts), 19)

    def test_hold_is_idempotent(self):
        svc = fresh_service()
        rid = svc.create_request(BUYER_B)["request"]["id"]
        self.assertEqual(svc.hold(rid, "VM1006")["id"], svc.hold(rid, "VM1006")["id"])

    def test_expired_hold_frees_capacity(self):
        svc = fresh_service()
        a = svc.create_request(BUYER_B)["request"]["id"]
        b = svc.create_request(BUYER_B)["request"]["id"]
        past = datetime.now(timezone.utc) - timedelta(hours=72)
        svc.store.place_hold(a, "VM1006", 1500, 1500, now=past)
        self.assertEqual(svc.hold(b, "VM1006")["quantity"], 1500)

    def test_cannot_hold_a_supplier_that_does_not_match(self):
        svc = fresh_service()
        rid = svc.create_request(BUYER_B)["request"]["id"]
        with self.assertRaises(ValueError):
            svc.hold(rid, "VM1229")            # aluminium shop, buyer wants stainless
        with self.assertRaises(KeyError):
            svc.hold(rid, "VM0000")

    def test_closed_request_cannot_hold(self):
        svc = fresh_service()
        rid = svc.create_request(BUYER_B)["request"]["id"]
        svc.store.close_request(rid)
        with self.assertRaises(ValueError):
            svc.hold(rid, "VM1006")

    def test_other_buyers_see_contention_warnings(self):
        svc = fresh_service()
        b = svc.create_request(BUYER_B)["request"]["id"]
        view = svc.match(dict(BUYER_A, limit=50))
        vm1006 = next(m for m in view["matches"] if m["uid"] == "VM1006")
        self.assertTrue(any(b in w for w in vm1006["warnings"]))
        svc.hold(b, "VM1006")
        view = svc.match(dict(BUYER_A, limit=50))
        vm1006 = next(m for m in view["matches"] if m["uid"] == "VM1006")
        self.assertFalse(vm1006["availability"]["can_hold"])

    def test_holds_never_change_ranking(self):
        svc = fresh_service()
        before = [m["uid"] for m in svc.match(dict(BUYER_A, limit=50))["matches"]]
        b = svc.create_request(BUYER_B)["request"]["id"]
        svc.hold(b, "VM1006")
        after = [m["uid"] for m in svc.match(dict(BUYER_A, limit=50))["matches"]]
        self.assertEqual(before, after)


class TestAllocation(unittest.TestCase):

    def test_buyer_with_fewest_options_served_first(self):
        plan = allocate([("A", req()), ("B", req(**BUYER_B))], DATASET)
        self.assertEqual(plan["service_order"], ["B", "A"])
        rec = {p["buyer"]: p["recommended"]["uid"] for p in plan["plan"]}
        self.assertEqual(rec["B"], "VM1006")
        self.assertNotEqual(rec["A"], "VM1006")
        self.assertEqual(plan["contested_suppliers"][0]["uid"], "VM1006")

    def test_arrival_order_does_not_change_outcome(self):
        p1 = allocate([("A", req()), ("B", req(**BUYER_B))], DATASET)
        p2 = allocate([("B", req(**BUYER_B)), ("A", req())], DATASET)
        rec = lambda p: {x["buyer"]: x["recommended"]["uid"] for x in p["plan"]}
        self.assertEqual(rec(p1), rec(p2))

    def test_second_buyer_with_same_sole_option_is_told_why(self):
        plan = allocate([("B1", req(**BUYER_B)), ("B2", req(**BUYER_B))], DATASET)
        b2 = next(p for p in plan["plan"] if p["buyer"] == "B2")
        self.assertIsNone(b2["recommended"])
        self.assertEqual(b2["outcome"], "every suitable supplier is out of capacity")
        self.assertIn("B1", b2["passed_over"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
