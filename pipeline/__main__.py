"""python3 -m pipeline <command>

  setup [--from-env FILE]  store your Plaid client id and secret in the macOS Keychain (prompts, or reads a .env file)
  anthropic-key      store your Anthropic API key in the Keychain (for reading statements)
  extract FILE       read a statement PDF/image with Claude and print what it found (imports nothing)
  phone [NAME.ts.net|off]  allow your phone to open the app over Tailscale (private to your own devices)
  refresh            sync from Plaid, recategorize, export the bundle
  export             rebuild the bundle from what is already on disk
  recategorize [--backfill|--deposits]  reapply rules.csv; --backfill re-reads Plaid's categories once; --deposits adds past incoming money
  ingest FILE        add transactions from a finance bundle (.json) to the ledger
  serve [--port N] [--open]  run the local service and open the app (http://127.0.0.1:8765)
  install-schedule   write the 06:00/13:00/20:00 LaunchAgent file (does not load it)
  install-service    write the always-on app service LaunchAgent file (does not load it)
  install            set up the Dock app, the background service and the schedule (run from the installed copy)
  uninstall          remove the app and agents (never the data)
  update [--check]   install the newest tagged release
  browser NAME       how the Personal Finance app opens: chrome (default), safari, or browser (your default browser)
  version            show the version
  items              health of each linked bank: errors, re-login needed, consent expiry
  status             show the last refresh result
Data folder: $HOUSEHOLD_DATA or ~/Library/Application Support/Household
"""
import getpass
import json
import os
import sys

from . import __version__, export, extract, importer, installer, linking, plaid_api, run, schedule, service, store, update


def cmd_refresh():
    try:
        res = run.run_refresh(notify_on_failure=True)
    finally:
        update.scheduled()   # the Safari Dock app never runs the launcher, so the daily job looks for releases too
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
        if "--from-env" in argv:  # move existing keys from a .env file into the Keychain; nothing is printed
            vals = {}
            for line in open(argv[argv.index("--from-env") + 1]):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = v.strip().strip("'\"")
            cid, secret, env = vals.get("PLAID_CLIENT_ID"), vals.get("PLAID_SECRET"), (vals.get("PLAID_ENV") or "trial").lower()
            if not cid or not secret:
                print("That file has no PLAID_CLIENT_ID / PLAID_SECRET.")
                return 2
        else:
            cid = input("Plaid client_id: ").strip()
            secret = getpass.getpass("Plaid secret (hidden): ").strip()
            env = (input("Environment [trial/production/sandbox] (trial): ").strip() or "trial")
        plaid_api.save_credentials(cid, secret, env)
        print("Saved to the macOS Keychain (environment: %s). Check with: python3 -m pipeline keys" % env)
        return 0
    if cmd == "phone":
        cfg = store.config()
        arg = argv[2] if len(argv) > 2 else ""
        if arg == "off":
            cfg.pop("remote_hosts", None)
            store.write_json(store.path("config.json"), cfg, indent=1)
            print("Phone access is off. Also run: tailscale serve reset")
            return 0
        if not service.valid_remote_host(arg):
            print("""Open the app on your phone, privately, over Tailscale (free, tailscale.com):
  1. Install Tailscale on this Mac and your phone and sign in to the same account.
  2. In the Tailscale admin console (login.tailscale.com/admin/dns) turn on MagicDNS and HTTPS certificates.
  3. Run:  tailscale serve --bg 8765        (use serve, never funnel: funnel puts it on the open internet)
  4. Run:  python3 -m pipeline phone YOUR-MAC.YOUR-TAILNET.ts.net      (the name tailscale serve prints)
  5. On the phone, open https://YOUR-MAC.YOUR-TAILNET.ts.net, then Share, Add to Home Screen.
The phone can open the app only while this Mac is on and awake.""")
            return 2
        cfg["remote_hosts"] = sorted(set(cfg.get("remote_hosts") or []) | {arg.lower()})
        store.write_json(store.path("config.json"), cfg, indent=1)
        print("Allowed %s. Restart the service for it to take effect: python3 -m pipeline serve" % arg.lower())
        return 0
    if cmd == "anthropic-key":
        key = getpass.getpass("Anthropic API key (hidden): ").strip()
        try:
            extract.check_key(key)
        except extract.ExtractError as e:
            print("Not saved: %s" % e.message)
            return 1
        extract.save_key(key)
        print("Saved to the macOS Keychain.")
        return 0
    if cmd == "extract":
        if len(argv) < 3:
            print("usage: python3 -m pipeline extract FILE")
            return 2
        try:
            with open(argv[2], "rb") as f:
                d = extract.extract(os.path.basename(argv[2]), f.read())
        except extract.ExtractError as e:
            print(e.message)
            return 1
        for s in d["statements"]:
            c = s["check"]
            print("%s %s (%s): %s to %s, %d rows, opening %s, closing %s, balance check: %s" % (
                s["institution"], s["account_name"], s["kind"], s["period_start"], s["period_end"], len(s["transactions"]),
                s["opening_balance"], s["closing_balance"], "n/a" if c["ok"] is None else ("matches" if c["ok"] else "off by %.2f" % c["diff"])))
        print("%d rows dropped. Draft saved under imports/statements; import it from the app." % d["dropped_rows"])
        return 0
    if cmd == "keys":  # presence check only: never prints or reads back the secret
        have = plaid_api.keychain_has()
        print("Keychain: client id %s, secret %s; environment: %s" % ("present" if have["client_id"] else "MISSING",
              "present" if have["secret"] else "MISSING", store.config().get("plaid_env", "not set")))
        return 0 if all(have.values()) else 1
    if cmd == "refresh":
        return cmd_refresh()
    if cmd == "recategorize":
        from . import sync
        from .categorize import apply as categorize_rows
        from .ledger import Ledger
        with store.lock(wait=True):
            if "--deposits" in argv:
                print(sync.backfill_deposits())
            elif "--backfill" in argv:
                print(sync.backfill_bank_categories())
            else:
                lg = Ledger.load()
                print({"recategorized": categorize_rows(lg.rows)})
                lg.save()
            export.write()
        return 0
    if cmd == "export":
        export.write()
        return 0
    if cmd == "ingest" and len(argv) > 2:
        return cmd_ingest(argv[2])
    if cmd == "serve":
        port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 8765
        service.serve(port, open_browser="--open" in argv)
        return 0
    if cmd == "install-schedule":
        return schedule.install()
    if cmd == "install-service":
        return schedule.install_service()
    if cmd == "install":
        return installer.install()
    if cmd == "uninstall":
        return installer.uninstall()
    if cmd == "update":
        return update.main(argv)
    if cmd == "browser":
        if len(argv) < 3 or argv[2] not in ("chrome", "safari", "browser"):
            print("usage: python3 -m pipeline browser chrome|safari|browser")
            return 2
        cfg = store.config()
        cfg["browser"] = argv[2]
        store.write_json(store.path("config.json"), cfg, indent=1)
        print("The Personal Finance app will open in: %s" % argv[2])
        return 0
    if cmd == "version":
        print(__version__)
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
