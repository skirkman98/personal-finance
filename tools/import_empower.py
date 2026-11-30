#!/usr/bin/env python3
"""Extend ledger history from an Empower (Personal Capital) "Download transactions in CSV" export.

Adds only OUTFLOWS (deposits stay out of the ledger by policy) and only rows dated BEFORE the earliest existing ledger row
for that account, so the overlap with Plaid and earlier CSVs is never double counted. Nothing is ever deleted.
The account mapping lives in the data folder's config.json, not in this repo:
    "empower_map": {"Everyday Checking": "bank:Checking", "Travel Card": "card:Travel Visa", ...}   (name in Empower -> ledger account)

    python3 tools/import_empower.py FILE.csv            # dry run: prints what would be added
    python3 tools/import_empower.py FILE.csv --apply
"""
import csv
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pipeline import categorize, export, ledger, store  # noqa: E402

# Empower category -> this project's taxonomy. Merchant rules (rules.csv) still win; this is the fallback.
CATEGORY = {
    "Restaurants": "Dining & Entertainment", "Bars": "Dining & Entertainment", "Cafe": "Dining & Entertainment",
    "Entertainment": "Dining & Entertainment", "Hobbies": "Dining & Entertainment", "Alcohol & Drugs": "Dining & Entertainment",
    "Transit": "Transit", "Gasoline/Fuel": "Transit", "Automotive": "Transit", "Travel": "Travel",
    "General Merchandise": "Shopping & Merchandise", "Clothing": "Shopping & Merchandise", "Electronics": "Shopping & Merchandise",
    "Home Improvement": "Shopping & Merchandise", "Home Maintenance": "Shopping & Merchandise", "Corner Store": "Shopping & Merchandise",
    "Office Supplies": "Shopping & Merchandise", "Postage & Shipping": "Shopping & Merchandise", "Pets/Pet Care": "Shopping & Merchandise",
    "Groceries": "Groceries", "Online Services": "Subscriptions & Memberships", "Dues & Subscriptions": "Subscriptions & Memberships",
    "Advertising": "Subscriptions & Memberships", "Telephone": "Housing & Utilities", "Utilities": "Housing & Utilities",
    "Rent": "Housing & Utilities", "Insurance": "Housing & Utilities", "Cable/Satellite": "Housing & Utilities",
    "Service Charges/Fees": "Debt & Fees", "Loans": "Debt & Fees", "Healthcare/Medical": "Health & Personal Care",
    "Personal Care": "Health & Personal Care", "ATM/Cash": "Cash & P2P (Unresolved)", "Taxes": "Taxes",
    "Charitable Giving": "Charitable Giving & Gifts", "Gifts": "Charitable Giving & Gifts",
}


def main(path, apply):
    cfg = store.config()
    amap = cfg.get("empower_map")
    if not amap:
        raise SystemExit('config.json has no "empower_map" (Empower account name -> ledger src)')
    with store.lock():
        L = ledger.Ledger.load()
        first = {}
        for r in L.rows:
            first[r["account"]] = min(first.get(r["account"], r["date"]), r["date"])
        rows = list(csv.DictReader(open(path, newline="")))
        add, skipped = [], Counter()
        for r in rows:
            src = amap.get(r["Account"])
            if not src:
                skipped["unmapped account"] += 1
                continue
            amt = float(r["Amount"])
            if amt >= 0:
                skipped["inflow (deposits stay out)"] += 1
                continue
            if r["Date"] >= first.get(src, "9999-99-99"):
                skipped["already covered by ledger dates"] += 1
                continue
            add.append({"date": r["Date"], "account": src, "merchant": r["Description"], "amount": round(-amt, 2),
                        "category": CATEGORY.get(r["Category"], "Other")})
        by = Counter(a["account"] for a in add)
        span = {s: (min(a["date"] for a in add if a["account"] == s), max(a["date"] for a in add if a["account"] == s)) for s in by}
        print("Would add %d rows (outflows older than existing coverage):" % len(add))
        for s, n in by.most_common():
            print("  %-30s %5d rows  %s .. %s" % (s, n, *span[s]))
        for k, v in skipped.items():
            print("  skipped %-34s %5d" % (k, v))
        if not apply:
            print("\ndry run: nothing written. Add --apply.")
            return
        n = L.ingest(add, "csv")
        active = {i["item_id"] for _, i in store.institutions() if i.get("item_id")}
        n["covered_by_plaid"] = len(L.reconcile(active))
        categorize.apply(L.rows)
        L.save()
        print("\nIngested: %(added)d added, %(duplicates)d already present, %(covered_by_plaid)d covered by Plaid." % n)
        export.write()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        sys.exit(2)
    main(args[0], "--apply" in sys.argv)
