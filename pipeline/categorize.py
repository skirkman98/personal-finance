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
    "GOVERNMENT_AND_NON_PROFIT": "Charitable Giving & Gifts", "INCOME": "Income",
}
PFC_DETAIL = {"FOOD_AND_DRINK_GROCERIES": "Groceries", "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "Shopping & Merchandise"}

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
