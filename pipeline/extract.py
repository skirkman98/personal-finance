"""Read a bank or card statement (PDF, screenshot, or text) with Claude and turn it into a reviewable draft.

Nothing here writes to the ledger: `extract()` returns a draft, the person reviews it in the app, and `to_import()` converts the
confirmed draft into the (accounts, transactions) that importer.import_transactions already takes. Standard library only, like
plaid_api.py. The API key lives in the macOS Keychain (service "household-anthropic") or ANTHROPIC_API_KEY, never in the data folder.
The file is sent to Anthropic only when the person drops it on the app.
"""
import base64
import hashlib
import json
import math
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime

from . import accounts as acc, store

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2026-10-21"
DEFAULT_MODEL = "claude-sonnet-5-5"
KEYCHAIN_SERVICE = "household-anthropic"
KINDS = ("cash", "credit", "investment", "retirement", "loan")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
MAX_FILE = 25 * 1024 * 1024
urlopen = urllib.request.urlopen  # tests replace this
sleep = time.sleep


class ExtractError(Exception):
    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code, self.message = code, message or code


# ---- API key ----
def _keychain_get():
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "api_key", "-w"],
                           capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def api_key():
    k = os.environ.get("ANTHROPIC_API_KEY") or _keychain_get()
    if not k:
        raise ExtractError("NO_KEY", "No Anthropic API key yet. Add one on Home under Read statements with Claude.")
    return k


def key_present():
    if os.environ.get("ANTHROPIC_API_KEY"):
        return True
    try:
        return subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "api_key"],
                              capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


def save_key(key):
    subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", "api_key", "-w", key],
                   check=True, capture_output=True)


def model():
    return store.config().get("extract_model") or DEFAULT_MODEL


# ---- API call ----
def call(body, key=None, retries=3):
    """POST to the Messages API. Retries only rate limits, overloads and network errors."""
    key = key or api_key()
    data = json.dumps(body).encode()
    for attempt in range(retries):
        req = urllib.request.Request(API_URL, data=data, method="POST", headers={
            "content-type": "application/json", "x-api-key": key, "anthropic-version": API_VERSION})
        try:
            with urlopen(req, timeout=300) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                msg = json.loads(raw).get("error", {}).get("message", "")
            except ValueError:
                msg = ""
            if e.code in (429, 500, 502, 503, 529) and attempt < retries - 1:
                sleep(2 ** attempt * 2)
                continue
            if e.code == 401:
                raise ExtractError("BAD_KEY", "Anthropic rejected that API key.")
            raise ExtractError("API_%d" % e.code, msg or "Anthropic returned an error (%d)." % e.code)
        except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
            if attempt < retries - 1:
                sleep(2 ** attempt * 2)
                continue
            raise ExtractError("NETWORK", "Could not reach Anthropic: %s" % e)


def check_key(key):
    """Prove a key works with the cheapest possible request before storing it."""
    call({"model": model(), "max_tokens": 16, "messages": [{"role": "user", "content": "ok"}]}, key=key, retries=1)


# ---- prompt and schema ----
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["statements"],
    "properties": {"statements": {"type": "array", "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["institution", "account_name", "last4", "kind", "period_start", "period_end",
                     "opening_balance", "closing_balance", "transactions"],
        "properties": {
            "institution": {"type": "string"},
            "account_name": {"type": "string"},
            "last4": {"type": "string"},
            "kind": {"type": "string", "enum": list(KINDS)},
            "period_start": {"type": "string"},
            "period_end": {"type": "string"},
            "opening_balance": {"type": ["number", "null"]},
            "closing_balance": {"type": ["number", "null"]},
            "transactions": {"type": "array", "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["date", "description", "amount"],
                "properties": {"date": {"type": "string"}, "description": {"type": "string"}, "amount": {"type": "number"}}}},
        }}}},
}

PROMPT = """Extract every account statement in this file into the schema.

Rules:
- One entry per account. A file may hold several accounts; a combined statement has one entry for each.
- Dates are ISO (YYYY-MM-DD). Statements often omit the year on each line: take it from the statement period, and for a period that spans New Year give January lines the new year.
- amount: money OUT of the account (purchases, withdrawals, fees, interest charged, card payments received count as the opposite) is POSITIVE; money IN (deposits, paychecks, refunds, credits, payments made to a card) is NEGATIVE. Use the same rule for every account kind.
- description: the merchant text as printed, without the date and without running balances.
- opening_balance and closing_balance are the balances printed on the statement. For a credit card or loan they are the amount owed (positive when money is owed). Use null when the statement does not show one.
- kind: cash (checking, savings), credit (credit card), investment (brokerage), retirement (401k, IRA), loan.
- last4: the last four digits of the account number if shown, else an empty string.
- Include only real transactions. Leave out running totals, balance-forward lines, and interest or fee summaries that repeat itemized lines.
- Do not guess. If a value is unreadable, leave the row out rather than inventing it."""


def _content_blocks(name, raw):
    ext = os.path.splitext(name.lower())[1]
    b64 = base64.standard_b64encode(raw).decode()
    if ext == ".pdf":
        return [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}}]
    if ext in IMAGE_TYPES:
        return [{"type": "image", "source": {"type": "base64", "media_type": IMAGE_TYPES[ext], "data": b64}}]
    if ext in (".csv", ".txt"):
        return [{"type": "text", "text": "File contents:\n\n" + raw.decode("utf-8", "replace")}]
    if ext in (".heic", ".heif"):
        raise ExtractError("BAD_TYPE", "HEIC photos are not supported. Export the image as JPG or PNG first.")
    raise ExtractError("BAD_TYPE", "Drop a PDF, a screenshot (PNG, JPG, WEBP) or a CSV.")


def read_statement(name, raw, key=None):
    """One Claude call -> the parsed, unvalidated draft."""
    body = {"model": model(), "max_tokens": 32000,
            "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
            "messages": [{"role": "user", "content": _content_blocks(name, raw) + [{"type": "text", "text": PROMPT}]}]}
    resp = call(body, key=key)
    if resp.get("stop_reason") == "refusal":
        raise ExtractError("REFUSED", "Claude declined to read this file.")
    if resp.get("stop_reason") == "max_tokens":
        raise ExtractError("TOO_LONG", "This statement is too long to read in one go. Split the PDF into smaller parts.")
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    try:
        return json.loads(text)
    except ValueError:
        raise ExtractError("BAD_REPLY", "Claude's reply could not be read. Try again.")


# ---- validation ----
def _iso(s):
    try:
        datetime.strptime(str(s), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def validate(draft):
    """Clean a draft in place of trusting it: drop bad rows (counted), fix kinds, and run the balance check."""
    out, dropped = [], 0
    for s in (draft or {}).get("statements") or []:
        rows = []
        for t in s.get("transactions") or []:
            if _iso(t.get("date")) and _num(t.get("amount")) and str(t.get("description", "")).strip():
                rows.append({"date": t["date"], "description": str(t["description"]).strip()[:200], "amount": round(float(t["amount"]), 2)})
            else:
                dropped += 1
        kind = s.get("kind") if s.get("kind") in KINDS else "cash"
        o, c = s.get("opening_balance"), s.get("closing_balance")
        o, c = (round(float(o), 2) if _num(o) else None), (round(float(c), 2) if _num(c) else None)
        net = round(sum(r["amount"] for r in rows), 2)
        if o is None or c is None or kind in ("investment", "retirement"):
            check = {"ok": None, "diff": None}      # nothing to compare, or holdings move for reasons a list of rows can't show
        else:
            expected = round(o + net, 2) if kind in ("credit", "loan") else round(o - net, 2)
            diff = round(c - expected, 2)
            check = {"ok": abs(diff) <= 0.01, "diff": diff}
        out.append({"institution": str(s.get("institution", "")).strip(), "account_name": str(s.get("account_name", "")).strip(),
                    "last4": re.sub(r"\D", "", str(s.get("last4", "")))[-4:], "kind": kind,
                    "period_start": s.get("period_start") if _iso(s.get("period_start")) else "",
                    "period_end": s.get("period_end") if _iso(s.get("period_end")) else "",
                    "opening_balance": o, "closing_balance": c, "net": net, "check": check, "transactions": rows})
    return {"statements": out, "dropped_rows": dropped}


# ---- storage ----
def _dir():
    d = store.path("imports", "statements")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _safe(name):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "statement"))[:80]


def extract(name, raw, key=None):
    """Save the original, read it (or reuse the saved reading of the same file), and return the validated draft."""
    if len(raw) > MAX_FILE:
        raise ExtractError("TOO_BIG", "That file is over 25 MB.")
    digest = hashlib.sha256(raw).hexdigest()
    d = _dir()
    index_path = os.path.join(d, "index.json")
    index = store.read_json(index_path, {}) or {}
    if digest in index:
        draft = store.read_json(os.path.join(d, index[digest] + ".extract.json"))
        if draft:
            return dict(draft, id=index[digest], duplicate=True, file=name)
    key = key or api_key()                       # fail on a missing key before keeping a copy of the file
    base = "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), _safe(name))
    fp = os.path.join(d, base)
    with open(fp, "wb") as f:
        f.write(raw)
    os.chmod(fp, 0o600)
    draft = validate(read_statement(name, raw, key))
    draft.update(id=base, file=name, duplicate=False)
    store.write_json(os.path.join(d, base + ".extract.json"), draft, indent=1)
    index[digest] = base
    store.write_json(index_path, index, indent=1)
    return draft


# ---- commit ----
def to_import(statements, choices):
    """statements: the reviewed draft's statements. choices: one per statement, either
    {"account": "<existing bundle account id>"} or {"new": {"name", "institution", "kind"}}, optionally "set_balance": true.
    Returns (accounts, transactions) shaped for importer.import_transactions."""
    accts, txns = [], []
    for s, ch in zip(statements, choices):
        if ch.get("skip"):
            continue
        if ch.get("account"):
            aid = str(ch["account"])
            if ch.get("set_balance") and s.get("closing_balance") is not None:
                accts.append({"id": aid, "balance": s["closing_balance"]})   # importer applies it to a typed-in account only
        else:
            n = ch.get("new") or {}
            name = str(n.get("name") or s.get("account_name") or "Imported account").strip()
            inst = str(n.get("institution") or s.get("institution") or "").strip()
            aid = acc.slug(name + "-" + inst)
            bal = s.get("closing_balance") if ch.get("set_balance") and s.get("closing_balance") is not None else 0
            accts.append({"id": aid, "name": name, "institution": inst, "kind": n.get("kind") if n.get("kind") in KINDS else s.get("kind", "cash"),
                          "balance": bal})
        for t in s.get("transactions") or []:
            if _iso(t.get("date")) and _num(t.get("amount")):
                txns.append({"date": t["date"], "account": aid, "merchant": str(t.get("description", ""))[:200],
                             "amount": round(float(t["amount"]), 2)})
    return accts, txns
