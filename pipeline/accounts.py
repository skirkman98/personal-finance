"""Account labels (the "src" key) and display rules. Same naming the legacy pipeline used, so ids stay stable."""
import re

SRC_PREFIX = {"depository": "bank", "credit": "card", "investment": "invest", "loan": "loan"}
RETIREMENT_SUBTYPES = {
    "401k", "403b", "457b", "401a", "ira", "roth", "roth 401k", "sep ira", "simple ira", "rollover ira",
    "pension", "thrift savings plan", "hsa", "keogh", "sarsep",
}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def label(acct):
    name = acct.get("official_name") or acct.get("name")
    t = acct.get("type") or "other"
    return {"src": "%s:%s" % (SRC_PREFIX.get(t, t), name), "type": t, "subtype": acct.get("subtype")}


def build_accounts_map(plaid_accounts):
    """{account_id: {src, type, subtype}}. Accounts whose names collide inside one Item (Fidelity calls a 401k, a Roth and an
    IRA all "Investment") get their subtype appended so nothing collapses onto one src."""
    labels = [label(a) for a in plaid_accounts]
    counts = {}
    for l in labels:
        counts[l["src"]] = counts.get(l["src"], 0) + 1
    out = {}
    for a, l in zip(plaid_accounts, labels):
        if counts[l["src"]] > 1 and l["subtype"]:
            l = dict(l, src="%s (%s)" % (l["src"], l["subtype"]))
        out[a["account_id"]] = l
    return out


def account_src(accounts, account_id):
    e = accounts.get(account_id)
    if e is None:
        return "unknown:%s" % account_id
    return e["src"] if isinstance(e, dict) else e


def of_types(accounts, *types):
    return {k: a for k, a in accounts.items() if isinstance(a, dict) and a.get("type") in types}


def bucket_for(acct_type, subtype):
    if acct_type in ("credit", "loan"):
        return "liability"
    if acct_type == "depository":
        return "cash"
    if acct_type == "investment":
        return "retirement" if subtype in RETIREMENT_SUBTYPES else "investments"
    return "other"


KIND = {"cash": "cash", "retirement": "retirement", "investments": "investment", "liability": "credit"}
