"""One-time import of the original private pipeline's data (the ~/Code/personal-finance repo) into a household data folder.

Copies institutions (tokens stay local), converts normalized_transactions.json into the ledger, and carries over balance,
liability and holdings history, category rules, display names and typed-in accounts. Never modifies the legacy repo.
"""
import importlib.util
import os
import shutil

from . import store
from .accounts import slug

INCLUDED = [("balances-data/balance_history.json", "balances/history.json"),
            ("balances-data/liabilities.json", "balances/liabilities.json"),
            ("balances-data/liabilities_history.json", "balances/liabilities_history.json"),
            ("investments-data/holdings_snapshot.json", "investments/holdings_snapshot.json"),
            ("investments-data/holdings_history.json", "investments/holdings_history.json"),
            ("investments-data/normalized_investment_transactions.json", "investments/transactions.json"),
            ("categorization/category_rules.csv", "rules.csv")]
MANUAL_KIND = {"investments": "investment", "illiquid": "illiquid", "retirement": "retirement", "cash": "cash"}


def import_legacy(repo, log=print):
    repo = os.path.expanduser(repo)
    inst_src = os.path.join(repo, "api-connections", "plaid", "institutions")
    os.makedirs(store.path("institutions"), mode=0o700, exist_ok=True)
    for name in sorted(os.listdir(inst_src)):
        if name.endswith(".json"):
            shutil.copyfile(os.path.join(inst_src, name), store.path("institutions", name))
    for src, dst in INCLUDED:
        sp = os.path.join(repo, src)
        if os.path.exists(sp):
            os.makedirs(os.path.dirname(store.path(dst)), exist_ok=True)
            shutil.copyfile(sp, store.path(dst))

    rows = []
    tx = os.path.join(repo, "transactions-data", "normalized_transactions.json")
    if os.path.exists(tx + ".pre-dedupe.bak"):
        tx += ".pre-dedupe.bak"  # the original, before CSV twins of Plaid rows were deleted from the old file
        log("using the pre-dedupe original: its CSV rows are kept and marked, not lost")
    for t in store.read_json(tx, []):
        r = {"date": t["date"], "account": t["src"], "merchant": t["m"], "amount": t["amt"],
             "category": t["cat"], "source": "plaid" if t.get("pid") else "csv"}
        if t.get("pid"):
            r["pid"] = t["pid"]
        if t.get("tag"):
            r["tag"] = t["tag"]
        rows.append(r)
    from .ledger import Ledger
    led = Ledger(rows)
    led.adopt_archive()
    led.reconcile({i["item_id"] for _, i in store.institutions() if i.get("item_id")})
    led.save()

    spec = importlib.util.spec_from_file_location("legacy_dash", os.path.join(repo, "dashboards", "build_finance_dashboard.py"))
    dash = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dash)
    cfg = {"plaid_env": "trial", "include_deposits": False, "investment_transactions": True,
           "account_names": dash.NAME_OVERRIDES, "institution_names": dash.INSTITUTION_OVERRIDES}
    store.write_json(store.path("config.json"), cfg, indent=1)
    manual = store.read_json(os.path.join(repo, "dashboards", "manual_config.json"), {}).get("manual_assets", [])
    store.write_json(store.path("manual.json"), [
        {"name": m["name"], "institution": m["institution"], "kind": MANUAL_KIND.get(m["bucket"], "investment"),
         "balance": float(m["value"]), "note": m.get("note", "")} for m in manual], indent=1)
    store.lock_down()
    log("Imported %d transactions (%d active), %d institutions, %d manual accounts -> %s"
        % (len(rows), len(led.active()), len(os.listdir(store.path("institutions"))), len(manual), store.data_dir()))
