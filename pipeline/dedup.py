"""One real account, counted once.

Two kinds of overlap:
  - two logins that both see one account (a joint account, or shared access): same institution, type, last four digits
    and balance. Plaid's own persistent id settles it when the bank provides one.
  - a typed-in (or file-imported) account that was later connected through Plaid.

Sure matches are left out of the totals automatically; likely ones are only suggested. Nothing is deleted, and every choice
can be reversed. Choices live in config.json: {"dedup": {"<pair id>": true (same account) | false (two accounts)}}.
"""
import re
from datetime import date

from . import accounts as acc, store

GENERIC = {"bank", "the", "of", "financial", "credit", "union", "card", "account", "investments", "investment"}
GROUP = {"cash": "cash", "investment": "invest", "retirement": "invest", "credit": "debt", "loan": "debt"}


def unique_labels(items, ledger_rows=()):
    """Give every Plaid account its own src. `items` is [(path, item)]. The first-linked login keeps its names;
    a later one gets the last four digits (or part of its item id) added. Returns (paths changed, ledger rows renamed)."""
    taken, changed, renamed = set(), [], 0
    for fp, item in sorted(items, key=lambda x: (x[1].get("linked_at", ""), len(x[0]), x[0])):
        mine, moves = set(), {}
        for meta in item["accounts"].values():
            src = meta["src"]
            if src in taken or src in mine:  # across logins, or two same-named accounts under one
                new = "%s ··%s" % (src, meta.get("mask") or item.get("item_id", "")[:4])
                n = 2
                while new in taken or new in mine:
                    new = "%s ··%s-%d" % (src, meta.get("mask") or item.get("item_id", "")[:4], n)
                    n += 1
                meta["src"] = new
                if src not in mine:  # within one login the ledger rows cannot be told apart, so they stay put
                    moves[src] = new
            mine.add(meta["src"])
        taken |= mine
        if moves:
            changed.append(fp)
            for r in ledger_rows:
                if r.get("item") == item.get("item_id") and r.get("account") in moves:
                    r["account"] = moves[r["account"]]
                    renamed += 1
    return changed, renamed


def _words(*texts):
    return set(re.findall(r"[a-z0-9]+", " ".join(t or "" for t in texts).lower())) - GENERIC


def _close(a, b, pct):
    return abs(a - b) <= max(1.0, pct * max(abs(a), abs(b)))


def _days(a, b):
    try:
        return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)
    except (TypeError, ValueError):
        return 0


def compatible(a_kind, b_kind):
    return GROUP.get(a_kind) == GROUP.get(b_kind)


def find(plaid, manual, choices):
    """plaid: the latest row of every Plaid account [{src, item, date, institution, name, type, subtype, mask, pid, kind,
    balance}], first-linked first. manual: [{id, name, institution, kind, balance}]. Returns pairs
    {id, drop, keep, type: "login"|"typed", sure, same}; `same` True means drop is left out of the totals.

    A match that was once made (saved in `choices`) stands whatever the balances do later; only the person undoes it."""
    pairs, gone, claimed = [], set(), set()
    by_src = {p["src"]: p for p in plaid}
    by_id = {m["id"]: m for m in manual}

    def add(kind, drop_row, keep_row, sure, same, decided):
        drop = drop_row.get("src") if kind == "login" else drop_row["id"]
        pairs.append({"id": "%s>%s" % (drop, keep_row["src"]), "type": kind, "drop": drop, "keep": keep_row["src"],
                      "sure": sure, "same": same, "decided": decided, "drop_name": drop_row["name"],
                      "keep_name": keep_row["name"], "institution": keep_row["institution"],
                      "drop_balance": drop_row["balance"], "keep_balance": keep_row["balance"]})
        if same:
            gone.add(drop)
            if kind == "typed":
                claimed.add(keep_row["src"])

    saved = [pid.partition(">")[::2] for pid, same in choices.items() if same]
    for drop, keep in sorted(saved, key=lambda x: x[0] in by_id):  # logins first, so a typed match can follow them
        a, k = by_src.get(drop) or by_id.get(drop), by_src.get(keep)
        for _ in range(len(pairs)):  # the kept account may itself be a second copy
            moved = next((by_src[p["keep"]] for p in pairs if k and p["drop"] == k["src"]), None)
            k = moved or k
        if a and k and drop not in gone and a is not k and k["src"] not in gone and compatible(a["kind"], k["kind"]):
            add("login" if drop in by_src else "typed", a, k, False, True, True)

    for i, b in enumerate(plaid):
        if b["src"] in gone:
            continue
        found = []
        for a in plaid[:i]:
            if a["item"] == b["item"] or a["src"] in gone or a["type"] != b["type"] or a["subtype"] != b["subtype"]:
                continue
            persistent = bool(a.get("pid")) and a.get("pid") == b.get("pid")
            same_bank = a["institution"] == b["institution"]
            masked = bool(a.get("mask")) and a.get("mask") == b.get("mask") and same_bank
            stale = a.get("date") != b.get("date")  # one login stopped reporting, so its last balance is old
            # a bank connected again: same bank and account name, the old one silent, and nothing to tell them apart
            replaced = (stale and same_bank and (b.get("linked") or "") > (a.get("date") or "")
                        and _close(a["balance"], b["balance"], 0.15) and a["src"].split(" \u00b7\u00b7")[0] == b["src"].split(" \u00b7\u00b7")[0]
                        and (not a.get("mask") or not b.get("mask") or a["mask"] == b["mask"]))
            if not (persistent or masked or replaced) or choices.get("%s>%s" % (b["src"], a["src"])) is True:
                continue
            sure = persistent or replaced or _close(a["balance"], b["balance"], 0.05 if stale else 0.005)
            # one missed refresh is not proof: a match resting only on silence is saved after two weeks of it
            hold = replaced and not (persistent or masked) and _days(a.get("date"), b.get("date")) < 14
            found.append((not sure, a, hold))
        if found:
            unsure, a, hold = min(found, key=lambda f: f[0])
            pid = "%s>%s" % (b["src"], a["src"])
            add("login", b, a, not unsure, choices.get(pid, not unsure), pid in choices)
            pairs[-1]["hold"] = hold

    options = {}
    for m in manual:
        if m["id"] in gone:
            continue
        found = []
        for p in plaid:
            if p["src"] in gone or p["src"] in claimed or not compatible(m["kind"], p["kind"]):
                continue
            last4 = bool(p.get("mask")) and p["mask"] in _words(m["name"])
            if not _words(m["institution"], m["name"]) & _words(p["institution"]):
                continue
            if last4 or (m["balance"] and _close(m["balance"], p["balance"], 0.05)):
                found.append((not last4, abs(m["balance"] - p["balance"]), p, last4 or _close(m["balance"], p["balance"], 0.01)))
        if found:
            options[m["id"]] = sorted(found, key=lambda f: f[:2])
    for m in sorted((m for m in manual if m["id"] in options), key=lambda m: options[m["id"]][0][:2]):
        free = [f for f in options[m["id"]] if f[2]["src"] not in claimed
                and choices.get("%s>%s" % (m["id"], f[2]["src"])) is not False]
        refused = [f for f in options[m["id"]] if choices.get("%s>%s" % (m["id"], f[2]["src"])) is False]
        if free:
            p, sure = free[0][2], free[0][3] and len(free) == 1
            add("typed", m, p, sure, sure, False)
        elif refused:
            add("typed", m, refused[0][2], False, False, True)
    return pairs


def remember(pairs):
    """Save every match now in force, so later market moves or an edited balance cannot undo it."""
    cfg = store.config()
    choices = dict(cfg.get("dedup") or {})
    new = [p["id"] for p in pairs if p["same"] and p["id"] not in choices and not p.get("hold")]
    if new:
        cfg["dedup"] = dict(choices, **{pid: True for pid in new})
        store.write_json(store.path("config.json"), cfg, indent=1)


def choose(choices, pid, same, typed_ids):
    """The choices after a person says "same account" (or "two accounts"). Saying same replaces any other match of either."""
    drop, _, keep = pid.partition(">")
    out = dict(choices)
    if same:
        for other, value in choices.items():
            d, _, k = other.partition(">")
            if value and other != pid and (d == drop or (k == keep and d in typed_ids and drop in typed_ids) or (d, k) == (keep, drop)):
                out[other] = False
    out[pid] = same
    return out


def fold(history, pairs):
    """History with each second login folded into the account it copies: its row is dropped on days the first login also
    reported, and stands in for it on days it did not."""
    twins = {p["drop"]: p["keep"] for p in pairs if p["same"] and p["type"] == "login"}
    have = {(r["date"], r["src"]) for r in history}
    out = []
    for r in history:
        keep = twins.get(r["src"])
        if keep is None:
            out.append(r)
        elif (r["date"], keep) not in have:
            have.add((r["date"], keep))
            out.append(dict(r, src=keep))
    return out


def reporting(history, keep_always=()):
    """The rows that make up today's accounts: everything on the latest day, plus the last row of any account that stands in
    for a typed-in one, so it cannot vanish from the totals when its login stops reporting."""
    latest = max((r["date"] for r in history), default=None)
    rows = [r for r in history if r["date"] == latest]
    missing = set(keep_always) - {r["src"] for r in rows}
    last = {}
    for r in history:
        if r["src"] in missing and (r["src"] not in last or r["date"] >= last[r["src"]]["date"]):
            last[r["src"]] = r
    return rows + list(last.values())


def current(history, manual):
    """Inputs for find() from the saved data: the latest balance of each Plaid account, and the typed-in accounts."""
    cfg = store.config()
    names, inst_names = cfg.get("account_names", {}), cfg.get("institution_names", {})
    meta = {}
    for n, (_, item) in enumerate(sorted(store.institutions(), key=lambda x: (x[1].get("linked_at", ""), len(x[0]), x[0]))):
        for m in item["accounts"].values():
            meta[m["src"]] = dict(m, item=item.get("item_id"), order=n, linked=str(item.get("linked_at") or "")[:10])
    latest = {}
    for r in history:
        if r["src"] not in latest or r["date"] >= latest[r["src"]]["date"]:
            latest[r["src"]] = r
    plaid = []
    for r in latest.values():
        m = meta.get(r["src"], {})
        plaid.append({"src": r["src"], "date": r["date"], "item": m.get("item"), "linked": m.get("linked"), "order": m.get("order", 10 ** 6), "mask": m.get("mask"),
                      "pid": m.get("persistent_id"), "type": r["type"], "subtype": r["subtype"],
                      "institution": inst_names.get(r["institution"], r["institution"]),
                      "kind": acc.kind_for(r["type"], r["subtype"]),
                      "balance": round(abs(r["current"] or 0.0), 2)})
    plaid.sort(key=lambda p: p["order"])
    shown = acc.display_names([(p["src"], p["institution"], p["mask"]) for p in plaid], names)
    for p in plaid:
        p["name"] = shown[p["src"]]
    typed = [{"id": m.get("id") or acc.slug(m["name"] + "-" + m["institution"]), "name": m["name"],
              "institution": m["institution"], "kind": m.get("kind", "investment"), "balance": round(float(m["balance"]), 2)}
             for m in manual]
    return plaid, typed, cfg.get("dedup") or {}
