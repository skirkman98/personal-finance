"""Connect a bank (Plaid Link) and check connection health."""
import os

from datetime import datetime

from . import accounts as acc, plaid_api, store

# kind -> (required products, required-if-supported products). Only ask for what is used: on a paid plan each product
# bills monthly per Item.
KINDS = {"bank": (["transactions"], []), "card": (["transactions"], ["liabilities"]), "brokerage": (["investments"], [])}


def create_link_token(kind="bank", item_id=None, creds=None):
    """New link for a kind of account, or update mode (re-login) for an existing Item."""
    payload = {"client_name": "Personal Finance", "language": "en", "country_codes": ["US"],
               "user": {"client_user_id": "household"}}
    if item_id:
        item = next((i for _, i in store.institutions() if i.get("item_id") == item_id), None)
        if not item:
            raise plaid_api.PlaidError("UNKNOWN_ITEM", "no linked bank with that id")
        payload["access_token"] = item["access_token"]
        if acc.of_types(item["accounts"], "credit", "loan"):  # Re-login also grants card APRs and loan details
            payload["additional_consented_products"] = ["liabilities"]
    else:
        if kind not in KINDS:
            raise plaid_api.PlaidError("BAD_KIND", "kind must be one of %s" % sorted(KINDS))
        products, optional = KINDS[kind]
        payload["products"] = products
        if optional:
            payload["required_if_supported_products"] = optional
        if kind == "bank":  # one bank login often holds a card or a mortgage too
            payload["additional_consented_products"] = ["liabilities"]
        if "transactions" in products:
            payload["transactions"] = {"days_requested": 730}  # honored only at first link; institutions may cap it lower
    return plaid_api.call("/link/token/create", payload, creds)["link_token"]


def add_item(public_token, kind, institution_name, creds=None):
    """Exchange Link's public token and save the new Item. Returns a summary with no secrets."""
    ex = plaid_api.call("/item/public_token/exchange", {"public_token": public_token}, creds)
    token, item_id = ex["access_token"], ex["item_id"]
    plaid_accounts = plaid_api.call("/accounts/get", {"access_token": token}, creds)["accounts"]
    amap = acc.build_accounts_map(plaid_accounts)
    for a in plaid_accounts:  # last four digits, to tell accounts apart and to spot one account seen by two logins
        for key, value in (("mask", a.get("mask")), ("persistent_id", a.get("persistent_account_id"))):
            if value:
                amap[a["account_id"]][key] = value
    name = institution_name or item_id
    fp = store.path("institutions", acc.slug(name) + ".json")
    if os.path.exists(fp) and (store.read_json(fp) or {}).get("item_id") != item_id:
        fp = store.path("institutions", "%s-%s.json" % (acc.slug(name), item_id[:8]))  # two Items, one institution name
    store.write_json(fp, {"institution_name": name, "item_id": item_id, "access_token": token,
                          "kind": kind if kind in KINDS else "bank", "accounts": amap, "cursor": None,
                          "linked_at": datetime.now().isoformat(timespec="seconds")}, indent=2)
    return {"institution": name, "item_id": item_id, "accounts": len(amap),
            "types": sorted({a["type"] for a in amap.values()})}


def items_health(creds=None):
    """One row per linked bank: kind, accounts, billed products, consent expiry, and any error needing attention."""
    out = []
    for fp, item in store.institutions():
        row = {"institution": item["institution_name"], "item_id": item.get("item_id"), "kind": item.get("kind", "?"),
               "accounts": len(item["accounts"])}
        try:
            r = plaid_api.call("/item/get", {"access_token": item["access_token"]}, creds)["item"]
            row["billed"] = r.get("billed_products", [])
            row["consent_expires"] = (r.get("consent_expiration_time") or "")[:10] or None
            row["error"] = (r.get("error") or {}).get("error_code")
        except plaid_api.PlaidError as e:
            row["error"] = e.code
        out.append(row)
    return out


def local_items():
    """Same list with no network call and no tokens, for the status screen."""
    return [{"institution": i["institution_name"], "item_id": i.get("item_id"), "kind": i.get("kind", "?"),
             "accounts": len(i["accounts"])} for _, i in store.institutions()]
