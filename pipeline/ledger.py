"""The per-household transaction ledger.

Row: {date, account (src), merchant, amount, category, source ("plaid"|"csv"|"bundle"), pid?, item?, bank_category?, tag?, pin?,
      annotation?, superseded_by?}
amount: positive = money out (spending), negative = money in. Plaid and the bundle schema agree on this.

INVARIANTS (enforced in code, covered by tests/test_invariants.py):
 1. A manually captured row (source csv/bundle) is NEVER deleted. The only way it leaves the totals is `superseded_by`:
    a marker meaning "a Plaid row covers this same transaction". Totals, exports and the app use active() and skip marked
    rows. The marked row stays in the file, so a wrong match is recoverable and nothing is lost.
 2. Every manual row ever ingested is also in an append-only archive (ledger/manual_archive.json). save() refuses to write
    a ledger that is missing any archived row.
 3. Plaid rows persist after Plaid stops returning them (rolling windows). They go away only when Plaid says "removed".
 4. reconcile() recomputes every marker from scratch, so it is idempotent and self-healing: if Plaid later removes the
    row that covered a CSV row, the CSV row is active again.
 5. No double counting between sources: after reconcile, no active manual row has an unclaimed Plaid twin (same account,
    same amount, date within 3 days, one to one). The same rule retires Plaid rows from a replaced (re-linked) Item.
"""
import os
import shutil
from datetime import date as _date, datetime

from . import store

LEDGER = "ledger/transactions.json"
ARCHIVE = "ledger/manual_archive.json"
BACKUPS = "ledger/backups"
OVERLAP_DAYS = 3
KEEP_BACKUP_DAYS = 60
MANUAL = ("csv", "bundle")


class LedgerIntegrityError(Exception):
    pass


def _d(s):
    return _date(int(s[:4]), int(s[5:7]), int(s[8:10]))


def key(r):
    return (r["date"], r["account"], round(r["amount"], 2), r["merchant"])


def _count(rows):
    c = {}
    for r in rows:
        c[key(r)] = c.get(key(r), 0) + 1
    return c


class Ledger:
    def __init__(self, rows=None, archive=None):
        self.rows = list(rows or [])
        self.archive = list(archive or [])
        self._pending_archive = []
        self.reindex()

    @classmethod
    def load(cls):
        return cls(store.read_json(store.path(LEDGER), []), store.read_json(store.path(ARCHIVE), []))

    def active(self):
        """What totals, exports and the app use: every row not covered by another source."""
        return [r for r in self.rows if not r.get("superseded_by")]

    def reindex(self):
        self.rows = [r for r in self.rows if r is not None]
        self.by_pid = {r["pid"]: i for i, r in enumerate(self.rows) if r.get("pid")}
        self.plaid_keys = {key(r) for r in self.rows if r.get("source") == "plaid"}

    # ---- persistence with guards ----
    def verify(self):
        """Problems found, as strings; empty means healthy."""
        problems = []
        have, need = _count([r for r in self.rows if r.get("source") in MANUAL]), _count(self.archive + self._pending_archive)
        lost = {k: n - have.get(k, 0) for k, n in need.items() if have.get(k, 0) < n}
        if lost:
            problems.append("%d archived manual rows are missing from the ledger, e.g. %s" % (sum(lost.values()), next(iter(lost))))
        pids = {r.get("pid") for r in self.rows if r.get("source") == "plaid"}
        dangling = [r for r in self.rows if r.get("superseded_by") and r["superseded_by"] not in pids]
        if dangling:
            problems.append("%d rows are marked covered by a Plaid row that no longer exists" % len(dangling))
        return problems

    def save(self):
        lost = [p for p in self.verify() if "missing from the ledger" in p]
        if lost:  # invariant 2: refuse to write a ledger that lost manual history
            raise LedgerIntegrityError(lost[0])
        lp = store.path(LEDGER)
        if os.path.exists(lp):  # one dated copy per day, before the first overwrite of that day
            bdir = store.path(BACKUPS)
            os.makedirs(bdir, exist_ok=True)
            dst = os.path.join(bdir, "transactions-%s.json" % _date.today().isoformat())
            if not os.path.exists(dst):
                shutil.copyfile(lp, dst)
            cutoff = datetime.now().timestamp() - KEEP_BACKUP_DAYS * 86400
            for name in os.listdir(bdir):
                p = os.path.join(bdir, name)
                if name.startswith("transactions-") and os.path.getmtime(p) < cutoff:
                    os.unlink(p)
        if self._pending_archive:  # append-only: existing archive entries are never rewritten or removed
            self.archive += self._pending_archive
            store.write_json(store.path(ARCHIVE), self.archive)
            self._pending_archive = []
        store.write_json(lp, self.rows)

    # ---- Plaid ----
    @staticmethod
    def plaid_row(t, src, item=None):
        row = {"date": t["date"], "account": src, "merchant": t.get("merchant_name") or t.get("name") or "",
               "amount": t["amount"], "category": "Other", "source": "plaid", "pid": t["transaction_id"],
               "bank_category": t.get("personal_finance_category")}
        if item:
            row["item"] = item
        return row

    def apply_plaid(self, added, modified, removed, accounts, include_deposits=False, item=None):
        """Apply one Item's sync result. A Plaid row is identified by its transaction id alone, so genuine repeats
        (two $3 swipes, same merchant, same day) are all kept. Duplicates against CSV history are reconcile()'s job."""
        from .accounts import account_src
        n = {"added": 0, "modified": 0, "removed": 0, "skipped": 0}
        for t in added:
            if not include_deposits and t["amount"] <= 0:
                continue
            row = self.plaid_row(t, account_src(accounts, t["account_id"]), item)
            if row["pid"] in self.by_pid:
                n["skipped"] += 1
                continue
            self.rows.append(row)
            self.by_pid[row["pid"]] = len(self.rows) - 1
            n["added"] += 1
        for t in modified:
            i = self.by_pid.get(t["transaction_id"])
            if i is not None:
                old = self.rows[i]
                new = self.plaid_row(t, account_src(accounts, t["account_id"]), item or old.get("item"))
                new["category"] = old.get("category", "Other")
                for keep in ("tag", "annotation", "pin"):  # the user's own marks survive a Plaid update of the row
                    if old.get(keep):
                        new[keep] = old[keep]
                self.rows[i] = new
                n["modified"] += 1
            elif include_deposits or t["amount"] > 0:
                row = self.plaid_row(t, account_src(accounts, t["account_id"]), item)
                self.rows.append(row)
                self.by_pid[row["pid"]] = len(self.rows) - 1
                n["added"] += 1
        for t in removed:
            i = self.by_pid.get(t["transaction_id"])
            if i is not None and self.rows[i].get("source") == "plaid":  # only ever removes Plaid rows
                self.rows[i] = None
                n["removed"] += 1
        if n["removed"]:
            self.reindex()
        return n

    # ---- CSV / bundle rows ----
    def ingest(self, incoming, source="csv"):
        """Add manually captured rows. Multiset-safe: a file with two identical rows (two $3 swipes) adds two, and
        re-importing the same file adds none. Nothing is ever removed. Returns counts."""
        n = {"added": 0, "duplicates": 0}
        have = _count([r for r in self.rows if r.get("source") in MANUAL])
        seen = {}
        for t in incoming:
            row = {"date": t["date"], "account": t["account"], "merchant": t.get("merchant", ""),
                   "amount": round(float(t["amount"]), 2), "category": t.get("category") or "Other", "source": source}
            if t.get("tag"):
                row["tag"] = t["tag"]
            k = key(row)
            seen[k] = seen.get(k, 0) + 1
            if seen[k] <= have.get(k, 0):
                n["duplicates"] += 1
                continue
            self.rows.append(row)
            self._pending_archive.append(dict(row))
            n["added"] += 1
        return n

    def adopt_archive(self):
        """Seed the archive from the manual rows already present (used once when importing existing data)."""
        self._pending_archive = [dict(r) for r in self.rows if r.get("source") in MANUAL]

    # ---- reconcile ----
    def reconcile(self, active_items=None):
        """Mark rows that duplicate a higher-authority row. NEVER deletes. Recomputed from scratch each call.

        Authority: a Plaid row from a current Item outranks a manual row and a Plaid row from a replaced Item (one whose
        item id is not in `active_items`). Matching is one to one on account + amount + date within OVERLAP_DAYS, nearest
        date first, and only for rows dated on or after that account's first current-Plaid row, so older history is never
        touched. A marked row's tag moves to the row that covers it. Returns the rows now marked."""
        for r in self.rows:
            r.pop("superseded_by", None)

        def current(r):
            return r.get("source") == "plaid" and (not r.get("item") or active_items is None or r["item"] in active_items)

        first, pool = {}, {}
        for r in self.rows:
            if current(r):
                first[r["account"]] = min(first.get(r["account"], r["date"]), r["date"])
                pool.setdefault((r["account"], round(r["amount"], 2)), []).append(r)
        lower = sorted(((i, r) for i, r in enumerate(self.rows) if not current(r)), key=lambda x: (x[1]["date"], x[0]))
        taken, marked = set(), []
        for _, r in lower:
            if r["account"] not in first or r["date"] < first[r["account"]]:
                continue
            d = _d(r["date"])
            best, gap = None, OVERLAP_DAYS + 1
            for p in pool.get((r["account"], round(r["amount"], 2)), []):
                g = abs((_d(p["date"]) - d).days)
                if id(p) not in taken and g < gap:
                    best, gap = p, g
            if best is not None:
                taken.add(id(best))
                r["superseded_by"] = best["pid"]
                if r.get("tag") and not best.get("tag"):
                    best["tag"] = r["tag"]
                marked.append(r)
        self.pairs = [(r, self.rows[self.by_pid[r["superseded_by"]]]) for r in marked]
        return marked

    def duplicate_groups(self):
        """Active rows that share (date, account, amount, merchant): genuine same-day repeats, shown for awareness."""
        seen = {}
        for r in self.active():
            seen.setdefault(key(r), []).append(r)
        return {k: v for k, v in seen.items() if len(v) > 1}
