import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path

from matcher.cli import main as cli_main
from matcher.parse import parse_text
from matcher.requirement import validate_requirement
from matcher.server import make_handler
from matcher.service import MatchingService
from matcher.store import Store
from tests.helpers import AS_OF, BUYER_A, BUYER_B, DATASET


class TestRuleParser(unittest.TestCase):

    def test_brief_wording(self):
        d = parse_text("About 1,000 aluminium CNC parts with ISO 9001, within six weeks")["draft"]
        self.assertEqual(d, {"material": "aluminium", "process": "CNC machining", "quantity": 1000,
                             "certifications": ["ISO 9001"], "within_weeks": 6})
        validate_requirement(d, today=AS_OF)   # the draft is a valid request

    def test_german_buyer_from_the_brief(self):
        out = parse_text("A buyer in Germany is looking for aluminium parts, machined to order, "
                         "in batches of a few thousand over time. Quality certification matters.")
        self.assertEqual(out["draft"]["quantity"], 3000)
        self.assertEqual(out["draft"]["destination"], "Germany")
        self.assertTrue(any("which one" in n for n in out["notes"]))   # asks, does not guess

    def test_numbers_that_are_not_quantities(self):
        d = parse_text("Al 6061 milled brackets, 2000 pcs, IATF-16949, 2 months")["draft"]
        self.assertEqual(d["quantity"], 2000)
        self.assertEqual(d["within_weeks"], 8)
        d = parse_text("cast iron castings 500 pcs by 2027-03-01")["draft"]
        self.assertEqual((d["process"], d["quantity"], d["needed_by"]), ("casting", 500, "2027-03-01"))

    def test_ambiguity_reported(self):
        out = parse_text("steel welding 300 units")
        self.assertNotIn("material", out["draft"])
        self.assertTrue(any("ambiguous" in n for n in out["notes"]))


class TestAIParserGuardRails(unittest.TestCase):

    def test_model_output_filtered_to_known_fields(self):
        fake = lambda _: ('Sure! {"material": "aluminium", "process": "CNC milling", "quantity": 1200,'
                          ' "rank_first": "VM1229", "notes": ["Which certificate?"]}')
        out = parse_text("some text", llm=fake)
        self.assertEqual(out["method"], "llm")
        self.assertNotIn("rank_first", out["draft"])
        self.assertEqual(out["draft"]["quantity"], 1200)

    def test_model_failure_falls_back_to_rules(self):
        def broken(_):
            raise TimeoutError
        out = parse_text("1000 aluminium CNC parts", llm=broken)
        self.assertEqual(out["method"], "rules")
        self.assertEqual(out["draft"]["quantity"], 1000)

    def test_garbage_from_model_falls_back(self):
        out = parse_text("1000 aluminium CNC parts", llm=lambda _: "no json here")
        self.assertEqual(out["method"], "rules")


class TestHTTP(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        svc = MatchingService(DATASET, Store(Path(tempfile.mkdtemp()) / "t.db"), today=lambda: AS_OF)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc, quiet=True))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def call(self, method, path, body=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        r = urllib.request.Request(self.base + path, data=data, method=method,
                                   headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_status_codes(self):
        self.assertEqual(self.call("POST", "/api/match", BUYER_A)[0], 200)
        self.assertEqual(self.call("POST", "/api/match", raw=b"{nope")[0], 400)
        self.assertEqual(self.call("POST", "/api/match", {"material": "steel"})[0], 400)
        self.assertEqual(self.call("GET", "/api/nothing")[0], 404)
        self.assertEqual(self.call("GET", "/api/requests/REQ-00000000")[0], 404)

    def test_hold_conflict_is_409(self):
        _, b = self.call("POST", "/api/requests", BUYER_B)
        _, a = self.call("POST", "/api/requests", BUYER_A)
        self.assertEqual(self.call("POST", f"/api/requests/{b['request']['id']}/holds",
                                   {"supplier_uid": "VM1006"})[0], 201)
        code, body = self.call("POST", f"/api/requests/{a['request']['id']}/holds",
                               {"supplier_uid": "VM1006"})
        self.assertEqual(code, 409)
        self.assertEqual(body["held_by_others"], 1500)

    def test_allocate_endpoint(self):
        code, body = self.call("POST", "/api/allocate", {"buyers": [
            {"label": "A", "requirement": BUYER_A}, {"label": "B", "requirement": BUYER_B}]})
        self.assertEqual(code, 200)
        self.assertEqual(body["service_order"], ["B", "A"])
        code, _ = self.call("POST", "/api/allocate", {"buyers": "both"})
        self.assertEqual(code, 400)

    def test_requests_listing_revision_validation_and_holds(self):
        code, created = self.call("POST", "/api/requests", BUYER_A)
        self.assertEqual(code, 201)
        rid = created["request"]["id"]

        code, listed = self.call("GET", "/api/requests")
        self.assertEqual(code, 200)
        self.assertTrue(any(r["id"] == rid for r in listed["requests"]))

        self.assertEqual(self.call("GET", f"/api/requests/{rid}?revision=abc")[0], 400)
        self.assertEqual(self.call("GET", f"/api/requests/{rid}?revision=0")[0], 400)
        self.assertEqual(self.call("POST", "/api/parse", {"text": {"bad": 1}})[0], 400)

        code, hold = self.call("POST", f"/api/requests/{rid}/holds", {"supplier_uid": "VM1229"})
        self.assertEqual(code, 201)
        self.assertEqual(self.call("DELETE", f"/api/holds/{hold['id']}")[0], 200)
        self.assertEqual(self.call("DELETE", f"/api/holds/{hold['id']}")[0], 200)
        self.assertEqual(self.call("DELETE", "/api/holds/999999")[0], 404)
        self.assertEqual(self.call("POST", f"/api/requests/{rid}/close")[0], 200)


class TestCLI(unittest.TestCase):

    def test_allocate_subcommand_json(self):
        buyers_path = Path(tempfile.mkdtemp()) / "buyers.json"
        buyers_path.write_text(json.dumps({"buyers": [
            {"label": "A", "requirement": BUYER_A},
            {"label": "B", "requirement": BUYER_B},
        ]}), encoding="utf-8")
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli_main(["allocate", "--buyers-file", str(buyers_path), "--json"])
        out = json.loads(buf.getvalue())
        self.assertEqual(out["service_order"], ["B", "A"])

    def test_allocate_subcommand_invalid_file_exits_2(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            cli_main(["allocate", "--buyers-file", "does-not-exist.json"])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
