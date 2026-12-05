import unittest
from datetime import date

from matcher.data import base_name, clean_rows
from tests.helpers import DATASET, row


class TestProvidedDataset(unittest.TestCase):
    """What cleaning does to the real file. These numbers come from reading it."""

    def setUp(self):
        self.by_uid = DATASET.by_uid()

    def test_counts(self):
        self.assertEqual(DATASET.raw_rows, 1000)
        self.assertEqual(len(DATASET.suppliers), 990)   # 10 duplicate companies merged

    def test_uids_are_unique(self):
        uids = [s.uid for s in DATASET.suppliers]
        self.assertEqual(len(uids), len(set(uids)))

    def test_reused_ids_kept_apart(self):
        # VM1624 is used by two different companies in the CSV.
        self.assertEqual(self.by_uid["VM1624"].name, "Cauvery Steel Fabrication Co")
        self.assertEqual(self.by_uid["VM1624-2"].name, "Mandovi Steel Metal Works")

    def test_name_suffix_duplicates_merged(self):
        s = self.by_uid["VM1051"]
        self.assertIn("VM1901", " ".join(s.also_listed_as))
        self.assertNotIn("VM1901", self.by_uid)

    def test_impossible_on_time_values_become_unknown(self):
        self.assertIsNone(self.by_uid["VM1429"].on_time_pct)        # was 142.6% rated 'A'
        self.assertTrue(any("impossible" in w for w in self.by_uid["VM1429"].data_warnings))
        self.assertTrue(all(s.on_time_pct is None or 0 <= s.on_time_pct <= 100
                            for s in DATASET.suppliers))

    def test_missing_lead_time_stays_unknown(self):
        self.assertIsNone(self.by_uid["VM1150"].lead_time_weeks)

    def test_shared_expiry_cluster_flagged(self):
        flagged = [s for s in DATASET.suppliers
                   if any("shared by" in w for w in s.data_warnings)]
        self.assertEqual(len(flagged), 31)
        self.assertTrue(all(s.cert_expiry == date(2028, 6, 30) for s in flagged))

    def test_every_issue_says_what_was_done(self):
        self.assertTrue(all(i.action for i in DATASET.issues))


class TestCleaningRules(unittest.TestCase):

    def test_base_name(self):
        for n in ["Acme Works Pvt Ltd", "Acme Works Pvt. Ltd.", "Acme Works Private Limited",
                  "Acme Works LLP", "acme works"]:
            self.assertEqual(base_name(n), "acme works")

    def test_inactive_and_broken_rows_excluded(self):
        sups, issues = clean_rows([row(status="inactive"), row(min_order_qty="900", max_order_qty="100"),
                                   row(materials="")])
        self.assertEqual(sups, [])
        self.assertEqual(len(issues), 3)
        self.assertTrue(all("excluded" in i.action for i in issues))

    def test_lead_time_derived_from_days(self):
        sups, _ = clean_rows([row(lead_time_weeks="", lead_time_days="30")])
        self.assertEqual(sups[0].lead_time_weeks, 5)      # rounded up, never optimistic

    def test_inconsistent_lead_time_uses_longer(self):
        sups, issues = clean_rows([row(lead_time_weeks="3", lead_time_days="35")])
        self.assertEqual(sups[0].lead_time_weeks, 5)
        self.assertEqual(issues[0].field, "lead_time_days")

    def test_unreadable_expiry(self):
        sups, _ = clean_rows([row(certification_expiry="soon")])
        self.assertIsNone(sups[0].cert_expiry)

    def test_vocabulary_normalised(self):
        sups, _ = clean_rows([row(materials="Aluminum; SS304", certifications="ISO9001;as 9100d")])
        self.assertEqual(sups[0].materials, ("aluminium", "stainless steel"))
        self.assertEqual(sups[0].certifications, ("ISO 9001", "AS9100"))

    def test_same_company_twice_is_merged_but_different_company_same_id_is_not(self):
        sups, _ = clean_rows([row(), row(manufacturer_id="VM9002", name="Test Works Private Limited"),
                              row(name="Other Co", city="Chennai")])
        self.assertEqual([s.uid for s in sups], ["VM9001", "VM9001-2"])


if __name__ == "__main__":
    unittest.main()
