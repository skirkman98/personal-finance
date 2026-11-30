"""Where a household's data lives, and safe JSON I/O.

The data folder is outside this repo: $HOUSEHOLD_DATA, else ~/Library/Application Support/Household.
Layout:
  config.json          settings (plaid_env, display names, options)
  rules.csv            merchant -> category rules (falls back to pipeline/default_rules.csv)
  manual.json          typed-in accounts that no connection covers
  institutions/*.json  one linked Plaid Item each: access token, accounts, cursor, kind
  ledger/transactions.json
  balances/history.json, balances/liabilities.json, balances/liabilities_history.json
  investments/holdings_snapshot.json, investments/holdings_history.json
  exports/finance-bundle.json
  status.json          last refresh result
"""
import json
import os
import tempfile


def data_dir():
    return os.environ.get("HOUSEHOLD_DATA") or os.path.expanduser("~/Library/Application Support/Household")


def path(*parts):
    return os.path.join(data_dir(), *parts)


def read_json(p, default=None):
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(p, obj, indent=None):
    """Atomic: a crash mid-write never leaves a half-written ledger."""
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=indent, separators=None if indent else (",", ":"))
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def config():
    return read_json(path("config.json"), {}) or {}


def institutions():
    """[(file_path, item_dict)] for every linked Item, sorted by file name."""
    d = path("institutions")
    if not os.path.isdir(d):
        return []
    out = []
    for name in sorted(os.listdir(d)):
        if name.endswith(".json"):
            fp = os.path.join(d, name)
            out.append((fp, read_json(fp)))
    return out
