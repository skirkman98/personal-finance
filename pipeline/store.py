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
import contextlib
import fcntl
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
    """Atomic: a crash mid-write never leaves a half-written ledger. Files are owner-only (they can hold tokens)."""
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=indent, separators=None if indent else (",", ":"))
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_text(p, text):
    """Atomic, owner-only text write (used for rules.csv)."""
    os.makedirs(os.path.dirname(p), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", newline="") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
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


def lock_down():
    """Owner-only permissions on the whole data folder (it holds Plaid access tokens and bank data)."""
    root = data_dir()
    if not os.path.isdir(root):
        return
    os.chmod(root, 0o700)
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            os.chmod(os.path.join(dirpath, d), 0o700)
        for f in filenames:
            os.chmod(os.path.join(dirpath, f), 0o600)


class Busy(Exception):
    """Another process (a scheduled refresh, the service) is already changing this household's data."""


@contextlib.contextmanager
def lock(wait=True):
    """Cross-process lock: only one thing at a time may change the ledger, so a scheduled refresh and an in-app import
    can never interleave their writes."""
    os.makedirs(data_dir(), mode=0o700, exist_ok=True)
    f = open(path(".lock"), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        f.close()
        raise Busy()
    try:
        yield
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()
