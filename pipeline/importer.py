"""Bring manually captured transactions (a bank CSV imported in the app, or another finance bundle) into the ledger."""
import os

from . import accounts as acc, categorize, dedup, export, ledger, store


def mid(m):
    return m.get("id") or acc.slug(m["name"] + "-" + m["institution"])


def account_index():
    """{bundle account id: ledger src} for every account the household has: Plaid-backed and typed-in."""
    idx = {}
    hist = store.read_json(store.path("balances", "history.json"), []) or []
    manual = store.read_json(store.path("manual.json"), []) or []
    pairs = dedup.find(*dedup.current(hist, manual))
    merged = {p["keep"] for p in pairs if p["same"] and p["type"] == "typed"}
    for r in dedup.reporting(dedup.fold(hist, pairs), merged):
        idx[acc.slug(r["src"].split(":", 1)[1] + "-" + r["institution"])] = r["src"]
    for m in store.read_json(store.path("manual.json"), []) or []:
        idx[mid(m)] = m.get("src") or "manual:" + mid(m)
    idx.update(store.config().get("account_aliases", {}))  # bundle id -> src, for CSV accounts later linked to Plaid
    return idx


def edit_account(account_id, name=None, remove=False):
    """Rename or remove a typed-in account. Its imported transactions stay in the ledger; a removed account's are just
    not shown. Returns False if there is no such typed-in account."""
    manual = store.read_json(store.path("manual.json"), []) or []
    found = next((m for m in manual if mid(m) == account_id), None)
    name = str(name or "").strip()[:80]
    if not found:
        src = account_index().get(account_id)
        if remove or not src:
            raise ValueError("only a typed-in account can be removed")
        cfg = store.config()
        names = dict(cfg.get("account_names") or {})
        if name:
            names[src] = name
        else:
            names.pop(src, None)  # an emptied box goes back to the bank's own name
        store.write_json(store.path("config.json"), dict(cfg, account_names=names), indent=1)
        export.write()
        return True
    if not remove:
        if not name:
            raise ValueError("an account needs a name")
        taken = {(m["name"].lower(), m["institution"].lower()) for m in manual if m is not found}
        if (name.lower(), found["institution"].lower()) in taken:
            raise ValueError("you already have an account with that name")
    found["id"] = account_id  # the id stays put, so history and transactions follow a new name
    if remove:
        manual.remove(found)
        p = store.path("balances", "manual_history.json")
        store.write_json(p, [h for h in (store.read_json(p, []) or []) if h["key"] != account_id])
    else:
        found["was"] = [w for w in found.get("was", []) if w != found["name"]] + [found["name"]]
        found["name"] = name
    store.write_json(store.path("manual.json"), manual, indent=1)
    try:
        export.write()
    except RuntimeError:  # nothing left to show
        out = store.path("exports", "finance-bundle.json")
        if os.path.exists(out):
            os.remove(out)
    return True


def _save_raw(raw):
    """Keep the uploaded file as received (imports/uploads/), so the granular history is never only in the browser."""
    import re
    from datetime import datetime
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw.get("name") or "upload.csv"))[:80]
    d = store.path("imports", "uploads")
    os.makedirs(d, mode=0o700, exist_ok=True)
    fp = os.path.join(d, "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), name))
    with open(fp, "w", encoding="utf-8") as f:
        f.write(str(raw.get("text") or ""))
    os.chmod(fp, 0o600)
    return fp


def import_transactions(accounts, txns, source="csv", log=print, only_older=False, raw=None):
    """accounts: the sender's account objects (id, name, institution, kind, balance). txns: bundle-shaped transactions.
    Accounts with no Plaid backing become typed-in accounts; typed-in balances are updated from the sender.
    Never deletes. Returns counts."""
    with store.lock():
        idx = account_index()
        manual = store.read_json(store.path("manual.json"), []) or []
        by_id = {mid(m): m for m in manual}
        for a in accounts or []:
            i = a["id"]
            if i in by_id:                      # typed-in account: take the sender's edits
                m = by_id[i]
                m.update(name=a.get("name", m["name"]), institution=a.get("institution", m["institution"]),
                         kind=a.get("kind", m.get("kind", "cash")), balance=float(a.get("balance", m["balance"])))
            elif i not in idx:                  # no Plaid account behind it: keep it as a typed-in account
                m = {"id": i, "src": "manual:" + i, "name": a.get("name", i), "institution": a.get("institution", ""),
                     "kind": a.get("kind", "cash"), "balance": float(a.get("balance", 0))}
                manual.append(m)
                by_id[i] = m
                idx[i] = m["src"]
        led = ledger.Ledger.load()
        earliest = {}
        if only_older:  # an export that overlaps history already held: take only what is older than it
            for r in led.rows:
                earliest[r["account"]] = min(earliest.get(r["account"], r["date"]), r["date"])
        keep_deposits = bool(store.config().get("include_deposits", False))
        rows, unknown, deposits, not_older = [], 0, 0, 0
        for t in txns or []:
            src = idx.get(t.get("account"))
            if not src:
                unknown += 1
                continue
            if not keep_deposits and float(t.get("amount", 0)) <= 0:   # spend-only ledger by default (see config include_deposits)
                deposits += 1
                continue
            if only_older and t["date"] >= earliest.get(src, "9999-99-99"):
                not_older += 1
                continue
            rows.append(dict(t, account=src))
        n = led.ingest(rows, source)
        active_items = {i["item_id"] for _, i in store.institutions() if i.get("item_id")}
        before = sum(1 for r in led.rows if r.get("superseded_by"))
        n["covered_by_plaid"] = max(0, len(led.reconcile(active_items)) - before)   # newly covered by this import
        categorize.apply(led.rows)
        led.save()                              # refuses to write if any archived manual row would be missing
        store.write_json(store.path("manual.json"), manual, indent=1)
        n["unknown_account"] = unknown
        n["deposits_skipped"] = deposits
        n["not_older_skipped"] = not_older
        if raw:
            n["saved_to"] = os.path.basename(_save_raw(raw))
        try:
            export.write(log)
        except RuntimeError:                    # no balances yet (nothing linked): the ledger is saved, no bundle to build
            pass
        return n
