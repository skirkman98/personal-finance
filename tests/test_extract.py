import base64
import io
import json
import os
import tempfile
import unittest
import urllib.error

os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()
from pipeline import extract, store  # noqa: E402
from tests.test_service import Base, FakeResp  # noqa: E402


def draft(**kw):
    s = {"institution": "Test Bank", "account_name": "Everyday Checking", "last4": "1234", "kind": "cash",
         "period_start": "2026-01-01", "period_end": "2026-01-31", "opening_balance": 1000.0, "closing_balance": 940.5,
         "transactions": [{"date": "2026-01-05", "description": "COFFEE SHOP", "amount": 4.5},
                          {"date": "2026-01-09", "description": "GROCERY MART", "amount": 56.0},
                          {"date": "2026-01-15", "description": "PAYROLL", "amount": -1.0}]}
    s.update(kw)
    return {"statements": [s]}


class FakeClaude:
    def __init__(self, d):
        self.d, self.calls = d, []

    def __call__(self, req, timeout=0):
        self.calls.append(json.loads(req.data))
        return FakeResp(json.dumps({"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(self.d)}]}).encode())


class Validate(unittest.TestCase):
    def test_cash_balance_check(self):
        v = extract.validate(draft())["statements"][0]
        self.assertEqual(v["check"], {"ok": True, "diff": 0.0})         # 1000 - (4.5 + 56 - 1) = 940.5

    def test_credit_balance_check_uses_the_other_sign(self):
        d = draft(kind="credit", opening_balance=200.0, closing_balance=259.5)
        self.assertTrue(extract.validate(d)["statements"][0]["check"]["ok"])     # 200 + 59.5

    def test_mismatch_is_reported_not_blocked(self):
        v = extract.validate(draft(closing_balance=900.0))["statements"][0]
        self.assertEqual((v["check"]["ok"], v["check"]["diff"]), (False, -40.5))
        self.assertEqual(len(v["transactions"]), 3)

    def test_bad_rows_are_dropped_and_counted(self):
        d = draft()
        d["statements"][0]["transactions"] += [{"date": "Jan 5", "description": "x", "amount": 1}, {"date": "2026-01-20", "description": "", "amount": 2},
                                               {"date": "2026-01-21", "description": "nan", "amount": float("nan")}]
        r = extract.validate(d)
        self.assertEqual((len(r["statements"][0]["transactions"]), r["dropped_rows"]), (3, 3))

    def test_missing_balances_skip_the_check(self):
        self.assertIsNone(extract.validate(draft(opening_balance=None))["statements"][0]["check"]["ok"])


class Extract(unittest.TestCase):
    def setUp(self):
        os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-KEY"
        self.fake = FakeClaude(draft())
        self.saved = extract.urlopen
        extract.urlopen = self.fake

    def tearDown(self):
        extract.urlopen = self.saved
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def test_pdf_read_saved_and_a_repeat_costs_nothing(self):
        a = extract.extract("jan.pdf", b"%PDF-fake")
        self.assertEqual((len(a["statements"][0]["transactions"]), a["duplicate"]), (3, False))
        body = self.fake.calls[0]
        self.assertEqual(body["messages"][0]["content"][0]["type"], "document")
        self.assertIn("json_schema", json.dumps(body["output_config"]))
        b = extract.extract("jan-again.pdf", b"%PDF-fake")
        self.assertTrue(b["duplicate"])
        self.assertEqual(len(self.fake.calls), 1)
        files = os.listdir(store.path("imports", "statements"))
        self.assertTrue(any(f.endswith("jan.pdf") for f in files))
        mode = os.stat(os.path.join(store.path("imports", "statements"), [f for f in files if f.endswith("jan.pdf")][0])).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_image_and_unsupported_types(self):
        extract.extract("shot.png", b"\x89PNG")
        self.assertEqual(self.fake.calls[0]["messages"][0]["content"][0]["type"], "image")
        with self.assertRaises(extract.ExtractError) as c:
            extract.extract("photo.heic", b"x")
        self.assertEqual(c.exception.code, "BAD_TYPE")

    def test_no_key_stops_before_the_file_is_kept(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        saved = extract._keychain_get
        extract._keychain_get = lambda: None
        try:
            with self.assertRaises(extract.ExtractError) as c:
                extract.extract("a.pdf", b"%PDF")
        finally:
            extract._keychain_get = saved
        self.assertEqual(c.exception.code, "NO_KEY")
        self.assertFalse(os.path.isdir(store.path("imports", "statements")) and os.listdir(store.path("imports", "statements")))

    def test_bad_key_message_has_no_key_in_it(self):
        def boom(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 401, "x", {}, io.BytesIO(b'{"error":{"message":"invalid x-api-key"}}'))
        extract.urlopen = boom
        with self.assertRaises(extract.ExtractError) as c:
            extract.extract("a.pdf", b"%PDF")
        self.assertNotIn("sk-ant", c.exception.message)

    def test_to_import_new_and_existing_accounts(self):
        st = extract.validate(draft())["statements"]
        accts, txns = extract.to_import(st, [{"new": {"name": "Everyday Checking", "institution": "Test Bank", "kind": "cash"}, "set_balance": True}])
        self.assertEqual((accts[0]["id"], accts[0]["balance"], len(txns)), ("everyday-checking-test-bank", 940.5, 3))
        self.assertEqual(txns[0]["account"], "everyday-checking-test-bank")
        accts, txns = extract.to_import(st, [{"account": "chk"}])
        self.assertEqual((accts, len(txns)), ([], 3))
        self.assertEqual(extract.to_import(st, [{"skip": True}]), ([], []))


class Service(Base):
    def setUp(self):
        super().setUp()
        os.environ["ANTHROPIC_API_KEY"] = "sk-ant-test-KEY"
        self.fake_claude = FakeClaude(draft())
        self.saved_extract = extract.urlopen
        extract.urlopen = self.fake_claude

    def tearDown(self):
        extract.urlopen = self.saved_extract
        os.environ.pop("ANTHROPIC_API_KEY", None)
        super().tearDown()

    def test_drop_review_commit_then_again_adds_nothing(self):
        st, d, _ = self.req("POST", "/api/extract", {"name": "jan.pdf", "data": base64.b64encode(b"%PDF-x").decode()})
        self.assertEqual(st, 200)
        choice = {"new": {"name": "Everyday Checking", "institution": "Test Bank", "kind": "cash"}, "set_balance": True}
        body = {"statements": d["statements"], "choices": [choice]}
        st, n, _ = self.req("POST", "/api/extract/commit", body)
        self.assertEqual(st, 200)
        self.assertEqual(n["added"], 2)                      # the paycheck deposit is left out: spending-only ledger
        self.assertEqual(n["deposits_skipped"], 1)
        self.assertEqual(self.req("POST", "/api/extract/commit", body)[1]["added"], 0)

    def test_key_is_never_in_a_response(self):
        st, raw, _ = self.raw("GET", "/api/extract/key", headers={"X-Household-Token": self.token})
        self.assertEqual(st, 200)
        self.assertNotIn(b"sk-ant", raw)
        self.assertTrue(json.loads(raw)["present"])

    def test_bad_input_and_demo(self):
        self.assertEqual(self.req("POST", "/api/extract", {"name": "a.pdf", "data": "***"})[0], 400)
        self.assertEqual(self.req("POST", "/api/extract/commit", {"statements": [{}], "choices": []})[0], 400)
        self.req("POST", "/api/demo", {"on": True})
        for p in ("/api/extract", "/api/extract/commit", "/api/extract/key"):
            self.assertEqual(self.req("POST", p, {})[0], 409, p)


if __name__ == "__main__":
    unittest.main()
