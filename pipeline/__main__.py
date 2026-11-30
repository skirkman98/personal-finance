"""python3 -m pipeline <command>

  setup              store your Plaid client id and secret in the macOS Keychain
  refresh            sync from Plaid, recategorize, export the bundle
  export             rebuild the bundle from what is already on disk
  ingest FILE        add transactions from a finance bundle (.json) to the ledger
  import-legacy DIR  one-time import from the original ~/Code/personal-finance repo
  items              health of each linked bank: errors, re-login needed, consent expiry
  status             show the last refresh result
Data folder: $HOUSEHOLD_DATA or ~/Library/Application Support/Household
"""
import getpass
import json
import sys
from datetime import datetime

from . import categorize, export, ledger, plaid_api, store, sync


def _status(ok, **extra):
    s = store.read_json(store.path("status.json"), {}) or {}
    now = datetime.now().isoformat(timespec="seconds")
    s.update(dict(extra, last_run=now, ok=ok))
    if ok:
        s["last_success"] = now
    store.write_json(store.path("status.json"), s, indent=1)


def cmd_refresh():
    if not plaid_api.wait_for_network():
        print("No network: production.plaid.com does not resolve.")
        _status(False, failed_step="network")
        return 1
    result = sync.refresh()
    export.write()
    _status(result["ok"], errors=result["errors"], counts=result["counts"],
            failed_step=None if result["ok"] else "; ".join("%s/%s" % (e["institution"], e["step"]) for e in result["errors"]))
    for e in result["errors"]:
        print("FAILED %s %s: %s %s" % (e["institution"], e["step"], e["code"], e["message"]))
    return 0 if result["ok"] else 1


def cmd_ingest(path):
    b = store.read_json(path)
    if not b or b.get("format") != "finance-bundle":
        print("Not a finance bundle: %s" % path)
        return 2
    ids = {a["id"]: a for a in b["accounts"]}
    led = ledger.Ledger.load()
    known = {r["account"] for r in led.rows}
    manual = store.read_json(store.path("manual.json"), []) or []
    have = {m.get("id") for m in manual}
    aliases = store.config().get("account_aliases", {})
    rows = []
    for t in b["transactions"]:
        a = ids.get(t["account"])
        src = aliases.get(t["account"]) or ("manual:" + t["account"])
        if a and src.startswith("manual:") and t["account"] not in have:
            manual.append({"id": t["account"], "src": src, "name": a["name"], "institution": a.get("institution", ""),
                           "kind": a["kind"], "balance": a["balance"]})
            have.add(t["account"])
        rows.append(dict(t, account=src))
    n = led.ingest(rows)
    active_items = {i["item_id"] for _, i in store.institutions() if i.get("item_id")}
    n["matched_plaid"] = len(led.reconcile(active_items))
    categorize.apply(led.rows)
    led.save()
    store.write_json(store.path("manual.json"), manual, indent=1)
    print("Ingested: %(added)d added, %(duplicates)d already present; %(matched_plaid)d rows covered by Plaid (kept, not counted twice)" % n)
    return 0


def cmd_items():
    creds = plaid_api.credentials()
    bad = 0
    for fp, item in store.institutions():
        try:
            r = plaid_api.call("/item/get", {"access_token": item["access_token"]}, creds)["item"]
        except plaid_api.PlaidError as e:
            print("%-30s ERROR %s" % (item["institution_name"], e.code))
            bad += 1
            continue
        err = r.get("error")
        bad += bool(err)
        print("%-30s %-9s %2d accts  billed=%s  consent_expires=%s  %s" % (
            item["institution_name"][:30], item.get("kind", "?"), len(item["accounts"]), ",".join(r.get("billed_products", [])) or "-",
            (r.get("consent_expiration_time") or "none")[:10], ("NEEDS ATTENTION: %s" % err["error_code"]) if err else "ok"))
    return 1 if bad else 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "setup":
        cid = input("Plaid client_id: ").strip()
        secret = getpass.getpass("Plaid secret (hidden): ").strip()
        env = (input("Environment [trial/production/sandbox] (trial): ").strip() or "trial")
        plaid_api.save_credentials(cid, secret, env)
        print("Saved to the macOS Keychain.")
        return 0
    if cmd == "refresh":
        return cmd_refresh()
    if cmd == "export":
        export.write()
        return 0
    if cmd == "ingest" and len(argv) > 2:
        return cmd_ingest(argv[2])
    if cmd == "import-legacy" and len(argv) > 2:
        from .legacy import import_legacy
        import_legacy(argv[2])
        return 0
    if cmd == "items":
        return cmd_items()
    if cmd == "status":
        print(json.dumps(store.read_json(store.path("status.json"), {}), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
