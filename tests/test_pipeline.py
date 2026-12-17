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

    def test_transfer_words_without_a_bank_category(self):
        self.assertEqual(categorize.categorize("Online Payment Thank You", "Other", None, self.rules), "Transfers & Payments")
        self.assertEqual(categorize.categorize("Zelle money sent to A Friend", "Other", None, self.rules), "Other")

    def test_income_from_bank_category(self):
        self.assertEqual(categorize.categorize("ACME PAYROLL", "Other", {"primary": "INCOME"}, self.rules), "Income")

    def test_pin_beats_rules(self):
        rows = [{"merchant": "NETFLIX.COM", "category": "Other", "pin": "Travel"}, {"merchant": "NETFLIX.COM", "category": "Other"}]
        categorize.apply(rows, self.rules)
        self.assertEqual([r["category"] for r in rows], ["Travel", "Subscriptions & Memberships"])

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


class DailyHistory(unittest.TestCase):
    """pipeline/history.py: real snapshots stay exact; missing days are filled and marked estimated."""

    @staticmethod
    def snap(d, src, typ, sub, cur):
        return {"date": d, "src": src, "type": typ, "subtype": sub, "current": cur}

    def test_card_gap_is_filled_from_the_ledger_and_invest_is_interpolated(self):
        from pipeline import history
        snaps = [self.snap("2026-01-01", "card:X", "credit", "credit card", 100.0), self.snap("2026-01-04", "card:X", "credit", "credit card", 160.0),
                 self.snap("2026-01-01", "invest:Y", "investment", "brokerage", 1000.0), self.snap("2026-01-04", "invest:Y", "investment", "brokerage", 1300.0)]
        led = [{"account": "card:X", "date": "2026-01-02", "amount": 40.0, "source": "plaid"},
               {"account": "card:X", "date": "2026-01-04", "amount": 20.0, "source": "plaid"}]
        rows = {r["date"]: r for r in history.build(snaps, led)}
        self.assertEqual(sorted(rows), ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"])
        self.assertEqual(rows["2026-01-01"]["credit"], 100.0)          # real day is untouched
        self.assertNotIn("estimated", rows["2026-01-01"])
        self.assertEqual(rows["2026-01-02"]["credit"], 140.0)           # 160 on the 4th, minus that day's 20 charge
        self.assertEqual(rows["2026-01-03"]["credit"], 140.0)
        self.assertEqual(rows["2026-01-02"]["investment"], 1100.0)      # a third of the way
        self.assertTrue(rows["2026-01-02"]["estimated"])

    def test_bank_balance_moves_the_other_way_and_manual_balances_hold(self):
        from pipeline import history
        snaps = [self.snap("2026-02-01", "bank:C", "depository", "checking", 500.0), self.snap("2026-02-03", "bank:C", "depository", "checking", 380.0)]
        led = [{"account": "bank:C", "date": "2026-02-02", "amount": 120.0, "source": "plaid"}]
        man = [{"date": "2026-02-03", "key": "art", "kind": "illiquid", "balance": 50000.0}]
        rows = {r["date"]: r for r in history.build(snaps, led, man)}
        self.assertEqual(rows["2026-02-02"]["cash"], 380.0)             # spent 120 on the 2nd, so still 380 at the end of the day
        self.assertEqual(rows["2026-02-01"]["illiquid"], 50000.0)       # first typed balance is held backward
        self.assertEqual(rows["2026-02-03"]["illiquid"], 50000.0)

    def test_empty(self):
        from pipeline import history
        self.assertEqual(history.build([], []), [])


class ImportedHistory(unittest.TestCase):
    """Imported balance series carry an account back before its first snapshot; days with missing accounts go to `partial`."""

    @staticmethod
    def snap(d, src, typ, sub, cur):
        return {"date": d, "src": src, "type": typ, "subtype": sub, "current": cur}

    def test_import_extends_retirement_back_and_the_total_starts_when_everyone_has_data(self):
        from pipeline import history
        snaps = [self.snap("2026-03-01", "invest:K", "investment", "401k", 120.0), self.snap("2026-03-03", "invest:K", "investment", "401k", 140.0),
                 self.snap("2026-03-02", "invest:B", "investment", "brokerage", 50.0), self.snap("2026-03-03", "invest:B", "investment", "brokerage", 60.0)]
        imp = [{"srcs": ["invest:K"], "points": [{"date": "2026-02-27", "balance": 90.0}, {"date": "2026-03-01", "balance": 120.0}]}]
        full, partial = history.build_all(snaps, [], [], imp)
        self.assertEqual([r["date"] for r in full], ["2026-03-02", "2026-03-03"])        # first day the brokerage exists
        self.assertEqual([r["date"] for r in partial], ["2026-02-27", "2026-02-28", "2026-03-01"])
        p = {r["date"]: r for r in partial}
        self.assertEqual(p["2026-02-27"]["retirement"], 90.0)
        self.assertEqual(p["2026-02-28"]["retirement"], 105.0)                            # straight line between imported points
        self.assertEqual(p["2026-03-01"]["retirement"], 120.0)
        self.assertEqual(p["2026-02-28"]["known"], ["retirement"])                         # the brokerage is not known yet
        self.assertEqual(p["2026-02-28"]["investment"], 0.0)

    def test_manual_balances_stay_out_of_the_partial_stretch(self):
        from pipeline import history
        snaps = [self.snap("2026-03-01", "invest:K", "investment", "401k", 100.0), self.snap("2026-03-02", "invest:B", "investment", "brokerage", 10.0),
                 self.snap("2026-03-03", "invest:B", "investment", "brokerage", 10.0)]
        imp = [{"srcs": ["invest:K"], "points": [{"date": "2026-02-28", "balance": 95.0}, {"date": "2026-03-01", "balance": 100.0}]}]
        man = [{"date": "2026-03-03", "key": "art", "kind": "illiquid", "balance": 500.0}]
        full, partial = history.build_all(snaps, [], man, imp)
        self.assertTrue(all(r["illiquid"] == 0.0 for r in partial))
        self.assertEqual(full[0]["illiquid"], 500.0)

    def test_dated_series_fills_the_partial_stretch_and_typed_balances_take_over(self):
        from pipeline import history
        snaps = [self.snap("2026-03-01", "invest:K", "investment", "401k", 100.0), self.snap("2026-03-02", "invest:B", "investment", "brokerage", 10.0),
                 self.snap("2026-03-03", "invest:B", "investment", "brokerage", 10.0)]
        imp = [{"srcs": ["invest:K"], "points": [{"date": "2026-02-27", "balance": 95.0}, {"date": "2026-03-01", "balance": 100.0}]}]
        man = [{"date": "2026-03-03", "key": "art", "kind": "illiquid", "balance": 700.0}]
        ser = [{"key": "art", "kind": "illiquid", "points": [{"date": "2026-02-28", "balance": 400.0}, {"date": "2026-03-02", "balance": 650.0}]}]
        full, partial = history.build_all(snaps, [], man, imp, ser)
        p = {r["date"]: r for r in partial}
        self.assertEqual(p["2026-02-27"]["illiquid"], 0.0)                 # before its first point: not owned yet
        self.assertEqual(p["2026-02-28"]["illiquid"], 400.0)               # held, not interpolated
        self.assertEqual(p["2026-03-01"]["illiquid"], 400.0)
        self.assertIn("illiquid", p["2026-02-27"]["known"])               # complete on every day, so the chart draws it
        f = {r["date"]: r for r in full}
        self.assertEqual(f["2026-03-02"]["illiquid"], 650.0)               # the series carries a full-history day before typed balances
        self.assertEqual(f["2026-03-03"]["illiquid"], 700.0)               # the typed balance wins from its first day

    def test_a_late_card_does_not_hold_the_full_stretch_back(self):
        from pipeline import history
        snaps = [self.snap("2026-03-01", "bank:C", "depository", "checking", 500.0), self.snap("2026-03-02", "bank:C", "depository", "checking", 510.0),
                 self.snap("2026-03-03", "bank:C", "depository", "checking", 520.0),
                 self.snap("2026-03-02", "card:V", "credit", "credit card", 40.0), self.snap("2026-03-03", "card:V", "credit", "credit card", 45.0)]
        full, partial = history.build_all(snaps, [])
        self.assertEqual([r["date"] for r in full], ["2026-03-01", "2026-03-02", "2026-03-03"])   # the card starts a day later
        self.assertEqual(partial, [])
        f = {r["date"]: r for r in full}
        self.assertEqual(f["2026-03-01"]["credit"], 0.0)                                        # its balance is left out before its own data
        self.assertTrue(f["2026-03-01"]["debts_partial"])
        self.assertEqual(f["2026-03-02"]["credit"], 40.0)
        self.assertNotIn("debts_partial", f["2026-03-02"])

    def test_no_import_means_no_partial(self):
        from pipeline import history
        snaps = [self.snap("2026-03-01", "invest:K", "investment", "401k", 120.0), self.snap("2026-03-02", "invest:K", "investment", "401k", 121.0)]
        full, partial = history.build_all(snaps, [])
        self.assertEqual(len(full), 2)
        self.assertEqual(partial, [])
