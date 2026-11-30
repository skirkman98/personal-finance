"""The per-household transaction ledger: append-only in spirit, one row per real-world transaction.

Row: {date, account (src), merchant, amount, category, source ("plaid"|"csv"), pid?, bank_category?, tag?}
amount: positive = money out (spending), negative = money in. Plaid and the bundle schema agree on this.

Plaid rows are updated or removed by pid when Plaid says so. CSV and bundle rows never expire, which is how history
older than Plaid's ~90-day backfill survives. reconcile() removes a CSV row only when it is the same transaction as a
Plaid row (same account, same amount, date within 3 days, one to one), so overlap is never double counted.
"""
from datetime import date as _date, timedelta

from . import store

LEDGER = "ledger/transactions.json"
OVERLAP_DAYS = 3


def _d(s):
    return _date(int(s[:4]), int(s[5:7]), int(s[8:10]))


def key(r):
    return (r["date"], r["account"], round(r["amount"], 2), r["merchant"])


class Ledger:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.reindex()

    @classmethod
    def load(cls):
        return cls(store.read_json(store.path(LEDGER), []))

    def save(self):
        store.write_json(store.path(LEDGER), [r for r in self.rows if r is not None])

    def reindex(self):
        self.rows = [r for r in self.rows if r is not None]
        self.by_pid = {r["pid"]: i for i, r in enumerate(self.rows) if r.get("pid")}
        self.keys = {key(r) for r in self.rows}
        self.plaid_by_amt = {}
        for r in self.rows:
            if r.get("source") == "plaid":
                self.plaid_by_amt.setdefault((r["account"], round(r["amount"], 2)), []).append(r["date"])

    # ---- Plaid ----
    @staticmethod
    def plaid_row(t, src):
        return {"date": t["date"], "account": src, "merchant": t.get("merchant_name") or t.get("name") or "",
                "amount": t["amount"], "category": "Other", "source": "plaid", "pid": t["transaction_id"],
                "bank_category": t.get("personal_finance_category")}

    def apply_plaid(self, added, modified, removed, accounts, include_deposits=False):
        """Apply one Item's sync result. Returns counts. `accounts` is the Item's {account_id: {src,...}} map."""
        from .accounts import account_src
        n = {"added": 0, "modified": 0, "removed": 0, "skipped": 0}
        for t in added:
            if not include_deposits and t["amount"] <= 0:
                continue
            row = self.plaid_row(t, account_src(accounts, t["account_id"]))
            if row["pid"] in self.by_pid or key(row) in self.keys:
                n["skipped"] += 1
                continue
            self.rows.append(row)
            self.by_pid[row["pid"]] = len(self.rows) - 1
            self.keys.add(key(row))
            self.plaid_by_amt.setdefault((row["account"], round(row["amount"], 2)), []).append(row["date"])
            n["added"] += 1
        for t in modified:
            i = self.by_pid.get(t["transaction_id"])
            if i is not None:
                old = self.rows[i]
                new = self.plaid_row(t, account_src(accounts, t["account_id"]))
                new["category"] = old.get("category", "Other")
                if old.get("tag"):
                    new["tag"] = old["tag"]
                self.rows[i] = new
                n["modified"] += 1
            elif include_deposits or t["amount"] > 0:
                row = self.plaid_row(t, account_src(accounts, t["account_id"]))
                self.rows.append(row)
                self.by_pid[row["pid"]] = len(self.rows) - 1
                n["added"] += 1
        for t in removed:
            i = self.by_pid.get(t["transaction_id"])
            if i is not None:
                self.rows[i] = None
                n["removed"] += 1
        if n["removed"]:
            self.reindex()
        return n

    # ---- CSV / bundle rows ----
    def ingest(self, incoming, source="csv"):
        """Add rows from a CSV or another bundle. Never removes anything. Call reconcile() afterwards."""
        n = {"added": 0, "duplicates": 0}
        for t in incoming:
            row = {"date": t["date"], "account": t["account"], "merchant": t.get("merchant", ""),
                   "amount": round(float(t["amount"]), 2), "category": t.get("category") or "Other", "source": source}
            if t.get("tag"):
                row["tag"] = t["tag"]
            if key(row) in self.keys:
                n["duplicates"] += 1
                continue
            self.rows.append(row)
            self.keys.add(key(row))
            n["added"] += 1
        return n

    def reconcile(self):
        """Drop CSV/bundle rows that are the same real-world transaction as a Plaid row; keep the Plaid row.

        Bank CSVs and Plaid describe one charge with different merchant text and sometimes a different posting date, so
        match on account + amount + date within OVERLAP_DAYS, one CSV row to one Plaid row (two $3 swipes need two Plaid
        rows). Only CSV rows dated on or after that account's first Plaid row are considered, so older history is never
        touched. A dropped row's tag moves to its Plaid row. Idempotent: the Plaid row is marked `absorbed`. Returns the dropped rows."""
        first = {}
        plaid = {}
        for r in self.rows:
            if r.get("source") == "plaid":
                first[r["account"]] = min(first.get(r["account"], r["date"]), r["date"])
                if not r.get("absorbed"):  # a Plaid row that already replaced one CSV row stays spoken for
                    plaid.setdefault((r["account"], round(r["amount"], 2)), []).append(r)
        taken, dropped = set(), []
        self.pairs = []  # (dropped CSV row, the Plaid row that replaced it), for callers that carry annotations over
        for r in sorted((r for r in self.rows if r.get("source") != "plaid"), key=lambda r: r["date"]):
            if r["account"] not in first or r["date"] < first[r["account"]]:
                continue
            d = _d(r["date"])
            best, gap = None, OVERLAP_DAYS + 1
            for p in plaid.get((r["account"], round(r["amount"], 2)), []):
                g = abs((_d(p["date"]) - d).days)
                if id(p) not in taken and g < gap:
                    best, gap = p, g
            if best is not None:
                taken.add(id(best))
                best["absorbed"] = True  # persisted, so a later run cannot match a second CSV row to the same Plaid row
                if r.get("tag") and not best.get("tag"):
                    best["tag"] = r["tag"]
                dropped.append(r)
                self.pairs.append((r, best))
        if dropped:
            gone = {id(r) for r in dropped}
            self.rows = [r for r in self.rows if id(r) not in gone]
            self.reindex()
        return dropped

    def duplicate_groups(self):
        seen = {}
        for r in self.rows:
            seen.setdefault(key(r), []).append(r)
        return {k: v for k, v in seen.items() if len(v) > 1}
