import csv
import os
import tempfile
import unittest

os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()
from pipeline import categorize, ledger, store  # noqa: E402
from tests.test_service import Base  # noqa: E402


def rows():
    return [{"date": "2026-01-05", "account": "bank:A", "merchant": "Sq *bluedoor Llc", "amount": 20.0, "category": "Other", "source": "csv"},
            {"date": "2026-01-09", "account": "bank:A", "merchant": "Sq *bluedoor Llc", "amount": 30.0, "category": "Other", "source": "csv"},
            {"date": "2026-01-10", "account": "bank:A", "merchant": "Sq *blue cafe", "amount": 5.0, "category": "Dining & Entertainment", "source": "csv"},
            {"date": "2026-01-11", "account": "bank:A", "merchant": "Whole Foods", "amount": 50.0, "category": "Groceries", "source": "csv"}]


class AddRule(unittest.TestCase):
    def setUp(self):
        os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()

    def test_dry_run_reports_and_writes_nothing(self):
        r = categorize.add_rule("blue", "Dining & Entertainment", rows=rows(), dry_run=True)
        self.assertEqual((r["matches"], r["from_other"], r["also_moves"]), (3, 2, {}))
        self.assertFalse(os.path.exists(store.path("rules.csv")))

    def test_rule_is_appended_last_default_rules_are_kept_and_rows_move(self):
        rs = rows()
        r = categorize.add_rule("bluedoor", "Dining & Entertainment", rows=rs)
        self.assertEqual((r["matches"], r["changed"]), (2, 2))
        self.assertEqual([t["category"] for t in rs], ["Dining & Entertainment"] * 3 + ["Groceries"])
        body = list(csv.reader(open(store.path("rules.csv"))))
        self.assertEqual(body[0][:4], ["Priority", "MatchType", "Pattern", "Category"])
        self.assertTrue(len(body) > 5)                                   # the built-in rules were copied first
        last = body[-1]
        self.assertEqual((last[1], last[2], last[3]), ("contains", "bluedoor", "Dining & Entertainment"))
        self.assertEqual(int(last[0]), max(int(x[0]) for x in body[1:-1]) + 1)   # lowest priority: nothing existing is overridden
        self.assertEqual(oct(os.stat(store.path("rules.csv")).st_mode & 0o777), "0o600")

    def test_same_rule_twice_is_not_duplicated(self):
        categorize.add_rule("bluedoor", "Dining & Entertainment", rows=rows())
        n = len(list(csv.reader(open(store.path("rules.csv")))))
        r = categorize.add_rule("bluedoor", "Dining & Entertainment", rows=rows())
        self.assertTrue(r.get("already_had"))
        self.assertEqual(len(list(csv.reader(open(store.path("rules.csv"))))), n)

    def test_a_broad_pattern_warns_about_rows_it_would_pull_from_other_categories(self):
        r = categorize.add_rule("sq *", "Shopping & Merchandise", rows=rows(), dry_run=True)
        self.assertEqual(r["also_moves"], {"Dining & Entertainment": 1})

    def test_guards(self):
        for args in (("ab", "Groceries"), ("", "Groceries"), ("whole", "Other"), ("whole", "Made Up Category"), ("a\nb c", "Groceries")):
            with self.assertRaises(categorize.RuleError, msg=str(args)):
                categorize.add_rule(*args, rows=rows())
        with self.assertRaises(categorize.RuleError):
            categorize.add_rule("whole", "Groceries", match="regex", rows=rows())

    def test_pinned_rows_keep_their_category_and_exact_match_is_exact(self):
        rs = rows()
        rs[0]["pin"] = "Travel"
        categorize.add_rule("Sq *bluedoor Llc", "Dining & Entertainment", match="exact", rows=rs)
        self.assertEqual((rs[0]["category"], rs[1]["category"], rs[2]["category"]), ("Travel", "Dining & Entertainment", "Dining & Entertainment"))


class Service(Base):
    def test_endpoint_dry_run_then_apply_updates_the_bundle(self):
        self.req("POST", "/api/refresh", {}); self.wait_refresh()
        led = ledger.Ledger.load()
        led.ingest([{"date": "2026-01-05", "account": "bank:Checking", "merchant": "Quirky Shop Brooklyn", "amount": 12.0, "category": "Other"}], "csv")
        led.save()
        st, d, _ = self.req("POST", "/api/rules", {"pattern": "quirky shop", "category": "Shopping & Merchandise", "dry_run": True})
        self.assertEqual((st, d["matches"], d["from_other"]), (200, 1, 1))
        self.assertFalse(os.path.exists(store.path("rules.csv")))
        st, d, _ = self.req("POST", "/api/rules", {"pattern": "quirky shop", "category": "Shopping & Merchandise"})
        self.assertEqual((st, d["changed"]), (200, 1))
        b = store.read_json(store.path("exports", "finance-bundle.json"))
        self.assertEqual([t["category"] for t in b["transactions"] if t["merchant"].startswith("Quirky")], ["Shopping & Merchandise"])

    def test_bad_rule_and_demo(self):
        st, d, _ = self.req("POST", "/api/rules", {"pattern": "x", "category": "Groceries"})
        self.assertEqual((st, d.get("code")), (400, "BAD_RULE"))
        self.req("POST", "/api/demo", {"on": True})
        self.assertEqual(self.req("POST", "/api/rules", {"pattern": "quirky", "category": "Groceries"})[0], 409)


class GovernmentPayments(unittest.TestCase):
    def test_taxes_are_not_charity_and_old_rows_are_repaired(self):
        tax = {"primary": "GOVERNMENT_AND_NON_PROFIT", "detailed": "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"}
        gift = {"primary": "GOVERNMENT_AND_NON_PROFIT", "detailed": "GOVERNMENT_AND_NON_PROFIT_DONATIONS"}
        dmv = {"primary": "GOVERNMENT_AND_NON_PROFIT", "detailed": "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES"}
        giving = "Charitable Giving & Gifts"
        self.assertEqual(categorize.categorize("COUNTY TREASURER", giving, tax, []), "Taxes")
        self.assertEqual(categorize.categorize("COUNTY TREASURER", None, tax, []), "Taxes")
        self.assertEqual(categorize.categorize("SHELTER", None, gift, []), giving)
        self.assertEqual(categorize.categorize("DMV", giving, dmv, []), "Other")


if __name__ == "__main__":
    unittest.main()
