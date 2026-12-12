"""Account labels (the "src" key) and display rules."""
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


WORDS = {"IRA": "IRA", "CKG": "Checking", "SAV": "Savings", "401K": "401(k)", "403B": "403(b)", "HSA": "HSA", "UTMA": "UTMA",
         "UGMA": "UGMA", "CD": "CD", "SEP": "SEP"}


def pretty(src):
    """A readable name from a src. Banks that send codes (ROLLOVER_IRA, JOINT_TENANTS_WROS) are cleaned up; names that
    already read like names are left as they are."""
    name = src.split(":", 1)[1].split(" \u00b7\u00b7")[0]  # the suffix that keeps two logins apart is not for reading
    m = re.match(r"^(.*?)(?: \(([a-z0-9 ]+)\))?$", name)
    base, kind = m.group(1), m.group(2) or ""
    if not ("_" in base or (base == base.upper() and re.search("[A-Z]", base))):
        return name
    words = [w for w in base.replace("_", " ").split() if w.upper() not in ("WROS", "TENANTS", "JTWROS")]
    text = " ".join(WORDS.get(w.upper(), w.capitalize()) for w in words) or name
    if kind == "529":
        return "529 Plan"
    if text in ("Joint", "Individual"):
        text += " Brokerage"
    return text


def display_names(rows, custom):
    """{src: name to show} for [(src, institution, last four digits or None)]. A person's own name for an account wins.
    Accounts that would read the same at one institution get their last four digits."""
    auto = {src: pretty(src) for src, _, _ in rows}
    seen = {}
    for src, inst, _ in rows:
        if src not in custom:
            seen.setdefault((inst, auto[src]), []).append(src)
    out = {src: custom.get(src, auto[src]) for src, _, _ in rows}
    mask = {src: m for src, _, m in rows}
    for srcs in seen.values():
        if len(srcs) > 1:
            for n, src in enumerate(sorted(srcs), 1):
                out[src] = "%s \u00b7\u00b7%s" % (auto[src], mask[src]) if mask[src] else "%s (%d)" % (auto[src], n)
    return out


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


def kind_for(acct_type, subtype):
    """The app's account kind. A mortgage or other loan is a loan, not a credit card."""
    if acct_type == "loan":
        return "loan"
    return KIND.get(bucket_for(acct_type, subtype), "investment")
