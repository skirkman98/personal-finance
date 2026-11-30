"""Build the finance bundle (schema: docs/bundle-schema.md) from the household data folder."""
import json
import os
from datetime import date, datetime
from statistics import median

from . import accounts as acc, store

KINDS = ("cash", "investment", "retirement", "illiquid", "credit", "loan")


def build_history(history):
    """Daily totals by kind from balance snapshots. Early days with fewer linked accounts than usual are dropped so the
    chart does not open on a fake step. Typed-in accounts are not tracked over time."""
    by_date = {}
    for r in history:
        kind = acc.KIND.get(acc.bucket_for(r["type"], r["subtype"]), "investment")
        day = by_date.setdefault(r["date"], dict({"n": 0}, **{k: 0.0 for k in KINDS}))
        day["n"] += 1
        day[kind] += abs(r["current"] or 0.0)
    if not by_date:
        return []
    usual = median(d["n"] for d in by_date.values())
    return [dict({"date": d}, **{k: round(v, 2) for k, v in row.items() if k != "n"})
            for d, row in sorted(by_date.items()) if row["n"] >= 0.9 * usual]


def build():
    cfg = store.config()
    names, inst_names = cfg.get("account_names", {}), cfg.get("institution_names", {})
    history = store.read_json(store.path("balances", "history.json"), []) or []
    manual_rows = store.read_json(store.path("manual.json"), []) or []
    if not history and not manual_rows:
        raise RuntimeError("No accounts yet. Import a bank file or connect a bank first.")
    latest = max((r["date"] for r in history), default=date.today().isoformat())

    accounts, id_by_src = [], {}
    for r in (r for r in history if r["date"] == latest):
        aid = acc.slug(r["src"].split(":", 1)[1] + "-" + r["institution"])
        kind = acc.KIND.get(acc.bucket_for(r["type"], r["subtype"]), "investment")
        a = {"id": aid, "name": names.get(r["src"], r["src"].split(":", 1)[1]),
             "institution": inst_names.get(r["institution"], r["institution"]), "kind": kind,
             "balance": round(abs(r["current"] or 0.0), 2), "as_of": latest}
        if kind == "credit" and r.get("limit"):
            a["limit"] = round(r["limit"], 2)
        accounts.append(a)
        id_by_src[r["src"]] = aid

    for m in store.read_json(store.path("manual.json"), []) or []:
        aid = m.get("id") or acc.slug(m["name"] + "-" + m["institution"])
        accounts.append({"id": aid, "name": m["name"], "institution": m["institution"],
                         "kind": m.get("kind", "investment"), "balance": round(float(m["balance"]), 2), "manual": True})
        if m.get("src"):
            id_by_src[m["src"]] = aid

    txns, unmapped = [], set()
    from .ledger import Ledger
    for t in Ledger.load().active():  # rows covered by another source are excluded, never deleted
        aid = id_by_src.get(t["account"])
        if not aid:
            unmapped.add(t["account"])
            continue
        txns.append({"date": t["date"], "account": aid, "merchant": t["merchant"],
                     "amount": round(t["amount"], 2), "category": t["category"]})
    txns.sort(key=lambda t: (t["date"], t["account"]))

    liabilities = []
    snap = store.read_json(store.path("balances", "liabilities.json"))
    for l in (snap or {}).get("liabilities", []):
        aid = id_by_src.get(l["src"])
        if not aid:
            continue
        purchase = [a["pct"] for a in l.get("aprs", []) if a.get("type") == "purchase_apr" and a.get("pct") is not None]
        apr = max(purchase) if purchase else next((a["pct"] for a in l.get("aprs", []) if a.get("pct") is not None), None)
        liabilities.append({k: v for k, v in {
            "account": aid, "apr": apr, "min_payment": l.get("minimum_payment"), "next_due": l.get("next_due_date"),
            "statement_balance": l.get("last_statement_balance"), "is_overdue": l.get("is_overdue")}.items() if v is not None})

    bundle = {"format": "finance-bundle", "version": 1, "generated_at": date.today().isoformat(),
              "generated_at_ts": datetime.now().isoformat(timespec="seconds"),
              "accounts": accounts, "transactions": txns, "liabilities": liabilities, "history": build_history(history)}
    return bundle, sorted(unmapped)


def write(log=print):
    bundle, unmapped = build()
    out = store.path("exports", "finance-bundle.json")
    store.write_json(out, bundle)
    d = store.config().get("autoload_dir")  # e.g. the Mac app's cached-page folder, so the page can load it by <script>
    if d and os.path.isdir(os.path.expanduser(d)):
        with open(os.path.join(os.path.expanduser(d), "finance-bundle.js"), "w") as f:
            f.write("window.__FINANCE_BUNDLE__=" + json.dumps(bundle, separators=(",", ":")) + ";")
    log("Bundle: %d accounts, %d transactions, %d liabilities, %d history days -> %s"
        % (len(bundle["accounts"]), len(bundle["transactions"]), len(bundle["liabilities"]), len(bundle["history"]), out))
    if unmapped:
        log("  skipped transactions for accounts with no balance row: %s" % unmapped)
    return bundle
