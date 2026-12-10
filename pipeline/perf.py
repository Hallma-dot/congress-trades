"""Estimate how a copy of an investor's disclosed stock trades would have done, against the S&P 500.

Disclosures give a dollar range, not a size, so the copy buys the middle of each range at the
close on the trade date (or the next trading day) and sells on each reported sale: all of it for a
sale, the middle of the range for a partial sale. Exercised options count as buying the stock.
Option contracts themselves are not priced: their prices are not in free public data.
Sales of shares bought before the reports start cannot be copied and are skipped (counted).

Returns are time-weighted, so money moving in and out does not count as gain or loss.
Prices: daily adjusted closes (splits and dividends) from Yahoo Finance's chart endpoint.

Writes perf-<investor>.json next to trades.json:
  {"asOf", "bench": "SPY", "start": date, "days": [offsets from start], "copy": [index], "spy": [index], "valueNow": $,
   "holdings": [...], "buys": [...], "last": {ticker: [date, close]}, "notes": {...}}
  plus "sells": [...] (each sale against the S&P 500) when there is no copy to chart.
"""
import array, concurrent.futures, argparse, datetime as dt, json, os, re, sys, threading, time, urllib.error, urllib.request

UA = "investor-trade-tracker/1.0 (public disclosure research)"
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{}?period1={}&period2={}&interval=1d&events=div%2Csplits"
BENCH = "SPY"
# Tickers that changed or that Yahoo spells differently. "FB" now belongs to an unrelated fund.
RENAME = {"FB": "META", "BRK.B": "BRK-B", "BRK.A": "BRK-A", "BF.B": "BF-B", "BK": "BNY", "SQ": "XYZ", "MMC": "MRSH"}


SPLITS = {}   # Yahoo symbol -> [[date, shares after per share before], ...], filled by fetch()


def ysym(t):
    return RENAME.get(t, t.replace(".", "-"))


class Unavailable(Exception):
    """Prices could not be fetched (network trouble or throttling), as opposed to an unknown ticker."""


def last_session():
    """The latest trading day whose bar is final: today's counts once the session is over (16:15 New
    York time, after the closing prints); before that, the day before. Weekends and holidays have no bar."""
    try:
        from zoneinfo import ZoneInfo
        ny = dt.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        ny = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)
    return ny.date() if (ny.hour, ny.minute) >= (16, 15) else ny.date() - dt.timedelta(days=1)


def fetch(sym, start, log=print, strict=False):
    """{date: (close, adjclose)} of daily bars from start (YYYY-MM-DD) to the last finished session;
    {} if the ticker is unknown. strict: raise Unavailable instead of returning {} when the fetch fails."""
    p1 = int(dt.datetime.fromisoformat(start).replace(tzinfo=dt.timezone.utc).timestamp()) - 7 * 86400
    url = CHART.format(sym, p1, int(time.time()) + 86400)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
                res = json.load(r)["chart"]["result"][0]
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}
            if attempt == 3:
                log(f"prices {sym}: {e}")
                if strict:
                    raise Unavailable(f"{sym}: {e}")
                return {}
        except Exception as e:  # network trouble: try again, then give up on this ticker
            if attempt == 3:
                log(f"prices {sym}: {e}")
                if strict:
                    raise Unavailable(f"{sym}: {e}")
                return {}
        time.sleep(2 ** attempt)
    for ev in (res.get("events") or {}).get("splits", {}).values():
        if ev.get("numerator") and ev.get("denominator"):
            day = dt.datetime.fromtimestamp(ev["date"], dt.timezone.utc).date().isoformat()
            SPLITS.setdefault(sym, []).append([day, round(ev["numerator"] / ev["denominator"], 6)])
    ts = res.get("timestamp") or []
    q = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    a = (res.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or q
    off = res.get("meta", {}).get("gmtoffset", 0)
    final = last_session().isoformat()   # a bar for a session still under way is left out
    out = {}
    for t, c, ac in zip(ts, q, a):
        day = dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date().isoformat()
        if c and ac and day <= final:
            out[day] = (float(c), float(ac))
    return out


def fetch_start(start):
    """The first date a fetch from `start` covers (a week of lead-in, as fetch() asks for)."""
    return (dt.date.fromisoformat(start) - dt.timedelta(days=7)).isoformat()


class PriceCache:
    """Prices fetched once per run for every member: each symbol from the earliest date any member
    needs it, kept compactly, and handed to each member's estimate trimmed to that member's own range
    (so the result is the same as fetching for that member alone)."""

    def __init__(self, log=print, workers=6):
        self.log, self.workers, self.data, self.failed = log, workers, {}, set()
        self.days = {}   # one shared string per date

    def fill(self, wants):
        """wants: {symbol: earliest start}. Fetches them a few at a time."""
        def one(item):
            sym, start = item
            try:
                bars = fetch(sym, start, self.log, strict=True)
            except Unavailable:
                return sym, None
            finally:
                time.sleep(0.2)
            return sym, bars
        todo = sorted(w for w in wants.items() if w[0] not in self.data and w[0] not in self.failed)
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            for sym, bars in pool.map(one, todo):
                if bars is None:
                    self.failed.add(sym)
                    continue
                keys = sorted(bars)
                self.data[sym] = (tuple(self.days.setdefault(k, k) for k in keys),
                                  array.array("d", (bars[k][0] for k in keys)), array.array("d", (bars[k][1] for k in keys)))

    def __call__(self, sym, start, log=None):
        """The fetch() interface, served from the cache."""
        if sym not in self.data:
            if sym in self.failed:
                return {}
            self.fill({sym: start})
            if sym not in self.data:
                return {}
        days, close, adj = self.data[sym]
        lo = fetch_start(start)
        return {d: (close[i], adj[i]) for i, d in enumerate(days) if d >= lo}


def needs(trades, targets=None):
    """(start date, Yahoo symbols) that the estimate for these trades will fetch, or None."""
    moves = [t for t in trades if t.get("ticker") and t.get("instrument") == "stock" and t.get("source") != "13f"
             and t.get("action") in ("buy", "exercise", "sell", "donate") and mid(t)]
    buys_any = [t for t in trades if t.get("ticker") and t.get("action") in ("buy", "exercise")]
    targets = targets or []
    if not moves and not buys_any and not targets:
        return None
    start = min([t["txDate"] for t in moves] + [t["txDate"] for t in buys_any] + [d for d, _ in targets])
    syms = {ysym(t["ticker"]) for t in moves + buys_any} | {ysym(tk) for _, h in targets for tk in h} | {BENCH}
    return start, syms


def mid(t):
    lo, hi = t.get("amountLow"), t.get("amountHigh")
    if lo is None:
        return None
    return (lo + hi) / 2 if hi else lo


def build(trades, log=print, fetcher=fetch, targets=None):
    """The perf.json content for one investor's trades.
    targets: for 13F filers, [(quarter end, {ticker: dollars held})]: on that day the copy is set to
    hold exactly what the report lists (quarterly changes in `trades` are then not applied again)."""
    targets = sorted(targets or [], key=lambda x: x[0])
    moves = [t for t in trades if t.get("ticker") and t.get("instrument") == "stock" and t.get("source") != "13f"
             and t.get("action") in ("buy", "exercise", "sell", "donate") and mid(t)]
    moves.sort(key=lambda t: (t["txDate"], 0 if t["action"] in ("buy", "exercise") else 1))
    buys_any = [t for t in trades if t.get("ticker") and t.get("action") in ("buy", "exercise")]
    notes = {"copied": 0, "skippedSales": 0, "unpriced": [], "optionsLeftOut": sum(1 for t in trades if t.get("option") and t.get("action") != "exercise")}
    if not moves and not buys_any and not targets:
        return None
    start = min([t["txDate"] for t in moves] + [t["txDate"] for t in buys_any] + [d for d, _ in targets])
    px = {BENCH: fetcher(BENCH, start)}
    target_tickers = {tk for _, h in targets for tk in h}
    target_y = {ysym(tk) for tk in target_tickers}
    want = sorted({ysym(tk) for tk in {t["ticker"] for t in moves} | {t["ticker"] for t in buys_any} | target_tickers} - set(px))

    def one(sym):
        out = fetcher(sym, start)
        if fetcher is fetch:
            time.sleep(0.25)
        return sym, out
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:   # a few at a time, politely
        px.update(pool.map(one, want))
    days = sorted(px[BENCH])
    if not days:
        raise RuntimeError("no benchmark prices")

    def on_or_after(series, d):
        """The first bar on or after d, if it is within 10 days (else the ticker was not trading then)."""
        for day in days:
            if day >= d:
                if day in series:
                    return day, series[day]
                if (dt.date.fromisoformat(day) - dt.date.fromisoformat(d)).days > 10:
                    return None
        return None

    def usable(tk, d):
        s = px.get(ysym(tk)) or {}
        return bool(s) and on_or_after(s, d) is not None

    # Walk the trading days, applying trades at that day's close.
    shares, cost, proceeds, first_buy = {}, {}, {}, {}
    pending = list(moves)
    pending_t = list(targets)
    dates, copy, value, spy = [], [], [], []
    idx, prev_v, started = 100.0, 0.0, False
    last_adj = {}
    for day in days:
        flow = 0.0
        for s, series in px.items():
            if day in series:
                last_adj[s] = series[day][1]
        while pending_t and pending_t[0][0] <= day:   # set the copy to a 13F report's holdings
            q, want = pending_t.pop(0)
            wantY = {}
            for tk, v in want.items():
                wantY[ysym(tk)] = wantY.get(ysym(tk), 0) + v
            for sy in sorted(set(wantY) | {x for x in shares if shares[x] > 1e-9 and x in target_y}):
                if not usable(sy, q):
                    if wantY.get(sy) and sy not in notes["unpriced"]:
                        notes["unpriced"].append(sy)
                    continue
                p = last_adj.get(sy)
                if not p:
                    continue
                diff = wantY.get(sy, 0) - shares.get(sy, 0) * p
                if abs(diff) < 1:
                    continue
                if diff > 0:
                    shares[sy] = shares.get(sy, 0) + diff / p
                    cost[sy] = cost.get(sy, 0) + diff
                    first_buy.setdefault(sy, q)
                else:
                    shares[sy] += diff / p
                    proceeds[sy] = proceeds.get(sy, 0) - diff
                flow += diff
            notes["reports"] = notes.get("reports", 0) + 1
        while pending and pending[0]["txDate"] <= day:
            t = pending.pop(0)
            s = ysym(t["ticker"])
            if not usable(t["ticker"], t["txDate"]):
                if t["ticker"] not in notes["unpriced"]:
                    notes["unpriced"].append(t["ticker"])
                continue
            p = last_adj.get(s)
            if not p:
                continue
            m = mid(t)
            if t["action"] in ("buy", "exercise"):
                shares[s] = shares.get(s, 0) + m / p
                cost[s] = cost.get(s, 0) + m
                first_buy.setdefault(s, t["txDate"])
                flow += m
                notes["copied"] += 1
            else:
                held = shares.get(s, 0) * p
                if held <= 0.5:
                    notes["skippedSales"] += 1
                    continue
                out = held if t.get("txType") == "S" or t["action"] == "donate" else min(m, held)
                shares[s] -= out / p
                proceeds[s] = proceeds.get(s, 0) + out
                flow -= out
                notes["copied"] += 1
        v = sum(n * last_adj.get(s, 0) for s, n in shares.items())
        if prev_v > 0:
            idx *= (v - flow) / prev_v
        if v > 0 or started:
            started = True
            dates.append(day)
            copy.append(round(idx, 2))
            value.append(round(v))
            spy.append(px[BENCH][day][1])
        prev_v = v
    if spy:
        b0 = spy[0]
        spy = [round(100 * x / b0, 2) for x in spy]

    holdings = []
    for s in shares:
        now = shares[s] * last_adj.get(s, 0)
        gain = now + proceeds.get(s, 0) - cost[s]
        holdings.append({"ticker": s, "value": round(now), "cost": round(cost[s]), "proceeds": round(proceeds.get(s, 0)),
                         "gainPct": round(100 * gain / cost[s], 1) if cost[s] else None, "since": first_buy.get(s)})
    holdings.sort(key=lambda h: -h["value"])

    # Each purchase (options too, by their stock): how the stock moved since, against the S&P 500.
    buys = []
    for t in sorted(buys_any, key=lambda t: t["txDate"]):
        s = ysym(t["ticker"])
        series = px.get(s) or {}
        a = on_or_after(series, t["txDate"]) if series else None
        b = on_or_after(px[BENCH], t["txDate"])
        if not a or not b or not series:
            continue
        end = max(series)
        buys.append({"id": t.get("id"), "ticker": t["ticker"], "date": t["txDate"],
                     "stockPct": round(100 * (series[end][1] / a[1][1] - 1), 1),
                     "spyPct": round(100 * (px[BENCH][days[-1]][1] / b[1][1] - 1), 1),
                     "priceThen": round(a[1][0], 2), "through": end})
    # With no copy to chart (every sale was of shares held before the reports begin, and anything it
    # bought was sold again the same day), each sale is judged instead: how the stock did after it.
    sells = []
    for t in (moves if not dates else []):
        series = px.get(ysym(t["ticker"])) or {}
        a = on_or_after(series, t["txDate"]) if series and t["action"] == "sell" else None
        b = on_or_after(px[BENCH], t["txDate"])
        if not a or not b:
            continue
        if t.get("txDateFrom"):   # the trade date was unreadable and stands in as the report's date
            notes["undatedSales"] = notes.get("undatedSales", 0) + 1
            continue
        end = max(series)
        sells.append({"id": t.get("id"), "ticker": t["ticker"], "date": t["txDate"],
                      "stockPct": round(100 * (series[end][1] / a[1][1] - 1), 1),
                      "spyPct": round(100 * (px[BENCH][days[-1]][1] / b[1][1] - 1), 1), "through": end})
    last = {}
    for tk in {t["ticker"] for t in buys_any} | {t["ticker"] for t in moves} | target_tickers:
        series = px.get(ysym(tk)) or {}
        if series:
            d = max(series)
            last[tk] = [d, round(series[d][0], 2)]
    d0 = dt.date.fromisoformat(dates[0]) if dates else None
    lo = fetch_start(start)
    splits = {tk: sorted(x for x in SPLITS[ysym(tk)] if x[0] >= lo) for tk in last if SPLITS.get(ysym(tk))}
    splits = {tk: v for tk, v in splits.items() if v}
    return {"asOf": days[-1], "bench": BENCH, "start": dates[0] if dates else None, "splits": splits,
            "days": [(dt.date.fromisoformat(d) - d0).days for d in dates], "copy": copy, "spy": spy,
            "valueNow": value[-1] if value else 0,
            "holdings": holdings, "buys": buys, "last": last, "notes": notes} | ({"sells": sells} if sells else {})


def write_all(trades, data_dir, log=print, targets=None, timing_summary=None):
    """perf-<investor>.json for every investor with priced trades. A failure keeps the old file, and so
    does a fetch that failed for any symbol the investor needs (so a throttled run never writes a worse
    estimate). targets: {investor: [(quarter end, {ticker: dollars})]} for 13F filers.
    timing_summary: a dict to also write timing-<investor>.json (timing.py) from the same prices; it is
    filled with {investor: number of decisions judged, or {"error": ...}}."""
    import timing
    summary = {}
    targets = targets or {}
    by = {}
    for t in trades:
        if not t.get("supersededBy"):
            by.setdefault(t["investor"], []).append(t)
    who_all = sorted(set(by) | set(targets))
    need = {w: needs(by.get(w, []), targets.get(w)) for w in who_all}
    need_t = {w: timing.needs(by.get(w, [])) for w in who_all} if timing_summary is not None else {}
    wants = {}
    for n in list(need.values()) + list(need_t.values()):
        if n:
            for sym in n[1]:
                wants[sym] = min(wants.get(sym, n[0]), n[0])
    SPLITS.clear()
    cache = PriceCache(log)
    cache.fill(wants)
    for who in who_all:
        nt = need_t.get(who)
        if nt:   # the timing of each trade, from the same prices; a failed fetch keeps the old file
            missed = sorted(nt[1] & cache.failed)
            if missed:
                timing_summary[who] = {"error": f"prices could not be fetched for {len(missed)} tickers ({', '.join(missed[:5])}); kept the last timing"}
            else:
                try:
                    out = timing.build(by.get(who, []), fetcher=cache)
                except Exception as e:
                    log(f"timing {who}: {e}")
                    timing_summary[who] = {"error": str(e)}
                else:
                    path = os.path.join(data_dir, f"timing-{who}.json")
                    if out:
                        with open(path + ".tmp", "w") as f:
                            json.dump(out, f, separators=(",", ":"))
                        os.replace(path + ".tmp", path)
                        timing_summary[who] = len(out["decisions"])
                    elif os.path.exists(path):
                        os.remove(path)
        if need[who] and BENCH in cache.failed:
            summary[who] = {"error": "S&P 500 prices could not be fetched"}
            continue
        missed = sorted((need[who] or (None, set()))[1] & cache.failed)
        if missed:
            summary[who] = {"error": f"prices could not be fetched for {len(missed)} tickers ({', '.join(missed[:5])}); kept the last estimate"}
            continue
        try:
            out = build(by.get(who, []), log=log, fetcher=cache, targets=targets.get(who))
        except Exception as e:
            log(f"performance {who}: {e}")
            summary[who] = {"error": str(e)}
            continue
        path = os.path.join(data_dir, f"perf-{who}.json")
        if out:
            with open(path + ".tmp", "w") as f:
                json.dump(out, f, separators=(",", ":"))
            os.replace(path + ".tmp", path)
            n = out["notes"]
            summary[who] = {"days": len(out["days"]), "copied": n["copied"], "skippedSales": n["skippedSales"], "unpriced": n["unpriced"]}
        else:
            summary[who] = None
    return summary


def as_of(path):
    """The last price date of an estimate already written, or None (read from the top of the file)."""
    try:
        with open(path) as f:
            m = re.match(r'\{"asOf":"(\d{4}-\d{2}-\d{2})"', f.read(40))
        return m.group(1) if m else None
    except OSError:
        return None


def latest_bar(log=print):
    """The date of the S&P 500 fund's latest final daily bar, or None when it can't be fetched."""
    try:
        bars = fetch(BENCH, (dt.date.today() - dt.timedelta(days=14)).isoformat(), log, strict=True)
    except Unavailable:
        return None
    return max(bars) if bars else None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data-dir", default=os.path.join(os.path.dirname(__file__), "..", "site", "data"))
    a = ap.parse_args()
    trades = json.load(open(os.path.join(a.data_dir, "trades.json")))
    print(json.dumps({"perf": write_all(trades, a.data_dir, log=lambda m: print(m, file=sys.stderr))}))


if __name__ == "__main__":
    main()
