#!/usr/bin/env python3
"""HISTORICAL (superseded). The new pipeline never deletes manual rows; it marks them and excludes them from totals.
One-off: remove CSV rows that duplicate Plaid rows in the ORIGINAL private pipeline's data (the repo with
transactions-data/normalized_transactions.json), using this repo's reconcile rule.

Backs up the file, carries tags and top_100 worksheet annotations from each dropped row to the Plaid row that replaces
it. Run with --apply to write; without it, prints what would change.

    python3 tools/dedupe_legacy.py ~/Code/personal-finance [--apply]
"""
import copy
import csv
import importlib.util
import json
import os
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pipeline.ledger import Ledger  # noqa: E402


def main(repo, apply):
    repo = os.path.expanduser(repo)
    jp = os.path.join(repo, "transactions-data", "normalized_transactions.json")
    legacy = json.load(open(jp))
    rows = []
    for t in legacy:
        r = {"date": t["date"], "account": t["src"], "merchant": t["m"], "amount": t["amt"], "category": t["cat"],
             "source": "plaid" if t.get("pid") else "csv", "_orig": t}
        if t.get("tag"):
            r["tag"] = t["tag"]
        if t.get("absorbed"):
            r["absorbed"] = True
        rows.append(r)
    L = Ledger(rows)
    dropped = L.reconcile()
    gone = {id(r["_orig"]) for r in dropped}
    for csv_row, plaid_row in L.pairs:
        plaid_row["_orig"]["absorbed"] = True  # persisted in the legacy file so reruns stay idempotent
        if csv_row.get("tag") and not plaid_row["_orig"].get("tag"):
            plaid_row["_orig"]["tag"] = csv_row["tag"]
    kept = [t for t in legacy if id(t) not in gone]
    print("rows %d -> %d (dropped %d CSV rows, $%.2f)" % (len(legacy), len(kept), len(dropped), sum(r["amount"] for r in dropped)))

    # top_100 worksheet: move annotations from a dropped row to its twin
    spec = importlib.util.spec_from_file_location("top100", os.path.join(repo, "transactions-data", "refresh_top_100.py"))
    top = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(top)
    cp = top.CSV_PATH
    sheet = list(csv.DictReader(open(cp, newline=""))) if os.path.exists(cp) else []
    def k(date, acct_src, amt, desc):
        return (top.fmt_date(date), top.account_label(acct_src), top.fmt_amt(amt), desc)
    by_key = {(r["Date"], r["Account"], r["Amount"], r["Description"]): r for r in sheet}
    moved = 0
    for csv_row, plaid_row in L.pairs:
        src = by_key.get(k(csv_row["date"], csv_row["account"], csv_row["amount"], csv_row["merchant"]))
        if not src or not (src["Notes"] or src["My Category"] != src["Auto Category"]):
            continue
        tw = by_key.get(k(plaid_row["date"], plaid_row["account"], plaid_row["amount"], plaid_row["merchant"]))
        if tw is not None:
            if not tw["Notes"] and tw["My Category"] == tw["Auto Category"]:
                tw["My Category"], tw["Notes"] = src["My Category"], src["Notes"]
                moved += 1
        else:  # twin not in the sheet yet: re-key the annotated row to it so refresh_top_100 finds it
            src["Date"], src["Description"] = top.fmt_date(plaid_row["date"]), plaid_row["merchant"]
            by_key[(src["Date"], src["Account"], src["Amount"], src["Description"])] = src
            moved += 1
    print("worksheet annotations carried to the Plaid row: %d" % moved)
    if not apply:
        print("dry run: nothing written. Add --apply.")
        return
    shutil.copyfile(jp, jp + ".pre-dedupe.bak")
    with open(jp, "w") as f:
        json.dump(kept, f, separators=(",", ":"))
    if sheet:
        with open(cp + ".pre-dedupe.bak", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(sheet[0].keys()))
            w.writeheader()
            w.writerows([r for r in csv.DictReader(open(cp, newline=""))])
        with open(cp, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(sheet[0].keys()))
            w.writeheader()
            w.writerows(sheet)
    print("written; backups: %s.pre-dedupe.bak and top_100_transactions.csv.pre-dedupe.bak" % jp)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        sys.exit(2)
    main(args[0], "--apply" in sys.argv)
