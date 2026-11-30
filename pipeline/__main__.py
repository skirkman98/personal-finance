"""python3 -m pipeline <command>

  setup              store your Plaid client id and secret in the macOS Keychain
  refresh            sync from Plaid, recategorize, export the bundle
  export             rebuild the bundle from what is already on disk
  ingest FILE        add transactions from a finance bundle (.json) to the ledger
  import-legacy DIR  one-time import from the original ~/Code/personal-finance repo
  serve [--port N] [--open]  run the local service and open the app (http://127.0.0.1:8765)
  install-schedule   write the 06:00/13:00/20:00 LaunchAgent file (does not load it)
  items              health of each linked bank: errors, re-login needed, consent expiry
  status             show the last refresh result
Data folder: $HOUSEHOLD_DATA or ~/Library/Application Support/Household
"""
import getpass
import json
import sys

from . import export, importer, linking, plaid_api, run, schedule, service, store


def cmd_refresh():
    res = run.run_refresh(notify_on_failure=True)
    for e in res["errors"]:
        print("FAILED %s %s: %s %s" % (e["institution"], e["step"], e["code"], e["message"]))
    return 0 if res["ok"] else 1


def cmd_ingest(path):
    b = store.read_json(path)
    if not b or b.get("format") != "finance-bundle":
        print("Not a finance bundle: %s" % path)
        return 2
    n = importer.import_transactions(b.get("accounts"), b.get("transactions"), "bundle")
    print("Ingested: %(added)d added, %(duplicates)d already present; %(covered_by_plaid)d rows covered by Plaid "
          "(kept, not counted twice); %(unknown_account)d with an unknown account" % n)
    return 0


def cmd_items():
    bad = 0
    for r in linking.items_health():
        bad += bool(r.get("error"))
        print("%-30s %-9s %2d accts  billed=%s  consent_expires=%s  %s" % (
            r["institution"][:30], r["kind"], r["accounts"], ",".join(r.get("billed", [])) or "-",
            r.get("consent_expires") or "none", ("NEEDS ATTENTION: %s" % r["error"]) if r.get("error") else "ok"))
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
    if cmd == "serve":
        port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 8765
        service.serve(port, open_browser="--open" in argv)
        return 0
    if cmd == "install-schedule":
        return schedule.install()
    if cmd == "items":
        return cmd_items()
    if cmd == "status":
        print(json.dumps(store.read_json(store.path("status.json"), {}), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
