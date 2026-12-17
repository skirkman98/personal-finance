"""Daily net-worth history by kind, built from balance snapshots, the ledger, imported balance series and typed-in balances.

A real snapshot is used as is. Days without one are filled, and marked estimated:
  - bank and card accounts: walk the ledger from the nearest snapshot (balance moves by that day's transactions)
  - investment and retirement accounts: straight line between the two neighbouring snapshots
  - before an account's first snapshot: an imported balance series (statements or a balance-change export), if one covers it
Cards and loans do not hold the full stretch back: before their own first data, a full row leaves their balance out and is
marked debts_partial.
Typed-in (manual) accounts hold their last typed balance, and the first one is held backward.
A typed-in account can also carry a dated series (typed_series: key, kind, points). Its value is the last point on or before
the day (zero before the first point), it counts in the earlier stretch too, and typed balances take over from their first day.

build_all() returns (full, partial). `full` starts on the first day EVERY account has data, so it never opens on a fake step.
`partial` is the earlier stretch where some accounts have no data: each row sums only what is known and lists the kinds that are
complete in "known", so a chart can show those (for example retirement) without presenting an understated total."""
from datetime import date, timedelta

from . import accounts as acc

KINDS = ("cash", "investment", "retirement", "illiquid", "credit", "loan")
DEBT_KINDS = ("credit", "loan")


def _d(s):
    return date.fromisoformat(s)


def _kind(r):
    return acc.kind_for(r["type"], r["subtype"])


def _ledger_backed(src, rows):
    return src.startswith(("bank:", "card:")) and any(r.get("source") == "plaid" for r in rows)


def _interp(points, day):
    """Straight line through (date, balance) points; None outside the first and last point."""
    if not points or day < points[0][0] or day > points[-1][0]:
        return None
    lo = max(p for p in points if p[0] <= day)
    hi = min(p for p in points if p[0] >= day)
    if lo[0] == hi[0]:
        return lo[1]
    f = (_d(day) - _d(lo[0])).days / (_d(hi[0]) - _d(lo[0])).days
    return lo[1] + (hi[1] - lo[1]) * f


def build_all(snapshots, ledger_rows, manual_history=(), imported=(), typed_series=()):
    by_src = {}
    for r in snapshots:
        by_src.setdefault(r["src"], {})[r["date"]] = r  # last row per day wins
    if not by_src:
        return [], []
    rows_by_src = {}
    for t in ledger_rows:
        rows_by_src.setdefault(t["account"], []).append(t)

    groups = []  # imported series whose accounts all appear in the snapshots
    for g in imported or ():
        pts = sorted((p["date"], float(p["balance"])) for p in g.get("points", []))
        if pts and g.get("srcs") and all(s in by_src for s in g["srcs"]):
            groups.append({"srcs": list(g["srcs"]), "points": pts, "until": g.get("until")})
    in_group = {s: g for g in groups for s in g["srcs"]}

    plan = {}
    for src, days in by_src.items():
        first = min(days)
        backed = _ledger_backed(src, rows_by_src.get(src, []))
        avail = first
        if backed:  # the ledger can carry this account back to its first Plaid row
            avail = min(first, min(t["date"] for t in rows_by_src[src] if t.get("source") == "plaid"))
        plan[src] = {"days": days, "kind": _kind(days[first]), "backed": backed, "first": first, "avail": avail,
                     "sign": -1.0 if days[first]["type"] in ("credit", "loan") else 1.0}
    for g in groups:  # a group is available from its first imported point (an account that did not exist yet starts at 0)
        g["kind"] = plan[g["srcs"][0]]["kind"]
        g["real_from"] = max(plan[s]["first"] for s in g["srcs"])
        if g.get("until"):  # the series gives way earlier, where the account's own transactions begin
            g["real_from"] = min(g["real_from"], g["until"])
    for src, p in plan.items():
        g = in_group.get(src)
        if g:
            p["avail"] = min(p["avail"], g["points"][0][0])
    avail_all = [p["avail"] for p in plan.values()]
    asset_avail = [p["avail"] for p in plan.values() if p["kind"] not in DEBT_KINDS] or avail_all
    full_start, first_any = _d(max(asset_avail)), _d(min(avail_all))   # cards and loans that start later do not hold the full stretch back
    end_d = _d(max(max(p["days"]) for p in plan.values()))
    if full_start > end_d:
        return [], []

    span = (end_d - first_any).days + 1
    cum = {}
    for src, p in plan.items():
        if not p["backed"]:
            continue
        move = {}
        for t in rows_by_src[src]:
            move[t["date"]] = move.get(t["date"], 0.0) + t["amount"]
        running, series = 0.0, []
        for i in range(-400, span):  # movement before the window is included so an earlier snapshot still anchors correctly
            running += move.get((first_any + timedelta(days=i)).isoformat(), 0.0)
            series.append(running)
        cum[src] = lambda day, s=series: s[(_d(day) - first_any).days + 400]

    series = {}
    for t in typed_series or ():
        pts = sorted((p["date"], float(p["balance"])) for p in t.get("points", []))
        if t.get("key") and pts:
            series[t["key"]] = {"kind": t.get("kind") if t.get("kind") in KINDS else "investment", "points": pts}

    manual = {}
    for m in manual_history:
        manual.setdefault(m["key"], []).append(m)
    for k in manual:
        manual[k].sort(key=lambda m: m["date"])

    def value(src, day):
        p = plan[src]
        days = p["days"]
        if day in days:
            return days[day]["current"] or 0.0, False
        later = min((d for d in days if d > day), default=None)
        earlier = max((d for d in days if d < day), default=None)
        if p["backed"]:
            if later is not None:  # B(d) = B(n) + sign * movement in (d, n]
                return (days[later]["current"] or 0.0) + p["sign"] * (cum[src](later) - cum[src](day)), True
            if earlier is not None:
                return (days[earlier]["current"] or 0.0) - p["sign"] * (cum[src](day) - cum[src](earlier)), True
            return None, True
        if earlier is not None and later is not None:
            a, b = days[earlier]["current"] or 0.0, days[later]["current"] or 0.0
            return a + (b - a) * ((_d(day) - _d(earlier)).days / (_d(later) - _d(earlier)).days), True
        if earlier is not None or later is not None:
            return days[earlier or later]["current"] or 0.0, True
        return None, True

    full, partial = [], []
    for i in range(span):
        day = (first_any + timedelta(days=i)).isoformat()
        row, est, missing, debt_gap = {k: 0.0 for k in KINDS}, False, set(), False
        done = set()
        for g in groups:
            if day < g["real_from"]:  # before every account in the group has a real snapshot: use the imported series
                v = _interp(g["points"], day)
                done.update(g["srcs"])
                if v is None:
                    missing.add(g["kind"])
                else:
                    row[g["kind"]] += abs(v)
                    est = True
        for src, p in plan.items():
            if src in done:
                continue
            late_debt = p["kind"] in DEBT_KINDS and _d(day) >= full_start   # a card with no history yet: its balance is left out, and the row says so
            if day < p["avail"]:
                if late_debt:
                    debt_gap = True
                else:
                    missing.add(p["kind"])
                continue
            v, e = value(src, day)
            if v is None:
                if late_debt:
                    debt_gap = True
                else:
                    missing.add(p["kind"])
                continue
            est = est or e
            row[p["kind"]] += abs(v)
        for key, snaps in manual.items():
            ser = series.get(key)
            if _d(day) < full_start and not ser:  # typed balances are not guessed into the partial stretch
                continue
            cur = None
            for m in snaps:
                if m["date"] <= day:
                    cur = m
            if cur is None and ser:  # before the first typed balance: the dated series, zero before its first point
                v = 0.0
                for d, b in ser["points"]:
                    if d <= day:
                        v = b
                row[ser["kind"]] += abs(v)
                continue
            cur = cur or snaps[0]
            row[cur["kind"] if cur["kind"] in KINDS else "investment"] += abs(cur["balance"])
        rec = dict({"date": day}, **{k: round(v, 2) for k, v in row.items()})
        if _d(day) >= full_start and not missing:
            if est:
                rec["estimated"] = True
            if debt_gap:
                rec["debts_partial"] = True
            full.append(rec)
        elif _d(day) < full_start:
            all_kinds = {p["kind"] for p in plan.values()}
            all_kinds |= {series[k]["kind"] for k in manual if k in series}  # a dated series is complete on every day
            rec["known"] = sorted(k for k in all_kinds if k not in missing)
            rec["estimated"] = True
            if rec["known"]:
                partial.append(rec)
    return full, partial


def build(snapshots, ledger_rows, manual_history=(), imported=(), typed_series=()):
    return build_all(snapshots, ledger_rows, manual_history, imported, typed_series)[0]
