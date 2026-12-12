"""Merchant -> category. First matching rule (by Priority) wins; otherwise keep a known existing category;
otherwise use the bank's own category if we can map it; otherwise "Other"."""
import csv
import os
import re

from . import store

HERE = os.path.dirname(os.path.abspath(__file__))
TRANSFER = "Transfers & Payments"

# Plaid personal_finance_category.primary -> our categories (used only when no rule matches)
PFC_MAP = {
    "FOOD_AND_DRINK": "Dining & Entertainment", "ENTERTAINMENT": "Dining & Entertainment",
    "TRANSPORTATION": "Transit", "TRAVEL": "Travel", "GENERAL_MERCHANDISE": "Shopping & Merchandise",
    "MEDICAL": "Health & Personal Care", "PERSONAL_CARE": "Health & Personal Care",
    "RENT_AND_UTILITIES": "Housing & Utilities", "HOME_IMPROVEMENT": "Shopping & Merchandise",
    "BANK_FEES": "Debt & Fees", "LOAN_PAYMENTS": TRANSFER, "TRANSFER_IN": TRANSFER, "TRANSFER_OUT": TRANSFER,
    "INCOME": "Income",
}
# Plaid files taxes, government offices and donations under one heading, so only the detail can tell them apart
GOVERNMENT = {"GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "Taxes", "GOVERNMENT_AND_NON_PROFIT_DONATIONS": "Charitable Giving & Gifts"}
PFC_DETAIL = {**GOVERNMENT, "FOOD_AND_DRINK_GROCERIES": "Groceries", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "Shopping & Merchandise"}

# Old names mapped onto the current taxonomy; the identity entries make reruns safe.
KNOWN = {
    "Dining & entertainment": "Dining & Entertainment", "Dining & Entertainment": "Dining & Entertainment",
    "Travel": "Travel", "Transit": "Transit",
    "Shopping & merchandise": "Shopping & Merchandise", "Shopping & Merchandise": "Shopping & Merchandise",
    "Health & personal care": "Health & Personal Care", "Health & Personal Care": "Health & Personal Care",
    "Housing & utilities": "Housing & Utilities", "Housing & Utilities": "Housing & Utilities",
    "Debt & fees": "Debt & Fees", "Debt & Fees": "Debt & Fees",
    "Cash & P2P": "Cash & P2P (Unresolved)", "Cash & P2P (Unresolved)": "Cash & P2P (Unresolved)",
    "Groceries": "Groceries", "Subscriptions & Memberships": "Subscriptions & Memberships", "Taxes": "Taxes", "Income": "Income",
    "Charitable Giving & Gifts": "Charitable Giving & Gifts", TRANSFER: TRANSFER,
}


# Same words the app uses for CSV imports (app/finance.html RULES), so Plaid rows read as transfers too. Zelle and Venmo are
# left out on purpose: they pay people, and the person decides the category.
TRANSFER_RE = re.compile(r"\b(autopay|payment thank|payment - thank|online payment|mobile payment|e-?payment|crd epay|ach pmt|"
                         r"credit card payment|directpay|transfer)\b", re.I)


def load_rules():
    p = store.path("rules.csv")
    if not os.path.exists(p):
        p = os.path.join(HERE, "default_rules.csv")
    rules = []
    with open(p, newline="") as f:
        for row in csv.DictReader(f):
            pr = (row.get("Priority") or "").strip()
            if not pr or pr.startswith("#"):
                continue
            if not pr.isdigit():
                raise ValueError("rules.csv: Priority %r must be a whole number (row %r)" % (pr, row))
            rules.append((int(pr), row["MatchType"].strip(), row["Pattern"], row["Category"].strip()))
    rules.sort(key=lambda r: r[0])
    return rules


def _match(rule, merchant):
    _, kind, pat, _ = rule
    if kind == "exact":
        return merchant == pat
    if kind == "contains":
        return pat.lower() in merchant.lower()
    if kind == "regex":
        return re.search(pat, merchant, re.I) is not None
    raise ValueError("unknown MatchType %r" % kind)


def categorize(merchant, current, bank_category, rules):
    for r in rules:
        if _match(r, merchant):
            return r[3]
    detail = (bank_category or {}).get("detailed") or ""
    if current == "Charitable Giving & Gifts" and detail.startswith("GOVERNMENT_") and detail != "GOVERNMENT_AND_NON_PROFIT_DONATIONS":
        current = GOVERNMENT.get(detail, "Other")  # repairs rows an earlier version filed as giving
    if current in KNOWN and current != "Other":
        return KNOWN[current]
    if bank_category:
        got = PFC_DETAIL.get(bank_category.get("detailed")) or PFC_MAP.get(bank_category.get("primary"))
        if got:
            return got
    return TRANSFER if TRANSFER_RE.search(merchant) else "Other"


def apply(rows, rules=None):
    """Recategorize every ledger row in place; returns how many changed."""
    rules = rules if rules is not None else load_rules()
    changed = 0
    for t in rows:
        if t.get("pin"):  # a category set on this one row (not by a merchant rule) always wins
            t["category"] = t["pin"]
            continue
        new = categorize(t["merchant"], t.get("category"), t.get("bank_category"), rules)
        if new != t.get("category"):
            changed += 1
        t["category"] = new
    return changed


# ---- rules added from the app ----
class RuleError(ValueError):
    pass


def known_categories(rows=()):
    cats = set(KNOWN.values()) | {t.get("category") for t in rows if t.get("category")}
    cats.discard("Other")
    cats.discard(None)
    return cats


def _rule_rows(path):
    with open(path, newline="") as f:
        return list(csv.reader(f))


def add_rule(pattern, category, match="contains", rows=None, dry_run=False):
    """Teach the app a merchant. Adds one rule at the end of rules.csv (lowest priority, so every existing rule still wins
    and nothing already categorized moves), then recategorizes `rows` in place. Returns what the rule matches.
    dry_run only reports: nothing is written. If the household has no rules.csv yet, the built-in rules are copied first so
    they keep working."""
    pattern, category = str(pattern or "").strip(), str(category or "").strip()
    if match not in ("contains", "exact"):
        raise RuleError("match must be contains or exact")
    if match == "contains" and len(pattern) < 3:
        raise RuleError("a pattern needs at least 3 characters, or it would match too much")
    if not pattern or "\n" in pattern or "\r" in pattern:
        raise RuleError("enter the merchant text to match")
    rows = rows if rows is not None else []
    if category not in known_categories(rows):
        raise RuleError("pick one of the existing categories")
    rule = (0, match, pattern, category)
    hit = [t for t in rows if not t.get("superseded_by") and _match(rule, t.get("merchant", ""))]
    pinned = [t for t in hit if t.get("pin")]
    moves = {}
    for t in hit:
        if t.get("category") not in ("Other", category):
            moves[t["category"]] = moves.get(t["category"], 0) + 1   # rows a broad pattern would pull out of another category
    out = {"matches": len(hit), "pinned": len(pinned), "from_other": sum(1 for t in hit if t.get("category") == "Other"), "also_moves": moves}
    if dry_run:
        return out
    p = store.path("rules.csv")
    if not os.path.exists(p):
        with open(os.path.join(HERE, "default_rules.csv"), newline="") as src:
            store.write_text(p, src.read())
    existing = _rule_rows(p)
    prios = [int(r[0]) for r in existing[1:] if r and r[0].strip().isdigit()]
    for r in existing[1:]:
        if len(r) >= 4 and r[1].strip() == match and r[2] == pattern and r[3].strip() == category:
            out["already_had"] = True
            break
    else:
        existing.append([str((max(prios) if prios else 0) + 1), match, pattern, category, "Added in the app"])
        import io
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(existing)
        store.write_text(p, buf.getvalue())
    out["changed"] = apply(rows)
    return out
