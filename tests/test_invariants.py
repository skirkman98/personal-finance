"""The ledger's guarantees, tested as guarantees (see the INVARIANTS list in pipeline/ledger.py)."""
import json
import os
import random
import tempfile
import unittest

os.environ["HOUSEHOLD_DATA"] = tempfile.mkdtemp()  # always a throwaway folder: tests must never touch real data
from pipeline import ledger as lg, store  # noqa: E402
from pipeline.ledger import Ledger, LedgerIntegrityError  # noqa: E402

ACCTS = {"a1": {"src": "card:Savor", "type": "credit", "subtype": "credit card"}}


def ptx(pid, d, amt, name="M"):
    return {"transaction_id": pid, "account_id": "a1", "date": d, "amount": amt, "name": name}


def csv(d, amt, name="X", tag=None):
    r = {"date": d, "account": "card:Savor", "merchant": name, "amount": amt}
    if tag:
        r["tag"] = tag
    return r


def fresh():
    d = tempfile.mkdtemp()
    os.environ["HOUSEHOLD_DATA"] = d
    return Ledger()


class NoLoss(unittest.TestCase):
    def test_reconcile_marks_never_deletes(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0, "AMZN")], [], [], ACCTS)
        L.ingest([csv("2026-11-12", 42.0, "AMAZON.COM", tag="Gifts")])
        marked = L.reconcile()
        self.assertEqual(len(L.rows), 2)                      # both rows still in the file
        self.assertEqual(len(marked), 1)
        self.assertEqual([r["source"] for r in L.active()], ["plaid"])   # but counted once
        self.assertEqual(L.active()[0].get("tag"), "Gifts")   # annotation carried to the covering row

    def test_rerun_is_stable(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 3.0)], [], [], ACCTS)
        L.ingest([csv("2026-11-10", 3.0, "A"), csv("2026-11-10", 3.0, "B")])
        states = []
        for _ in range(4):
            L.reconcile()
            states.append(sorted((r["merchant"], bool(r.get("superseded_by"))) for r in L.rows if r["source"] == "csv"))
        self.assertTrue(all(s == states[0] for s in states))
        self.assertEqual(sum(1 for _, covered in states[0] if not covered), 1)   # one swipe in Plaid covers only one row

    def test_csv_row_returns_if_plaid_row_is_removed(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([csv("2026-11-11", 42.0)])
        L.reconcile()
        self.assertEqual(len(L.active()), 1)
        L.apply_plaid([], [], [{"transaction_id": "p1"}], ACCTS)    # e.g. pending replaced under a new id
        L.reconcile()
        self.assertEqual([r["source"] for r in L.active()], ["csv"])   # the manual row is active again, not lost

    def test_history_before_first_plaid_row_untouched(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([csv("2026-08-01", 42.0)])
        self.assertEqual(len(L.reconcile()), 0)

    def test_outside_date_window_not_matched(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([csv("2026-11-20", 42.0)])
        self.assertEqual(len(L.reconcile()), 0)

    def test_plaid_removal_never_touches_manual_rows(self):
        L = fresh()
        L.ingest([csv("2025-03-01", 5.0)])
        L.apply_plaid([ptx("p1", "2026-11-10", 1.0)], [], [{"transaction_id": "p1"}, {"transaction_id": "nope"}], ACCTS)
        self.assertEqual([r["source"] for r in L.rows], ["csv"])

    def test_plaid_rows_persist_when_plaid_stops_returning_them(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-06-01", 9.0)], [], [], ACCTS)
        L.apply_plaid([ptx("p2", "2026-11-01", 4.0)], [], [], ACCTS)   # a later sync that no longer includes p1
        self.assertEqual(len(L.rows), 2)

    def test_genuine_repeats_all_kept(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 3.0, "MTA"), ptx("p2", "2026-11-10", 3.0, "MTA"),
                       ptx("p3", "2026-11-10", 3.0, "MTA")], [], [], ACCTS)
        self.assertEqual(len(L.rows), 3)
        L.ingest([csv("2026-11-10", 3.0, "MTA"), csv("2026-11-10", 3.0, "MTA")])
        self.assertEqual(len(L.rows), 5)                       # a CSV with two identical rows adds two
        L.reconcile()
        self.assertEqual(len(L.active()), 3)                   # Plaid's three swipes cover the CSV's two, no extra count
        self.assertEqual(L.ingest([csv("2026-11-10", 3.0, "MTA"), csv("2026-11-10", 3.0, "MTA")])["added"], 0)

    def test_relinked_item_rows_do_not_double_count(self):
        L = fresh()
        old = [dict(ptx("old1", "2026-11-10", 20.0, "Shop"))]
        L.apply_plaid(old, [], [], ACCTS, item="item-old")
        L.apply_plaid([ptx("new1", "2026-11-10", 20.0, "Shop")], [], [], ACCTS, item="item-new")   # same charge, new Item
        L.reconcile({"item-new"})
        self.assertEqual([r["pid"] for r in L.active()], ["new1"])
        self.assertEqual(len(L.rows), 2)                       # the retired row is kept, marked

    def test_cross_source_duplicate_is_impossible_after_reconcile(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0), ptx("p2", "2026-11-14", 42.0)], [], [], ACCTS)
        L.ingest([csv("2026-11-09", 42.0), csv("2026-11-15", 42.0), csv("2026-11-12", 42.0)])
        L.reconcile()
        act = L.active()
        plaid = [r for r in act if r["source"] == "plaid"]
        manual = [r for r in act if r["source"] == "csv"]
        self.assertEqual((len(plaid), len(manual)), (2, 1))    # 3 CSV rows, only 2 Plaid twins exist: one stays, counted once


class Archive(unittest.TestCase):
    def test_archive_is_append_only_and_complete(self):
        L = fresh()
        L.ingest([csv("2025-01-01", 1.0), csv("2025-01-02", 2.0)])
        L.save()
        arch = store.read_json(store.path(lg.ARCHIVE))
        self.assertEqual(len(arch), 2)
        L.ingest([csv("2025-01-03", 3.0)])
        L.save()
        self.assertEqual(len(store.read_json(store.path(lg.ARCHIVE))), 3)
        L.ingest([csv("2025-01-03", 3.0)])                     # re-import adds nothing, archive unchanged
        L.save()
        self.assertEqual(len(store.read_json(store.path(lg.ARCHIVE))), 3)

    def test_save_refuses_a_ledger_missing_manual_rows(self):
        L = fresh()
        L.ingest([csv("2025-01-01", 1.0), csv("2025-01-02", 2.0)])
        L.save()
        L2 = Ledger.load()
        L2.rows = [r for r in L2.rows if r["amount"] != 2.0]    # simulate a bug or hand edit that drops a row
        with self.assertRaises(LedgerIntegrityError):
            L2.save()
        self.assertEqual(len(Ledger.load().rows), 2)           # the file on disk is untouched

    def test_marked_rows_still_satisfy_the_archive(self):
        L = fresh()
        L.apply_plaid([ptx("p1", "2026-11-10", 42.0)], [], [], ACCTS)
        L.ingest([csv("2026-11-10", 42.0)])
        L.reconcile()
        L.save()                                                # marked rows count as present
        self.assertEqual(Ledger.load().verify(), [])

    def test_daily_backup_written(self):
        L = fresh()
        L.ingest([csv("2025-01-01", 1.0)])
        L.save()
        L.ingest([csv("2025-01-02", 2.0)])
        L.save()
        self.assertTrue(os.listdir(store.path(lg.BACKUPS)))

    def test_verify_flags_dangling_marker(self):
        L = fresh()
        L.rows.append({"date": "2026-01-01", "account": "x", "merchant": "m", "amount": 1.0, "category": "Other",
                       "source": "csv", "superseded_by": "ghost"})
        self.assertTrue(any("no longer exists" in p for p in L.verify()))


class RandomSequences(unittest.TestCase):
    """Whatever mix of imports, syncs, removals, reconciles and reloads happens, manual history is never lost and
    no transaction is counted twice across sources."""

    def test_invariants_hold_over_random_histories(self):
        for seed in range(40):
            rnd = random.Random(seed)
            L = fresh()
            ever = {}
            pid = 0
            live = []
            for step in range(60):
                op = rnd.choice(["csv", "csv", "plaid", "plaid", "remove", "reconcile", "reload"])
                day = "2026-11-%02d" % rnd.randint(1, 28)
                amt = float(rnd.choice([3, 3, 12, 42]))
                if op == "csv":
                    rows = [csv(day, amt, rnd.choice(["A", "B"])) for _ in range(rnd.randint(1, 2))]
                    n = L.ingest(rows)
                    for r in rows[:0]:
                        pass
                elif op == "plaid":
                    pid += 1
                    L.apply_plaid([ptx("p%d" % pid, day, amt, rnd.choice(["A", "B"]))], [], [], ACCTS)
                    live.append("p%d" % pid)
                elif op == "remove" and live:
                    L.apply_plaid([], [], [{"transaction_id": live.pop(rnd.randrange(len(live)))}], ACCTS)
                elif op == "reconcile":
                    L.reconcile()
                elif op == "reload":
                    L.reconcile()
                    L.save()
                    L = Ledger.load()
                # invariant: every manual row ever added is still in the ledger
                manual = [r for r in L.rows if r["source"] == "csv"]
                self.assertEqual(len(manual), len(L.archive) + len(L._pending_archive), (seed, step))
            L.reconcile()
            first = sorted((r["source"], r["date"], r["merchant"], r.get("superseded_by") or "") for r in L.rows)
            L.reconcile()
            second = sorted((r["source"], r["date"], r["merchant"], r.get("superseded_by") or "") for r in L.rows)
            self.assertEqual(first, second, seed)              # idempotent
            self.assertEqual(L.verify(), [], seed)             # healthy
            # no double counting: every covered row points at a distinct existing Plaid row
            covers = [r["superseded_by"] for r in L.rows if r.get("superseded_by")]
            self.assertEqual(len(covers), len(set(covers)), seed)
            # and no active manual row still has a free same-amount Plaid twin within the window
            plaid_free = [r for r in L.active() if r["source"] == "plaid" and r["pid"] not in set(covers)]
            for m in (r for r in L.active() if r["source"] == "csv"):
                if not any(r["amount"] == m["amount"] and abs((lg._d(r["date"]) - lg._d(m["date"])).days) <= 3 for r in L.rows
                           if r["source"] == "plaid"):
                    continue
                twins = [r for r in plaid_free if r["amount"] == m["amount"] and abs((lg._d(r["date"]) - lg._d(m["date"])).days) <= 3
                         and m["date"] >= min(x["date"] for x in L.rows if x["source"] == "plaid")]
                self.assertEqual(twins, [], (seed, m))


if __name__ == "__main__":
    unittest.main()
