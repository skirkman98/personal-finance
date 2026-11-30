#!/usr/bin/env python3
"""Annotate ledger rows with Venmo detail (counterparty and note). ANNOTATE ONLY: no row is added, removed or recategorized,
so nothing is counted twice.

A Venmo payment funded from a bank account already appears in the ledger as a "Withdrawal from VENMO ..." row. This matches
each such payment (same amount, date within 3 days, one to one) to that row and attaches:
    annotation = {"source": "venmo", "counterparty": ..., "note": ..., "venmo_id": ...}
Venmo-balance payments, payments received and transfers are not spending and stay in the statements and parsed.json only.

    python3 tools/import_venmo.py            # dry run
    python3 tools/import_venmo.py --apply
Reads <data folder>/imports/venmo/*.csv.
"""
import csv
import glob
import os
import sys
from collections import Counter
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from pipeline import ledger, store  # noqa: E402


def _d(s):
    return date(int(s[:4]), int(s[5:7]), int(s[8:10]))


def read_statements(folder):
    rows = []
    for f in sorted(glob.glob(os.path.join(folder, "*.csv"))):
        lines = list(csv.reader(open(f, encoding="utf-8")))
        hdr = next((l for l in lines if len(l) > 2 and l[1] == "ID"), None)
        if not hdr:
            continue
        for l in lines[lines.index(hdr) + 1:]:
            if len(l) < 10 or not l[1].strip():
                continue
            r = dict(zip(hdr, l))
            try:
                amt = float(r["Amount (total)"].replace("$", "").replace(",", "").replace(" ", ""))
            except ValueError:
                continue
            rows.append({"id": r["ID"], "date": r["Datetime"][:10], "type": r["Type"], "status": r["Status"], "note": r["Note"],
                         "from": r["From"], "to": r["To"], "amount": amt, "funding": r["Funding Source"]})
    return rows


def main(apply):
    folder = store.path("imports", "venmo")
    rows = read_statements(folder)
    names = Counter(n for r in rows for n in (r["from"], r["to"]) if n)
    owner = names.most_common(1)[0][0] if names else ""   # the account holder appears in nearly every row
    paid = [r for r in rows if r["amount"] < 0 and r["type"] in ("Payment", "Charge") and r["status"] == "Complete"
            and "Venmo balance" not in r["funding"]]
    with store.lock():
        L = ledger.Ledger.load()
        cands = [r for r in L.rows if "VENMO" in r["merchant"].upper() and not r.get("superseded_by")]
        used, matched, unmatched = set(), [], []
        for v in sorted(paid, key=lambda r: r["date"]):
            best, gap = None, 4
            for i, t in enumerate(cands):
                if i in used or abs(t["amount"] + v["amount"]) > 0.01:
                    continue
                g = abs((_d(t["date"]) - _d(v["date"])).days)
                if g < gap:
                    best, gap = i, g
            if best is None:
                unmatched.append(v)
                continue
            used.add(best)
            other = v["to"] if v["to"] and v["to"] != owner else v["from"]
            matched.append((cands[best], {"source": "venmo", "counterparty": other, "note": v["note"], "venmo_id": v["id"]}))
        print("Venmo rows read: %d | bank-funded payments I paid: %d" % (len(rows), len(paid)))
        print("  matched to a ledger Venmo withdrawal: %d" % len(matched))
        print("  not matched (no ledger row to annotate; likely funded another way or outside ledger dates): %d" % len(unmatched))
        print("Ledger rows mentioning VENMO: %d (%d would be annotated, %d left as they are)"
              % (len(cands), len(matched), len(cands) - len(matched)))
        if not apply:
            print("\ndry run: nothing written. Add --apply.")
            return
        for row, ann in matched:
            row["annotation"] = ann
        L.save()
        print("\nAnnotated %d rows. No rows added, removed or recategorized." % len(matched))


if __name__ == "__main__":
    main("--apply" in sys.argv)
