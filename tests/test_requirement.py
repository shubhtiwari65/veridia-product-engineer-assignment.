import unittest
from datetime import date

from matcher.requirement import ValidationError, validate_requirement
from tests.helpers import AS_OF, BUYER_A


def check(**overrides):
    return validate_requirement(dict(BUYER_A, **overrides), today=AS_OF)


def fields(exc):
    return [e["field"] for e in exc.errors]


class TestValidation(unittest.TestCase):

    def test_synonyms(self):
        r, _ = check(material="Aluminum", process="machined to order", certifications="iso9001:2015")
        self.assertEqual(r.material, "aluminium")
        self.assertEqual(r.processes, ("CNC milling", "CNC turning"))
        self.assertEqual(r.certifications, ("ISO 9001",))

    def test_ambiguous_material_is_refused_not_guessed(self):
        with self.assertRaises(ValidationError) as cm:
            check(material="steel")
        self.assertIn("ambiguous", cm.exception.errors[0]["message"])

    def test_unknown_values(self):
        with self.assertRaises(ValidationError) as cm:
            check(material="unobtainium", process="3D printing", certifications=["ISO 27001"])
        self.assertEqual(fields(cm.exception), ["material", "process", "certifications"])

    def test_quantity_inputs(self):
        self.assertEqual(check(quantity="1,000")[0].quantity, 1000)
        self.assertEqual(check(quantity=1500.0)[0].quantity, 1500)
        for bad in [0, -5, 1.5, "abc", True, None, "", 10**9, [1000]]:
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                check(quantity=bad)

    def test_all_errors_reported_together(self):
        with self.assertRaises(ValidationError) as cm:
            validate_requirement({}, today=AS_OF)
        self.assertEqual(set(fields(cm.exception)), {"material", "process", "quantity"})

    def test_deadline_forms(self):
        r, _ = check(within_weeks=None, needed_by="2027-01-20")
        self.assertEqual(r.within_weeks, 6)          # 46 days -> 6 whole weeks
        with self.assertRaises(ValidationError):
            check(needed_by="2027-01-20")            # both given
        with self.assertRaises(ValidationError):
            check(within_weeks=None, needed_by="2026-12-07")   # less than a week away
        with self.assertRaises(ValidationError):
            check(within_weeks=None, needed_by="31/01/2027")   # wrong format

    def test_transit_cannot_eat_the_whole_deadline(self):
        r, _ = check(within_weeks=10, transit_weeks=5)
        self.assertEqual(r.production_weeks_allowed, 5)
        with self.assertRaises(ValidationError):
            check(within_weeks=4, transit_weeks=4)

    def test_as_of_default_and_explicit(self):
        r, _ = validate_requirement({k: v for k, v in BUYER_A.items() if k != "as_of"}, today=AS_OF)
        self.assertEqual(r.as_of, AS_OF)
        self.assertEqual(check(as_of="2027-03-01")[0].as_of, date(2027, 3, 1))
        with self.assertRaises(ValidationError):
            check(as_of="1990-01-01")

    def test_unknown_fields_warned_not_fatal(self):
        _, warnings = check(colour="red")
        self.assertTrue(any("colour" in w for w in warnings))

    def test_non_object(self):
        with self.assertRaises(ValidationError):
            validate_requirement(["aluminium"], today=AS_OF)

    def test_round_trip_through_storage(self):
        r, _ = check(material="alu", process="cnc", certifications="ISO9001")
        again, _ = validate_requirement(r.to_input(), today=date(2030, 1, 1))
        self.assertEqual(r, again)


if __name__ == "__main__":
    unittest.main()
