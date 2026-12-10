"""How well timed each member's trades were: what the stock did before and after each purchase and sale,
against the S&P 500.

A purchase was well timed if the stock then beat the S&P 500; a sale, if the stock then fell behind it
(the loss avoided). Option trades count by their stock: buying calls or selling puts is a bet that it
rises, buying puts or selling calls that it falls. Exercising options, gifts, exchanges and trades in
S&P 500 index funds (which can't beat themselves) are left out.

Trades in the same stock, on the same day, in the same direction are one decision, so a sale split
into ten lots counts once. Each decision is measured two ways:
  - from the trade: the close on the trade date (or the next trading day), which shows foresight;
  - from the report: the close on the first trading day after it was filed, which shows what someone
    following the reports could have got.

Excess return = the stock's return minus the S&P 500's over the same days, both with dividends
(Yahoo Finance adjusted closes, through perf.PriceCache). Trading days are the S&P 500 fund's.

Writes timing-<investor>.json:
  {"v", "asOf", "path": [trading-day offsets], "win": [windows], "decisions": [
     {"t": ticker, "d": trade date, "s": 1 (expects a rise) or -1, "k": stock|call|put, "n": trades, "a": [low, high],
      "id": first trade's id, "c": close on the trade date, as quoted that day (before later splits), "p": [excess % at each path offset, null
      until it has passed] or null when the trade date is unknown, "z": [stock %, S&P 500 %] from the trade to asOf,
      "f": first trading day after the report, "q": [excess % at each window from the report]}],
   "last": {ticker: [date, close]}, "notes": {...}}
"""
import bisect, datetime as dt, json, math

import perf

VERSION = 1
PATH = [-63, -21, -5, 5, 21, 42, 63, 126, 189, 252]   # trading days from the trade (0, the trade day, is 0 by definition)
WIN = [5, 21, 63, 126, 252]                            # the windows summarized: 1 week, 1, 3, 6 and 12 months
INDEX_FUNDS = {"SPY", "VOO", "IVV", "SPLG", "SPYM"}
STALE = 10      # a price may be this many trading days old (a halt); older, the stock had stopped trading
LEAD = 100      # calendar days of prices fetched before the first trade (63 trading days and more)
# One-sided 95% multipliers (Student's t) by degrees of freedom: the number of distinct days less one.
# With few days the plain 1.645 would overstate the confidence; for each df the nearest table entry at
# or below it is used, which errs on the careful side.
T95 = [(1, 6.314), (2, 2.920), (3, 2.353), (4, 2.132), (5, 2.015), (6, 1.943), (7, 1.895), (8, 1.860), (9, 1.833),
       (10, 1.812), (12, 1.782), (15, 1.753), (20, 1.725), (25, 1.708), (30, 1.697), (40, 1.684), (60, 1.671),
       (120, 1.658), (1000, 1.645)]


def t95(df):
    return [t for d, t in T95 if d <= df][-1]


def direction(t):
    """(+1 or -1, kind) for a trade that bets on the stock's direction, else None."""
    tk, a = t.get("ticker"), t.get("action")
    if not tk or t.get("source") == "13f" or t.get("supersededBy") or perf.ysym(tk) in INDEX_FUNDS:
        return None
    o = t.get("option")
    kind = (o or {}).get("kind") or (t.get("instrument") if t.get("instrument") in ("call", "put") else None)
    if o or t.get("instrument") in ("call", "put", "option"):
        if a == "exercise" or kind not in ("call", "put"):
            return None
        s = 1 if a == "buy" else -1 if a == "sell" else 0
        return (s if kind == "call" else -s, kind) if s else None
    if a == "buy":
        return 1, "stock"
    if a == "sell":
        return -1, "stock"
    return None


def decisions(trades):
    """One entry per (stock, trade date, direction), oldest first."""
    groups = {}
    for t in sorted(trades, key=lambda t: (t.get("txDate") or "", t.get("id") or "")):
        d = direction(t)
        if not d or not t.get("txDate"):
            continue
        key = (perf.ysym(t["ticker"]), t["txDate"], d[0])
        g = groups.get(key)
        if not g:
            g = groups[key] = {"t": t["ticker"], "d": t["txDate"], "s": d[0], "k": d[1], "n": 0, "a": [0, 0],
                               "id": t.get("id"), "filed": t.get("filed"), "undated": bool(t.get("txDateFrom"))}
        g["n"] += 1
        lo, hi = t.get("amountLow") or 0, t.get("amountHigh") or t.get("amountLow") or 0
        g["a"][0] += lo
        g["a"][1] += hi
        if t.get("filed") and (not g["filed"] or t["filed"] < g["filed"]):
            g["filed"] = t["filed"]
        if g["k"] != d[1] and d[1] != "stock":
            g["k"] = d[1]
    return list(groups.values())


def needs(trades):
    """(start date, Yahoo symbols) this member's timing needs, or None."""
    D = decisions(trades)
    if not D:
        return None
    start = (dt.date.fromisoformat(min(x["d"] for x in D)) - dt.timedelta(days=LEAD)).isoformat()
    return start, {perf.ysym(x["t"]) for x in D} | {perf.BENCH}


def split_factor(sym, after):
    """Shares now per share held on `after`: the product of the stock's splits since that day."""
    f = 1.0
    for day, r in perf.SPLITS.get(sym, []):
        if day > after:
            f *= r
    return f


def build(trades, fetcher):
    """The timing-<investor>.json content, or None when there is nothing to judge."""
    D = decisions(trades)
    if not D:
        return None
    start = (dt.date.fromisoformat(min(x["d"] for x in D)) - dt.timedelta(days=LEAD)).isoformat()
    bench = fetcher(perf.BENCH, start)
    days = sorted(bench)
    if len(days) < 2:
        raise RuntimeError("no benchmark prices")
    spy = [bench[d][1] for d in days]
    n = len(days)
    series = {}

    def aligned(sym):
        """Per trading day: the latest close and adjusted close on or before it, and that bar's index."""
        if sym not in series:
            px = fetcher(sym, start) or {}
            close, adj, last = [None] * n, [None] * n, [-1] * n
            c = a = None
            j = -1
            for i, day in enumerate(days):
                if day in px:
                    c, a = px[day]
                    j = i
                close[i], adj[i], last[i] = c, a, j
            series[sym] = (close, adj, last, bool(px))
        return series[sym]

    def start_at(sym, day, after=False):
        """Index of the first trading day on or after `day` (after it, with after=True) on which the stock
        traded, if within 10 calendar days; else None."""
        i = bisect.bisect_right(days, day) if after else bisect.bisect_left(days, day)
        close, adj, last, _ = aligned(sym)
        while i < n and last[i] != i:
            i += 1
        if i >= n or (dt.date.fromisoformat(days[i]) - dt.date.fromisoformat(day)).days > 10 + (1 if after else 0):
            return None
        return i

    def excess(sym, i0, k):
        """Stock minus S&P 500 return, in %, from trading day i0 to i0 + k; None if not yet or not traded."""
        close, adj, last, _ = aligned(sym)
        i = i0 + k
        if i < 0 or i >= n or last[i] < 0 or i - last[i] > STALE:
            return None
        return round(100 * ((adj[i] / adj[i0] - 1) - (spy[i] / spy[i0] - 1)), 1)

    out, unpriced, undated = [], set(), 0
    last_close = {}
    for x in D:
        sym = perf.ysym(x["t"])
        close, adj, last, known = aligned(sym)
        if not known:
            unpriced.add(x["t"])
            continue
        rec = {k: x[k] for k in ("t", "d", "s", "k", "n", "a", "id")}
        i0 = None if x["undated"] else start_at(sym, x["d"])
        if x["undated"]:
            undated += 1
        if i0 is not None:
            rec["c"] = round(close[i0] * split_factor(sym, days[i0]), 2)   # Yahoo's closes allow for later splits: undo that
            rec["p"] = [excess(sym, i0, k) for k in PATH]
            j = last[n - 1]
            if j >= 0 and n - 1 - j <= STALE:
                rec["z"] = [round(100 * (adj[j] / adj[i0] - 1), 1), round(100 * (spy[j] / spy[i0] - 1), 1)]
        else:
            rec["p"] = None
        f0 = start_at(sym, x["filed"], after=True) if x.get("filed") else None
        if f0 is not None:
            rec["f"] = days[f0]
            rec["q"] = [excess(sym, f0, k) for k in WIN]
        if rec["p"] is None and f0 is None:
            unpriced.add(x["t"])
            continue
        if last[n - 1] >= 0:
            last_close[x["t"]] = [days[last[n - 1]], round(close[n - 1], 2)]
        out.append(rec)
    if not out:
        return None
    return {"v": VERSION, "asOf": days[-1], "path": PATH, "win": WIN, "decisions": out, "last": last_close,
            "notes": {"unpriced": sorted(unpriced), "undated": undated}}


def load(path):
    """A timing file's content, or None."""
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def current(path):
    """True if the timing file exists and was written by this version of timing.py."""
    try:
        with open(path) as f:
            return f.read(12) == '{"v":%d,' % VERSION
    except OSError:
        return False


def stats(decs, w, basis="trade", since=None, side=None):
    """Summary of the decisions whose window w (trading days, one of WIN) has passed:
    n, days (distinct start days), edge (mean excess in the expected direction, %), lo (one-sided 95% lower
    bound of the edge), hit (% of decisions that went the expected way). Start days are clusters: trades made
    together move together, so the uncertainty is worked out by day, not by trade (a cluster-robust standard
    error, with Student's t for the number of days)."""
    k = PATH.index(w) if basis == "trade" else WIN.index(w)
    vals = []
    for x in decs:
        if (since and x["d"] < since) or (side and x["s"] != side):
            continue
        arr = x.get("p") if basis == "trade" else x.get("q")
        v = arr[k] if arr else None
        if v is None:
            continue
        vals.append((x["s"] * v, x["d"] if basis == "trade" else x["f"]))
    if not vals:
        return None
    m = sum(v for v, _ in vals) / len(vals)
    by = {}
    for v, c in vals:
        by[c] = by.get(c, 0.0) + (v - m)
    g = len(by)
    out = {"n": len(vals), "days": g, "edge": round(m, 1), "hit": round(100 * sum(1 for v, _ in vals if v > 0) / len(vals))}
    if g >= 2:
        se = math.sqrt(sum(s * s for s in by.values()) * g / (g - 1)) / len(vals)
        out["lo"] = round(m - t95(g - 1) * se, 1)
    return out


def summary(t, since=None):
    """The member's figures for the All members list: {basis: {window: [n, edge, lo, hit, days]}}."""
    out = {"since": since, "decisions": sum(1 for x in t["decisions"] if not since or x["d"] >= since)}
    for basis in ("trade", "report"):
        row = {}
        for w in WIN:
            s = stats(t["decisions"], w, basis, since)
            if s:
                row[str(w)] = [s["n"], s["edge"], s.get("lo"), s["hit"], s["days"]]
        out[basis] = row
    return out
