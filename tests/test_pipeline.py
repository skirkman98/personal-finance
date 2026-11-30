import io
import json
import os
import tempfile
import unittest
import urllib.error

os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()  # always a throwaway folder: tests must never touch real data
from pipeline import accounts, categorize, ledger, plaid_api, store  # noqa: E402

CREDS = {"client_id": "id", "secret": "s", "env": "sandbox"}


class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def http_error(code, body):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps(body).encode()))


class PlaidApi(unittest.TestCase):
    def setUp(self):
        self.real = (plaid_api.urlopen, plaid_api.sleep)
        plaid_api.sleep = lambda s: None

    def tearDown(self):
        plaid_api.urlopen, plaid_api.sleep = self.real

    def test_retries_network_then_succeeds(self):
        calls = []
        def fake(req, timeout=0):
            calls.append(1)
            if len(calls) < 3:
                raise urllib.error.URLError("dns")
            return FakeResp(b'{"ok": true}')
        plaid_api.urlopen = fake
        self.assertEqual(plaid_api.call("/x", {}, CREDS), {"ok": True})
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_retries(self):
        plaid_api.urlopen = lambda req, timeout=0: (_ for _ in ()).throw(ConnectionResetError())
        with self.assertRaises(plaid_api.PlaidError) as c:
            plaid_api.call("/x", {}, CREDS, retries=2)
        self.assertEqual(c.exception.code, "NETWORK")

    def test_4xx_not_retried_and_code_parsed(self):
        calls = []
        def fake(req, timeout=0):
            calls.append(1)
            raise http_error(400, {"error_code": "ITEM_LOGIN_REQUIRED", "error_message": "relink"})
        plaid_api.urlopen = fake
        with self.assertRaises(plaid_api.PlaidError) as c:
            plaid_api.call("/x", {}, CREDS)
        self.assertEqual((c.exception.code, len(calls)), ("ITEM_LOGIN_REQUIRED", 1))

    def test_5xx_retried(self):
        calls = []
        def fake(req, timeout=0):
            calls.append(1)
            if len(calls) == 1:
                raise http_error(503, {})
            return FakeResp(b"{}")
        plaid_api.urlopen = fake
        plaid_api.call("/x", {}, CREDS)
        self.assertEqual(len(calls), 2)

    def test_credentials_never_in_url_and_sent_in_body(self):
        seen = {}
        def fake(req, timeout=0):
            seen["url"], seen["body"] = req.full_url, json.loads(req.data)
            return FakeResp(b"{}")
        plaid_api.urlopen = fake
        plaid_api.call("/accounts/get", {"access_token": "t"}, CREDS)
        self.assertTrue(seen["url"].endswith("/accounts/get") and "secret" not in seen["url"])
        self.assertEqual(seen["body"]["client_id"], "id")


class Accounts(unittest.TestCase):
    def test_colliding_names_get_subtype(self):
        m = accounts.build_accounts_map([
            {"account_id": "1", "name": "Investment", "type": "investment", "subtype": "401k"},
            {"account_id": "2", "name": "Investment", "type": "investment", "subtype": "roth"},
            {"account_id": "3", "name": "Checking", "official_name": "TOTAL CHECKING", "type": "depository", "subtype": "checking"}])
        self.assertEqual(m["1"]["src"], "invest:Investment (401k)")
        self.assertEqual(m["2"]["src"], "invest:Investment (roth)")
        self.assertEqual(m["3"]["src"], "bank:TOTAL CHECKING")

    def test_bucket(self):
        self.assertEqual(accounts.bucket_for("investment", "401k"), "retirement")
        self.assertEqual(accounts.bucket_for("credit", "credit card"), "liability")


class Categorize(unittest.TestCase):
    rules = [(1, "contains", "NETFLIX", "Subscriptions & Memberships"), (2, "regex", r"\buber\b", "Transit")]

    def test_rule_wins(self):
        self.assertEqual(categorize.categorize("NETFLIX.COM", "Other", None, self.rules), "Subscriptions & Memberships")

    def test_keeps_known_existing(self):
        self.assertEqual(categorize.categorize("ZZZ", "Groceries", None, self.rules), "Groceries")

    def test_bank_category_fallback(self):
        pfc = {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_GROCERIES"}
        self.assertEqual(categorize.categorize("ZZZ", "Other", pfc, self.rules), "Groceries")

    def test_other(self):
        self.assertEqual(categorize.categorize("ZZZ", "Other", None, self.rules), "Other")

    def test_default_rules_load_and_match(self):
        self.assertEqual(categorize.categorize("STARBUCKS #12", "Other", None, categorize.load_rules()), "Dining & Entertainment")


def ptx(pid, d, amt, name="M", acct="a1"):
    return {"transaction_id": pid, "account_id": acct, "date": d, "amount": amt, "name": name}

ACCTS = {"a1": {"src": "card:Savor", "type": "credit", "subtype": "credit card"}}


class LedgerTests(unittest.TestCase):
    def test_plaid_add_modify_remove(self):
        L = ledger.Ledger()
        n = L.apply_plaid([ptx("p1", "2026-11-01", 10.0), ptx("p2", "2026-11-02", -5.0)], [], [], ACCTS)
        self.assertEqual((n["added"], len(L.rows)), (1, 1))  # deposits/payments (<=0) excluded by default
        L.rows[0]["category"] = "Groceries"
        L.apply_plaid([], [ptx("p1", "2026-11-01", 12.5)], [], ACCTS)
        self.assertEqual((L.rows[0]["amount"], L.rows[0]["category"]), (12.5, "Groceries"))  # category survives an update
        n = L.apply_plaid([], [], [{"transaction_id": "p1"}], ACCTS)
        self.assertEqual((n["removed"], len(L.rows)), (1, 0))

    def test_include_deposits(self):
        L = ledger.Ledger()
        L.apply_plaid([ptx("p2", "2026-11-02", -5.0)], [], [], ACCTS, include_deposits=True)
        self.assertEqual(len(L.rows), 1)

    def test_csv_ingest_never_removes_and_dedups(self):
        L = ledger.Ledger()
        rows = [{"date": "2026-01-05", "account": "card:Savor", "merchant": "A", "amount": 9.99}]
        self.assertEqual(L.ingest(rows)["added"], 1)
        self.assertEqual(L.ingest(rows)["duplicates"], 1)
        self.assertEqual(len(L.rows), 1)

    def test_reconcile_drops_csv_twin_of_plaid_row_and_moves_tag(self):
        L = ledger.Ledger()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0, "AMZN MKTP")], [], [], ACCTS)
        L.ingest([{"date": "2026-11-12", "account": "card:Savor", "merchant": "AMAZON.COM*X", "amount": 42.0, "tag": "Gifts"}])
        dropped = L.reconcile()
        self.assertEqual((len(dropped), len(L.rows), L.rows[0]["source"], L.rows[0].get("tag")), (1, 1, "plaid", "Gifts"))
        self.assertEqual(len(L.reconcile()), 0)  # idempotent

    def test_reconcile_is_one_to_one(self):
        L = ledger.Ledger()
        L.apply_plaid([ptx("p1", "2026-11-10", 3.0, "MTA")], [], [], ACCTS)
        L.ingest([{"date": "2026-11-10", "account": "card:Savor", "merchant": "MTA*NYCT PAYGO", "amount": 3.0},
                  {"date": "2026-11-10", "account": "card:Savor", "merchant": "MTA*NYCT PAYGO 2", "amount": 3.0}])
        self.assertEqual((len(L.reconcile()), len(L.rows)), (1, 2))  # one swipe in Plaid absorbs one CSV row only
        self.assertEqual((len(L.reconcile()), len(L.rows)), (0, 2))  # and a rerun must not let it absorb the other
        self.assertEqual((len(L.reconcile()), len(L.rows)), (0, 2))

    def test_reconcile_never_touches_history_before_first_plaid_row(self):
        L = ledger.Ledger()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([{"date": "2026-08-01", "account": "card:Savor", "merchant": "X", "amount": 42.0}])
        self.assertEqual(len(L.reconcile()), 0)

    def test_reconcile_needs_date_within_window(self):
        L = ledger.Ledger()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([{"date": "2026-11-20", "account": "card:Savor", "merchant": "X", "amount": 42.0}])
        self.assertEqual(len(L.reconcile()), 0)

    def test_older_csv_history_survives_when_plaid_row_removed(self):
        L = ledger.Ledger()
        L.ingest([{"date": "2025-03-01", "account": "card:Savor", "merchant": "Old", "amount": 5}])
        L.apply_plaid([ptx("p1", "2026-11-10", 1.0)], [], [], ACCTS)
        L.apply_plaid([], [], [{"transaction_id": "p1"}], ACCTS)
        self.assertEqual([r["merchant"] for r in L.rows], ["Old"])

    def test_save_load_roundtrip_atomic(self):
        L = ledger.Ledger([{"date": "2026-01-01", "account": "x", "merchant": "m", "amount": 1.0, "category": "Other", "source": "csv"}])
        L.save()
        self.assertEqual(len(ledger.Ledger.load().rows), 1)
        self.assertFalse([f for f in os.listdir(os.path.dirname(store.path(ledger.LEDGER))) if f.endswith(".tmp")])


if __name__ == "__main__":
    unittest.main()
