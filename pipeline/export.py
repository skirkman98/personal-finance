"""Build the finance bundle (schema: docs/bundle-schema.md) from the household data folder."""
import json
import os
from datetime import date, datetime

from . import accounts as acc, dedup, history as hist_mod, store

KINDS = ("cash", "investment", "retirement", "illiquid", "credit", "loan")


def snapshot_manual(today=None):
    """Record today's typed-in balances so the net worth line can include them. One entry per account per day; between
    edits the last typed balance carries forward."""
    today = today or date.today().isoformat()
    p = store.path("balances", "manual_history.json")
    hist = [h for h in (store.read_json(p, []) or []) if h["date"] != today]
    for m in store.read_json(store.path("manual.json"), []) or []:
        hist.append({"date": today, "key": m.get("id") or acc.slug(m["name"] + "-" + m["institution"]),
                     "kind": m.get("kind", "investment"), "balance": round(float(m["balance"]), 2)})
    store.write_json(p, hist)
    return hist


def build():
    cfg = store.config()
    names, inst_names = cfg.get("account_names", {}), cfg.get("institution_names", {})
    history = store.read_json(store.path("balances", "history.json"), []) or []
    manual_rows = store.read_json(store.path("manual.json"), []) or []
    if not history and not manual_rows:
        raise RuntimeError("No accounts yet. Import a bank file or connect a bank first.")
    latest = max((r["date"] for r in history), default=date.today().isoformat())

    plaid_now, typed_now, choices = dedup.current(history, manual_rows)
    pairs = dedup.find(plaid_now, typed_now, choices)
    twins = {p["drop"]: p["keep"] for p in pairs if p["same"] and p["type"] == "login"}    # second logins
    merged = {p["drop"]: p["keep"] for p in pairs if p["same"] and p["type"] == "typed"}   # typed-in id -> its Plaid src
    history = dedup.fold(history, pairs)

    terms = cfg.get("card_terms") or {}  # typed-in APR and limit for cards Plaid does not report them for; Plaid wins when it has one
    accounts, id_by_src = [], {}
    masks = {m["src"]: m.get("mask") for _, item in store.institutions() for m in item["accounts"].values()}
    current = dedup.reporting(history, set(merged.values()))
    shown = acc.display_names([(r["src"], inst_names.get(r["institution"], r["institution"]), masks.get(r["src"])) for r in current], names)
    for r in current:
        aid = acc.slug(r["src"].split(":", 1)[1] + "-" + r["institution"])
        kind = acc.kind_for(r["type"], r["subtype"])
        a = {"id": aid, "name": shown[r["src"]],
             "institution": inst_names.get(r["institution"], r["institution"]), "kind": kind,
             "balance": round(abs(r["current"] or 0.0), 2), "as_of": latest}
        limit = r.get("limit") or (terms.get(r["src"]) or {}).get("limit")
        if kind == "credit" and limit:
            a["limit"] = round(limit, 2)
        if r["src"] in names:  # a bank file still finds it by the name the bank uses
            a["was"] = [acc.pretty(r["src"])]
        accounts.append(a)
        id_by_src[r["src"]] = aid

    for m in store.read_json(store.path("manual.json"), []) or []:
        aid = m.get("id") or acc.slug(m["name"] + "-" + m["institution"])
        if aid in merged:
            continue
        accounts.append({"id": aid, "name": m["name"], "institution": m["institution"],
                         "kind": m.get("kind", "investment"), "balance": round(float(m["balance"]), 2), "manual": True})
        if m.get("was"):
            accounts[-1]["was"] = m["was"]
        lim = m.get("limit") or (terms.get(m.get("src")) or {}).get("limit")
        if m.get("kind") == "credit" and lim:
            accounts[-1]["limit"] = round(float(lim), 2)
        if m.get("src"):
            id_by_src[m["src"]] = aid

    txns, unmapped = [], set()
    from .ledger import Ledger
    ledger_rows = Ledger.load().active()
    if twins:  # a second login's transactions only fill in where the first login has none yet, or any longer
        span = {}
        for t in ledger_rows:
            if t.get("source") == "plaid":
                lo, hi = span.get(t["account"], (t["date"], t["date"]))
                span[t["account"]] = (min(lo, t["date"]), max(hi, t["date"]))
        folded = []
        for t in ledger_rows:
            keep = twins.get(t["account"])
            if keep is None:
                folded.append(t)
            elif keep not in span or not span[keep][0] <= t["date"] <= span[keep][1]:
                folded.append(dict(t, account=keep))
        ledger_rows = folded
    typed_srcs = {m["src"]: merged[m.get("id") or acc.slug(m["name"] + "-" + m["institution"])] for m in manual_rows
                  if m.get("src") and (m.get("id") or acc.slug(m["name"] + "-" + m["institution"])) in merged}
    if typed_srcs:  # their older transactions move to the Plaid account; from Plaid's first day on, Plaid's rows stand
        first = {}
        for r in history:
            first[r["src"]] = min(first.get(r["src"], r["date"]), r["date"])
        for t in ledger_rows:
            if t.get("source") == "plaid":
                first[t["account"]] = min(first.get(t["account"], t["date"]), t["date"])
        ledger_rows = [dict(t, account=typed_srcs[t["account"]]) if t["account"] in typed_srcs else t for t in ledger_rows
                       if t["account"] not in typed_srcs or t["date"] < first[typed_srcs[t["account"]]]]
    for t in ledger_rows:  # rows covered by another source are excluded, never deleted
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

    have = {l["account"]: l for l in liabilities}
    for src, t in terms.items():
        aid = id_by_src.get(src)
        if aid and t.get("apr") is not None:
            l = have.get(aid)
            if l is None:
                l = have[aid] = {"account": aid}
                liabilities.append(l)
            l.setdefault("apr", t["apr"])

    imported = (store.read_json(store.path("balances", "imported_balances.json"), {}) or {}).get("series", [])
    typed_hist = store.read_json(store.path("balances", "manual_history.json"), []) or []
    first_day = min((r["date"] for r in history), default=None)
    for key, src in merged.items():  # what was typed in stands for the days before Plaid reported the account
        points = sorted((h for h in typed_hist if h["key"] == key), key=lambda h: h["date"])
        start = min((r["date"] for r in history if r["src"] == src), default=None)
        until = None  # a bank or card account: from its first Plaid transaction on, the ledger carries the balance
        if src.startswith(("bank:", "card:")):
            until = min((t["date"] for t in ledger_rows if t["account"] == src and t.get("source") == "plaid"), default=None)
        if start and until:
            start = min(start, until)
        points = [{"date": h["date"], "balance": h["balance"]} for h in points if start and h["date"] < start]
        if points and not any(src in g.get("srcs", []) for g in imported):
            if first_day < points[0]["date"]:  # the first typed balance is held backward, as it was before the match
                points.insert(0, {"date": first_day, "balance": points[0]["balance"]})
            group = {"srcs": [src], "points": points + [{"date": start, "balance": points[-1]["balance"]}]}
            if until:
                group["until"] = start
            imported = imported + [group]
    typed_hist = [h for h in typed_hist if h["key"] not in merged]
    typed_series = [t for t in (store.read_json(store.path("balances", "typed_series.json"), []) or []) if t.get("key") not in merged]
    full_hist, partial_hist = hist_mod.build_all(history, ledger_rows, typed_hist, imported, typed_series)

    bundle = {"format": "finance-bundle", "version": 1, "generated_at": date.today().isoformat(),
              "generated_at_ts": datetime.now().isoformat(timespec="seconds"),
              "accounts": accounts, "transactions": txns, "liabilities": liabilities, "history": full_hist}
    if partial_hist:
        bundle["history_partial"] = partial_hist
    gap_rows = [r for r in full_hist if r.get("debts_partial")]
    if gap_rows:   # the first day card and loan balances are counted in the net worth history
        bundle["debts_from"] = next((r["date"] for r in full_hist if r["date"] > gap_rows[-1]["date"]), None) or gap_rows[-1]["date"]
        for r in gap_rows:
            r.pop("debts_partial", None)
    inc = _income_block(cfg.get("income"))
    if inc:
        bundle["income"] = inc
    return bundle, sorted(unmapped)


def _income_block(raw):
    """Typed-in income labels and paycheck splits from config.json. Kept to plain text and numbers so the bundle stays safe to load."""
    if not isinstance(raw, dict):
        return None
    num = lambda v: round(float(v), 2)
    out = {}
    srcs = []
    for r in raw.get("sources") or []:
        if isinstance(r, dict) and r.get("match") and r.get("label"):
            o = {"match": str(r["match"]), "label": str(r["label"])}
            for k in ("gross", "min_amount", "max_amount"):
                if r.get(k) is not None:
                    o[k] = num(r[k])
            ov = {str(d): num(v) for d, v in (r.get("gross_overrides") or {}).items()} if isinstance(r.get("gross_overrides"), dict) else {}
            if ov:
                o["gross_overrides"] = ov
            adds = []
            for a in r.get("adds") or []:
                if isinstance(a, dict) and a.get("label") and a.get("amount") is not None:
                    q = {"label": str(a["label"]), "amount": num(a["amount"])}
                    for k in ("from", "to"):
                        if a.get(k):
                            q[k] = str(a[k])[:10]
                    adds.append(q)
            if adds:
                o["adds"] = adds
            srcs.append(o)
    if srcs:
        out["sources"] = srcs
    pays = []
    for p in raw.get("paychecks") or []:
        if isinstance(p, dict) and p.get("label") and p.get("gross") is not None and p.get("net") is not None:
            o = {"label": str(p["label"]), "gross": num(p["gross"]), "net": num(p["net"]),
                 "items": [{"label": str(i["label"]), "amount": num(i["amount"]), "kind": i.get("kind") if i.get("kind") in ("tax", "save", "other") else "other"}
                           for i in p.get("items") or [] if isinstance(i, dict) and i.get("label") and i.get("amount") is not None]}
            if p.get("estimated"):
                o["estimated"] = True
            pays.append(o)
    if pays:
        out["paychecks"] = pays
    return out or None


def write(log=print):
    snapshot_manual()
    history = store.read_json(store.path("balances", "history.json"), []) or []
    dedup.remember(dedup.find(*dedup.current(history, store.read_json(store.path("manual.json"), []) or [])))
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
