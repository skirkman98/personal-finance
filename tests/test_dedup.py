import os
import tempfile
import unittest

os.environ.setdefault("HOUSEHOLD_DATA", tempfile.mkdtemp())
from pipeline import dedup, export, importer, store, sync  # noqa: E402
from pipeline.ledger import Ledger  # noqa: E402


def item(iid, linked, accounts):
    return {"institution_name": "Vanguard", "item_id": iid, "access_token": "t", "kind": "brokerage", "linked_at": linked,
            "accounts": {"%s-%d" % (iid, i): {"src": s, "type": "investment", "subtype": "brokerage", "mask": m}
                         for i, (s, m) in enumerate(accounts)}}


def snap(src, value, day="2026-12-12"):
    return {"date": day, "institution": "Vanguard", "src": src, "type": "investment", "subtype": "brokerage", "current": value,
            "available": None, "limit": None}


class Dedup(unittest.TestCase):
    def setUp(self):
        self.old = os.environ.get("HOUSEHOLD_DATA")
        os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()
        os.makedirs(store.path("institutions"), exist_ok=True)

    def tearDown(self):
        os.environ["HOUSEHOLD_DATA"] = self.old

    def household(self, items, history, manual=(), manual_history=(), config=None):
        for i, it in enumerate(items):
            store.write_json(store.path("institutions", "v%d.json" % i), it)
        store.write_json(store.path("balances", "history.json"), history)
        store.write_json(store.path("manual.json"), list(manual))
        store.write_json(store.path("balances", "manual_history.json"), list(manual_history))
        store.write_json(store.path("config.json"), config or {})

    def total(self):
        return sum(a["balance"] for a in export.build()[0]["accounts"])

    def test_one_account_seen_by_two_logins_is_counted_once_and_can_be_reversed(self):
        a = item("mom", "2026-12-01", [("invest:Joint", "1234")])
        b = item("dad", "2026-12-02", [("invest:Joint", "1234")])
        dedup.unique_labels([("a", a), ("b", b)])
        twin = b["accounts"]["dad-0"]["src"]
        self.assertNotEqual(twin, "invest:Joint")
        self.household([a, b], [snap("invest:Joint", 500000), snap(twin, 500000)])
        self.assertEqual(self.total(), 500000)
        self.assertEqual(export.build()[0]["history"][-1]["investment"], 500000)
        store.write_json(store.path("config.json"), {"dedup": {"%s>invest:Joint" % twin: False}})
        self.assertEqual(self.total(), 1000000)

    def test_same_name_but_different_accounts_both_count(self):
        a = item("mom", "2026-12-01", [("invest:Individual", "1111")])
        b = item("dad", "2026-12-02", [("invest:Individual", "2222")])
        dedup.unique_labels([("b", b), ("a", a)])
        self.assertEqual(a["accounts"]["mom-0"]["src"], "invest:Individual")  # the first login keeps its name and history
        self.assertEqual(b["accounts"]["dad-0"]["src"], "invest:Individual ··2222")
        self.household([a, b], [snap("invest:Individual", 300), snap("invest:Individual ··2222", 700)])
        self.assertEqual(self.total(), 1000)

    def test_two_same_named_accounts_under_one_login_both_count(self):
        a = item("dad", "2026-12-01", [("invest:Individual", "1111"), ("invest:Individual", "2222")])
        dedup.unique_labels([("a", a)])
        self.assertEqual([m["src"] for m in a["accounts"].values()], ["invest:Individual", "invest:Individual ··2222"])

    def test_typed_in_account_later_connected_is_counted_once_and_keeps_its_past(self):
        typed = {"id": "my-vanguard", "src": "manual:my-vanguard", "name": "My Vanguard", "institution": "Vanguard",
                 "kind": "investment", "balance": 1000000}
        self.household([item("mom", "2026-12-12", [("invest:Brokerage", "1234")])], [snap("invest:Brokerage", 1004000)],
                       [typed], [{"date": "2026-12-01", "key": "my-vanguard", "kind": "investment", "balance": 1000000}])
        bundle = export.build()[0]
        self.assertEqual([a["balance"] for a in bundle["accounts"]], [1004000])
        self.assertEqual([(h["date"], h["investment"]) for h in (bundle["history"][0], bundle["history"][-1])],
                         [("2026-12-01", 1000000), ("2026-12-12", 1004000)])

    def test_a_looser_match_is_only_suggested_until_confirmed(self):
        typed = {"id": "v", "name": "Vanguard savings", "institution": "Vanguard", "kind": "retirement", "balance": 970}
        self.household([item("mom", "2026-12-12", [("invest:Brokerage", "1234")])], [snap("invest:Brokerage", 1000)], [typed])
        self.assertEqual(self.total(), 1970)
        store.write_json(store.path("config.json"), {"dedup": {"v>invest:Brokerage": True}})
        self.assertEqual(self.total(), 1000)

    def test_other_banks_and_kinds_are_left_alone(self):
        typed = [{"id": "f", "name": "Fidelity", "institution": "Fidelity", "kind": "investment", "balance": 1000},
                 {"id": "c", "name": "Vanguard cash", "institution": "Vanguard", "kind": "cash", "balance": 1000}]
        self.household([item("mom", "2026-12-12", [("invest:Brokerage", "1234")])], [snap("invest:Brokerage", 1000)], typed)
        self.assertEqual(self.total(), 3000)

    def test_a_match_survives_market_moves_and_an_edited_balance(self):
        typed = {"id": "v", "src": "manual:v", "name": "V", "institution": "Vanguard", "kind": "investment", "balance": 1000000}
        it = item("mom", "2026-12-12", [("invest:Brokerage", "1234")])
        self.household([it], [snap("invest:Brokerage", 1004000)], [typed])
        export.write(lambda *_: None)
        for balance in (1015000, 1060000):
            store.write_json(store.path("balances", "history.json"), [snap("invest:Brokerage", balance)])
            self.assertEqual(self.total(), balance)
        store.write_json(store.path("manual.json"), [dict(typed, balance=0)])
        self.assertEqual(self.total(), 1060000)

    def test_a_reconnected_or_stalled_login_does_not_double_history(self):
        a, b = item("old", "2026-12-01", [("invest:B", "1234")]), item("new", "2026-12-05", [("invest:B ··1234", "1234")])
        self.household([a, b], [snap("invest:B", 500000, "2026-12-05"), snap("invest:B ··1234", 500000, "2026-12-05"),
                                snap("invest:B ··1234", 501000)])
        bundle = export.build()[0]
        self.assertEqual([x["balance"] for x in bundle["accounts"]], [501000])
        self.assertEqual([h["investment"] for h in (bundle["history"][0], bundle["history"][-1])], [500000, 501000])

    def test_an_unrelated_first_match_does_not_hide_a_real_one(self):
        items = [item(n, "2026-12-0%d" % i, [(s, "9999")]) for i, (n, s) in enumerate((("a", "x:A"), ("b", "x:B"), ("c", "x:C")), 1)]
        self.household(items, [snap("x:A", 100), snap("x:B", 7000), snap("x:C", 7000)])
        self.assertEqual(self.total(), 7100)

    def test_saying_same_replaces_the_earlier_match_and_kinds_must_agree(self):
        choices = dedup.choose({"v>invest:A": True}, "v>invest:B", True, {"v"})
        self.assertEqual(choices, {"v>invest:A": False, "v>invest:B": True})
        self.assertFalse(dedup.compatible("credit", "investment"))

    def test_merging_into_a_bank_account_keeps_its_ledger_history(self):
        typed = {"id": "c", "name": "Chase checking", "institution": "Chase", "kind": "cash", "balance": 100}
        it = {"institution_name": "Chase", "item_id": "i", "access_token": "t", "kind": "bank",
              "accounts": {"1": {"src": "bank:Checking", "type": "depository", "subtype": "checking", "mask": "1111"}}}
        row = dict(snap("bank:Checking", 100), institution="Chase", type="depository", subtype="checking")
        self.household([it], [row], [typed], [{"date": "2026-12-01", "key": "c", "kind": "cash", "balance": 100}])
        led = Ledger.load()
        led.rows.append({"pid": "p", "account": "bank:Checking", "item": "i", "date": "2026-01-05", "amount": 5.0,
                         "merchant": "x", "source": "plaid", "category": "Other"})
        led.save()
        self.assertEqual(export.build()[0]["history"][0]["date"], "2026-01-05")

    def test_reconnecting_a_login_linked_before_masks_were_saved(self):
        old, new = item("old", "2026-12-01", [("invest:B", None)]), item("new", "2026-12-12", [("invest:B ··1234", "1234")])
        self.household([old, new], [snap("invest:B", 500000, "2026-12-05"), snap("invest:B ··1234", 540000)])
        bundle = export.build()[0]
        self.assertEqual([x["balance"] for x in bundle["accounts"]], [540000])
        self.assertEqual(bundle["history"][-1]["investment"], 540000)

    def test_one_missed_refresh_never_merges_two_peoples_accounts(self):
        a, b = item("mom", "", [("invest:Individual", None)]), item("dad", "2026-12-01", [("invest:Individual ··2222", "2222")])
        self.household([a, b], [snap("invest:Individual", 500000, "2026-12-11"), snap("invest:Individual ··2222", 90000, "2026-12-11"),
                                snap("invest:Individual ··2222", 90000)])
        export.write(lambda *_: None)
        self.assertFalse(store.config().get("dedup"))
        store.write_json(store.path("balances", "history.json"), [snap("invest:Individual", 500000), snap("invest:Individual ··2222", 90000)])
        self.assertEqual(self.total(), 590000)

    def test_a_merged_account_stays_when_its_login_stops_reporting(self):
        typed = {"id": "v", "name": "V", "institution": "Vanguard", "kind": "investment", "balance": 1000}
        self.household([item("mom", "2026-12-01", [("invest:A", "1")]), item("dad", "2026-12-02", [("invest:Z", "2")])],
                       [snap("invest:A", 1000, "2026-12-11"), snap("invest:Z", 5, "2026-12-11"), snap("invest:Z", 5)], [typed],
                       config={"dedup": {"v>invest:A": True}})
        self.assertEqual(self.total(), 1005)

    def test_typed_history_before_the_first_plaid_transaction_is_kept(self):
        typed = {"id": "c", "name": "Chase checking", "institution": "Chase", "kind": "cash", "balance": 100}
        it = {"institution_name": "Chase", "item_id": "i", "access_token": "t", "kind": "bank",
              "accounts": {"1": {"src": "bank:Checking", "type": "depository", "subtype": "checking", "mask": "1111"}}}
        row = dict(snap("bank:Checking", 100), institution="Chase", type="depository", subtype="checking")
        self.household([it], [row], [typed], [{"date": "2026-01-01", "key": "c", "kind": "cash", "balance": 100}])
        led = Ledger.load()
        led.rows.append({"pid": "p", "account": "bank:Checking", "item": "i", "date": "2026-12-10", "amount": 5.0,
                         "merchant": "x", "source": "plaid", "category": "Other"})
        led.save()
        self.assertEqual(export.build()[0]["history"][0]["date"], "2026-01-01")

    def test_a_mortgage_is_a_loan_not_a_credit_card(self):
        it = {"institution_name": "Chase", "item_id": "i", "access_token": "t", "kind": "bank",
              "accounts": {"1": {"src": "loan:Mortgage", "type": "loan", "subtype": "mortgage"}}}
        row = dict(snap("loan:Mortgage", 1000), institution="Chase", type="loan", subtype="mortgage")
        self.household([it], [row])
        self.assertEqual([a["kind"] for a in export.build()[0]["accounts"]], ["loan"])

    def test_bank_codes_read_like_names_and_any_account_can_be_renamed(self):
        a = item("mom", "2026-12-01", [("invest:ROLLOVER_IRA", "1111"), ("invest:JOINT_TENANTS_WROS (brokerage)", "2222")])
        b = item("dad", "2026-12-02", [("invest:ROLLOVER_IRA \u00b7\u00b79rzx", "3333")])
        self.household([a, b], [snap("invest:ROLLOVER_IRA", 1), snap("invest:JOINT_TENANTS_WROS (brokerage)", 2),
                                snap("invest:ROLLOVER_IRA \u00b7\u00b79rzx", 3)])
        names = lambda: sorted(x["name"] for x in export.build()[0]["accounts"])
        self.assertEqual(names(), ["Joint Brokerage", "Rollover IRA \u00b7\u00b71111", "Rollover IRA \u00b7\u00b73333"])
        ids = sorted(x["id"] for x in export.build()[0]["accounts"])
        rid = [x["id"] for x in export.build()[0]["accounts"] if x["name"].endswith("3333")][0]
        importer.edit_account(rid, "Dad rollover IRA")
        self.assertIn("Dad rollover IRA", names())
        self.assertEqual(sorted(x["id"] for x in export.build()[0]["accounts"]), ids)

    def test_ledger_rows_follow_a_renamed_account(self):
        a = item("mom", "2026-12-01", [("bank:Checking", "1111")])
        b = item("dad", "2026-12-02", [("bank:Checking", "2222")])
        for i, it in enumerate((a, b)):
            store.write_json(store.path("institutions", "v%d.json" % i), it)
        led = Ledger.load()
        led.rows.append({"pid": "p1", "account": "bank:Checking", "item": "dad", "date": "2026-12-02", "amount": 5.0,
                         "merchant": "x", "source": "plaid", "category": "Other"})
        sync.separate_logins(led)
        self.assertEqual(led.rows[0]["account"], "bank:Checking ··2222")


if __name__ == "__main__":
    unittest.main()
