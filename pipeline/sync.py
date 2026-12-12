"""Pull everything from Plaid into the household data folder.

Steps (each isolated per institution, so one expired login does not block the rest):
  transactions  /transactions/sync (cursor) -> ledger          (skipped for brokerage-only Items)
  balances      /accounts/get (cached, free)  -> balances/history.json, one row per account per day
  holdings      /investments/holdings/get     -> investments/holdings_snapshot.json + dated history
  liabilities   /liabilities/get              -> balances/liabilities.json + dated history
Balances, holdings and liabilities have no history at Plaid, so a missed day is lost. Transactions catch up.
"""
from datetime import date

from . import accounts as acc, dedup, plaid_api, store
from .categorize import apply as categorize_rows
from .ledger import Ledger

HISTORY_START = "2015-01-01"  # wide enough to catch an account's full history
SKIP_LIABILITY_ERRORS = {"ADDITIONAL_CONSENT_REQUIRED", "PRODUCTS_NOT_SUPPORTED", "NO_LIABILITY_ACCOUNTS", "PRODUCT_NOT_READY", "PRODUCT_NOT_ENABLED"}
SKIP_HOLDINGS_ERRORS = {"PRODUCTS_NOT_SUPPORTED", "NO_INVESTMENT_ACCOUNTS", "PRODUCT_NOT_READY", "PRODUCT_NOT_ENABLED"}


def _today():
    return date.today().isoformat()


def sync_transactions(creds, ledger, include_deposits, log, errors):
    totals = {"added": 0, "modified": 0, "removed": 0, "skipped": 0}
    for fp, item in store.institutions():
        if item.get("kind") == "brokerage":
            continue
        name = item["institution_name"]
        try:
            added, modified, removed, cursor = [], [], [], item.get("cursor")
            while True:
                payload = {"access_token": item["access_token"], "count": 500}
                if cursor:
                    payload["cursor"] = cursor
                r = plaid_api.call("/transactions/sync", payload, creds)
                added += r["added"]; modified += r["modified"]; removed += r["removed"]
                cursor = r["next_cursor"]
                if not r["has_more"]:
                    break
            n = ledger.apply_plaid(added, modified, removed, item["accounts"], include_deposits, item.get("item_id"))
            ledger.save()  # ledger first, then cursor: a crash between them re-fetches instead of losing rows
            item["cursor"] = cursor
            store.write_json(fp, item, indent=2)
            for k in totals:
                totals[k] += n[k]
            log("%s: +%d ~%d -%d" % (name, len(added), len(modified), len(removed)))
        except plaid_api.PlaidError as e:
            errors.append({"institution": name, "step": "transactions", "code": e.code, "message": e.message})
            log("%s: transactions FAILED (%s)" % (name, e.code))
    return totals


def backfill_bank_categories(log=print):
    """One-time: older Plaid rows were stored without Plaid's own category. Re-read each Item's history from the start and fill
    bank_category on rows that lack it. Adds and removes nothing, and leaves every saved cursor alone."""
    creds = plaid_api.credentials()
    ledger = Ledger.load()
    filled = 0
    for fp, item in store.institutions():
        if item.get("kind") == "brokerage":
            continue
        cursor = None
        while True:
            payload = {"access_token": item["access_token"], "count": 500}
            if cursor:
                payload["cursor"] = cursor
            r = plaid_api.call("/transactions/sync", payload, creds)
            for t in r["added"] + r["modified"]:
                i = ledger.by_pid.get(t["transaction_id"])
                pfc = t.get("personal_finance_category")
                if i is not None and pfc and not ledger.rows[i].get("bank_category"):
                    ledger.rows[i]["bank_category"] = pfc
                    filled += 1
            cursor = r["next_cursor"]
            if not r["has_more"]:
                break
        log("%s: %d rows filled so far" % (item["institution_name"], filled))
    changed = categorize_rows(ledger.rows)
    ledger.save()
    log("bank_category filled on %d rows, %d recategorized" % (filled, changed))
    return {"filled": filled, "recategorized": changed}


def backfill_deposits(log=print):
    """One-time, after turning include_deposits on: money that came in before that is read again from the start of each
    Item's history and added. Existing rows are skipped by transaction id and every saved cursor is left alone."""
    creds = plaid_api.credentials()
    ledger = Ledger.load()
    added_total = 0
    for fp, item in store.institutions():
        if item.get("kind") == "brokerage":
            continue
        added, cursor = [], None
        while True:
            payload = {"access_token": item["access_token"], "count": 500}
            if cursor:
                payload["cursor"] = cursor
            r = plaid_api.call("/transactions/sync", payload, creds)
            added += r["added"] + r["modified"]
            cursor = r["next_cursor"]
            if not r["has_more"]:
                break
        n = ledger.apply_plaid(added, [], [], item["accounts"], True, item.get("item_id"))
        added_total += n["added"]
        log("%s: %d deposits added" % (item["institution_name"], n["added"]))
    categorize_rows(ledger.rows)
    ledger.save()
    return {"added": added_total}


def sync_balances(creds, log, errors):
    p = store.path("balances", "history.json")
    history = store.read_json(p, [])
    by_key = {(r["date"], r["src"]): i for i, r in enumerate(history)}
    today, count = _today(), 0
    for fp, item in store.institutions():
        name = item["institution_name"]
        try:
            r = plaid_api.call("/accounts/get", {"access_token": item["access_token"]}, creds)
        except plaid_api.PlaidError as e:
            errors.append({"institution": name, "step": "balances", "code": e.code, "message": e.message})
            log("%s: balances FAILED (%s)" % (name, e.code))
            continue
        learned = False
        for a in r["accounts"]:
            meta = item["accounts"].get(a["account_id"], {})
            for key, value in (("mask", a.get("mask")), ("persistent_id", a.get("persistent_account_id"))):
                if isinstance(meta, dict) and value and meta.get(key) != value:
                    meta[key], learned = value, True
            b = a.get("balances") or {}
            rec = {"date": today, "institution": name, "src": acc.account_src(item["accounts"], a["account_id"]),
                   "type": meta.get("type"), "subtype": meta.get("subtype"),
                   "current": b.get("current"), "available": b.get("available"), "limit": b.get("limit")}
            k = (today, rec["src"])
            if k in by_key:
                history[by_key[k]] = rec
            else:
                history.append(rec)
                by_key[k] = len(history) - 1
            count += 1
        if learned:
            store.write_json(fp, item, indent=2)
        log("%s: %d accounts" % (name, len(r["accounts"])))
    store.write_json(p, history)
    return count


def sync_holdings(creds, log, errors):
    rows, today = [], _today()
    for fp, item in store.institutions():
        if not acc.of_types(item["accounts"], "investment"):
            continue
        name = item["institution_name"]
        try:
            r = plaid_api.call("/investments/holdings/get", {"access_token": item["access_token"]}, creds)
        except plaid_api.PlaidError as e:
            if e.code in SKIP_HOLDINGS_ERRORS:
                log("%s: holdings skipped (%s)" % (name, e.code))
            else:
                errors.append({"institution": name, "step": "holdings", "code": e.code, "message": e.message})
                log("%s: holdings FAILED (%s)" % (name, e.code))
            continue
        secs = {s["security_id"]: s for s in r.get("securities", [])}
        for h in r["holdings"]:
            s = secs.get(h["security_id"])
            rows.append({"date": today, "src": acc.account_src(item["accounts"], h["account_id"]),
                         "security": (s or {}).get("name") or h["security_id"],
                         "ticker": ((s or {}).get("ticker_symbol") or (s or {}).get("name") or h["security_id"]) if s else None,
                         "quantity": h.get("quantity"), "price": h.get("institution_price"),
                         "value": h.get("institution_value"), "cost_basis": h.get("cost_basis")})
        log("%s: %d holdings" % (name, len(r["holdings"])))
    if rows:
        store.write_json(store.path("investments", "holdings_snapshot.json"), rows)
        hp = store.path("investments", "holdings_history.json")
        hist = [x for x in store.read_json(hp, []) if x["date"] != today] + rows
        store.write_json(hp, hist)
    return len(rows)


def sync_investment_transactions(creds, log, errors):
    """Buys, sells, dividends, fees, contributions, transfers. Not a cursor API: re-pull the whole window each run and
    merge by Plaid's investment_transaction_id, so edits are picked up and nothing is duplicated."""
    p = store.path("investments", "transactions.json")
    existing = store.read_json(p, [])
    by_pid = {t["pid"]: i for i, t in enumerate(existing)}
    added = updated = 0
    for fp, item in store.institutions():
        if not acc.of_types(item["accounts"], "investment"):
            continue
        name = item["institution_name"]
        try:
            txns, secs, offset = [], {}, 0
            while True:
                r = plaid_api.call("/investments/transactions/get", {
                    "access_token": item["access_token"], "start_date": HISTORY_START, "end_date": _today(),
                    "options": {"count": 500, "offset": offset}}, creds)
                secs.update({x["security_id"]: x for x in r.get("securities", [])})
                txns += r["investment_transactions"]
                offset += len(r["investment_transactions"])
                if offset >= r["total_investment_transactions"] or not r["investment_transactions"]:
                    break
        except plaid_api.PlaidError as e:
            if e.code in SKIP_HOLDINGS_ERRORS:
                log("%s: investment transactions skipped (%s)" % (name, e.code))
            else:
                errors.append({"institution": name, "step": "investment_transactions", "code": e.code, "message": e.message})
                log("%s: investment transactions FAILED (%s)" % (name, e.code))
            continue
        for t in txns:
            sec = secs.get(t.get("security_id")) or {}
            rec = {"date": t["date"], "src": acc.account_src(item["accounts"], t["account_id"]),
                   "type": "%s/%s" % (t["type"], t["subtype"]) if t.get("subtype") else t["type"],
                   "security": sec.get("name"), "ticker": sec.get("ticker_symbol") or sec.get("name") or t.get("security_id"),
                   "m": t.get("name"), "amt": t["amount"], "quantity": t.get("quantity"), "price": t.get("price"),
                   "pid": t["investment_transaction_id"]}
            i = by_pid.get(rec["pid"])
            if i is None:
                existing.append(rec)
                by_pid[rec["pid"]] = len(existing) - 1
                added += 1
            elif existing[i] != rec:
                existing[i] = rec
                updated += 1
        log("%s: %d investment transactions" % (name, len(txns)))
    store.write_json(p, existing)
    return {"added": added, "updated": updated, "total": len(existing)}


def sync_liabilities(creds, log, errors):
    rows, today = [], _today()
    for fp, item in store.institutions():
        debt = acc.of_types(item["accounts"], "credit", "loan")
        if not debt:
            continue
        name = item["institution_name"]
        try:
            r = plaid_api.call("/liabilities/get", {"access_token": item["access_token"],
                                                    "options": {"account_ids": list(debt)}}, creds)
        except plaid_api.PlaidError as e:
            if e.code in SKIP_LIABILITY_ERRORS:
                log("%s: liabilities skipped (%s)" % (name, e.code))
            else:
                errors.append({"institution": name, "step": "liabilities", "code": e.code, "message": e.message})
                log("%s: liabilities FAILED (%s)" % (name, e.code))
            continue
        bal = {a["account_id"]: (a.get("balances") or {}).get("current") for a in r["accounts"]}
        liab = r["liabilities"]
        for c in liab.get("credit") or []:
            rows.append({"src": acc.account_src(item["accounts"], c["account_id"]), "kind": "credit",
                         "balance": bal.get(c["account_id"]),
                         "aprs": [{"type": a.get("apr_type"), "pct": a.get("apr_percentage"),
                                   "balance_subject": a.get("balance_subject_to_apr")} for a in c.get("aprs") or []],
                         "last_statement_balance": c.get("last_statement_balance"),
                         "last_statement_date": c.get("last_statement_issue_date"),
                         "minimum_payment": c.get("minimum_payment_amount"),
                         "next_due_date": c.get("next_payment_due_date"),
                         "last_payment_amount": c.get("last_payment_amount"),
                         "last_payment_date": c.get("last_payment_date"), "is_overdue": c.get("is_overdue")})
        for kind in ("student", "mortgage"):
            for l in liab.get(kind) or []:
                rate = l.get("interest_rate_percentage")
                if rate is None and l.get("interest_rate"):
                    rate = l["interest_rate"].get("percentage")
                rows.append({"src": acc.account_src(item["accounts"], l["account_id"]), "kind": kind,
                             "balance": bal.get(l["account_id"]),
                             "aprs": [{"type": "interest_rate", "pct": rate}] if rate is not None else [],
                             "minimum_payment": l.get("minimum_payment_amount"),
                             "next_due_date": l.get("next_payment_due_date"),
                             "last_payment_amount": l.get("last_payment_amount"),
                             "last_payment_date": l.get("last_payment_date"), "is_overdue": l.get("is_overdue")})
        log("%s: liabilities ok" % name)
    store.write_json(store.path("balances", "liabilities.json"), {"as_of": today, "liabilities": rows}, indent=1)
    hp = store.path("balances", "liabilities_history.json")
    hist = [x for x in store.read_json(hp, []) if x["date"] != today] + [dict(r, date=today) for r in rows]
    store.write_json(hp, hist)
    return len(rows)


def separate_logins(ledger):
    """Accounts with the same name under two logins must not share one balance row."""
    items = list(store.institutions())
    changed, renamed = dedup.unique_labels(items, ledger.rows)
    if renamed:
        ledger.save()
    for fp, item in items:
        if fp in changed:
            store.write_json(fp, item, indent=2)


def refresh(log=print):
    """Run every step. Returns {"ok", "errors", "counts"}; ok is False if any institution failed."""
    creds = plaid_api.credentials()
    cfg = store.config()
    errors, counts = [], {}
    ledger = Ledger.load()
    separate_logins(ledger)
    counts["transactions"] = sync_transactions(creds, ledger, cfg.get("include_deposits", False), log, errors)
    active_items = {i["item_id"] for _, i in store.institutions() if i.get("item_id")}
    marked = ledger.reconcile(active_items)  # marks, never deletes: manual history stays in the file
    counts["csv_rows_covered_by_plaid"] = len(marked)
    if marked:
        log("reconciled: %d manual or retired rows are covered by Plaid rows (kept, excluded from totals)" % len(marked))
    changed = categorize_rows(ledger.rows)
    ledger.save()
    counts["recategorized"] = changed
    counts["balances"] = sync_balances(creds, log, errors)
    counts["holdings"] = sync_holdings(creds, log, errors)
    counts["liabilities"] = sync_liabilities(creds, log, errors)
    if cfg.get("investment_transactions", True):  # on by default; set false in config.json to skip
        counts["investment_transactions"] = sync_investment_transactions(creds, log, errors)
    problems = ledger.verify()
    for p in problems:
        errors.append({"institution": "ledger", "step": "integrity", "code": "INTEGRITY", "message": p})
        log("INTEGRITY: " + p)
    dup = ledger.duplicate_groups()
    if dup:
        log("note: %d groups share (date, account, amount, merchant); genuine same-day repeats or a re-link overlap" % len(dup))
    return {"ok": not errors, "errors": errors, "counts": counts}
