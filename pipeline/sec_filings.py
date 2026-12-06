"""Trades of fund managers and large holders from SEC EDGAR: 13F holdings reports and Form 4.

sec_13f  Quarterly 13F-HR holdings reports (due 45 days after each quarter). Each report is a
         snapshot; the change from one quarter to the next is listed as that quarter's buying
         or selling, valued at the quarter-end price the report gives. Share counts are put on
         the same footing across stock splits first. Amendments that add holdings
         (kept confidential at first) are merged into their quarter.
form4    Form 4 reports of the manager's own purchases and sales as a 10% owner or insider
         (due within two business days), with exact dates, share counts and prices.

Needs SEC_CONTACT (see sec.py). Network: www.sec.gov and data.sec.gov.
"""
import datetime as dt, html, json, re, xml.etree.ElementTree as ET

import sec

ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
INDEX = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"


def _cik(c):
    return str(int(c))


def strip_ns(root):
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def filings(cik, forms, since):
    """[{form, acc, filed, period, doc}] of the given forms filed on or after `since` (YYYY-MM-DD)."""
    sub = json.loads(sec.get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json"))
    pages = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):
        if f.get("filingTo", "9999") >= since:
            pages.append(json.loads(sec.get(f"https://data.sec.gov/submissions/{f['name']}")))
    out = []
    for r in pages:
        for i, form in enumerate(r["form"]):
            if form in forms and r["filingDate"][i] >= since:
                out.append({"form": form, "acc": r["accessionNumber"][i], "filed": r["filingDate"][i],
                            "period": r["reportDate"][i], "doc": r["primaryDocument"][i].split("/")[-1]})
    return sorted(out, key=lambda f: (f["filed"], f["acc"]))


def doc_url(cik, acc, doc=""):
    return ARCHIVE.format(cik=_cik(cik), acc=acc.replace("-", ""), doc=doc)


def text(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def num(s):
    try:
        return float(s.replace(",", ""))
    except (ValueError, AttributeError):
        return None


# ---------------------------------------------------------------- 13F
def read_13f(cik, f):
    """One 13F-HR(/A) filing: {period, filed, acc, amendment, positions: {key: position}}.
    Positions with the same CUSIP (held through different subsidiaries) are added together."""
    acc = f["acc"]
    cover = strip_ns(ET.fromstring(sec.get(doc_url(cik, acc, "primary_doc.xml"))))
    amend = text(cover, ".//amendmentType").upper() or None
    period = text(cover, ".//periodOfReport") or f["period"]
    if re.match(r"\d\d-\d\d-\d{4}$", period):
        period = f"{period[6:]}-{period[:2]}-{period[3:5]}"
    idx = json.loads(sec.get(INDEX.format(cik=_cik(cik), acc=acc.replace("-", "")) + "index.json"))
    names = [i["name"] for i in idx["directory"]["item"]]
    table = next((n for n in names if n.lower().endswith(".xml") and n != "primary_doc.xml"), None)
    positions = {}
    if table:
        root = strip_ns(ET.fromstring(sec.get(doc_url(cik, acc, table))))
        # Values were in thousands of dollars until the SEC's change effective January 3, 2023.
        scale = 1000 if f["filed"] < "2023-01-03" else 1
        for it in root.iter("infoTable"):
            cusip = text(it, "cusip").upper()
            pc = text(it, "putCall").title() or None
            k = cusip + (":" + pc if pc else "")
            p = positions.setdefault(k, {"cusip": cusip, "name": text(it, "nameOfIssuer"), "cls": text(it, "titleOfClass"),
                                         "putCall": pc, "kind": text(it, "shrsOrPrnAmt/sshPrnamtType") or "SH",
                                         "shares": 0, "value": 0})
            p["shares"] += int(num(text(it, "shrsOrPrnAmt/sshPrnamt")) or 0)
            p["value"] += int((num(text(it, "value")) or 0) * scale)
    return {"period": period, "filed": f["filed"], "acc": acc, "amendment": amend, "positions": positions}


def merge_13f(reports):
    """Quarterly snapshots from the reports: an original, plus any amendments to it."""
    by = {}
    for r in sorted(reports, key=lambda r: (r["filed"], r["acc"])):
        q = by.setdefault(r["period"], {"period": r["period"], "filed": r["filed"], "accs": [], "positions": {}})
        if r["amendment"] == "RESTATEMENT" or not q["accs"]:
            q["positions"] = {k: dict(v) for k, v in r["positions"].items()}
            if not q["accs"]:
                q["filed"] = r["filed"]
        else:  # NEW HOLDINGS: positions first kept confidential, now disclosed
            for k, v in r["positions"].items():
                q["positions"].setdefault(k, dict(v))
                q["positions"][k]["revealed"] = r["filed"]
        q["accs"].append(r["acc"])
    return [by[p] for p in sorted(by)]


SPLIT_RATIOS = [2, 3, 4, 5, 6, 8, 10, 15, 20, 1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10]


def split_between(old, new):
    """A stock split between two snapshots of a position that did not otherwise change: the share
    count moved by a split ratio while the value stayed about the same. Returns the ratio or 1."""
    if not old["shares"] or not new["shares"] or not old["value"] or not new["value"]:
        return 1
    r = new["shares"] / old["shares"]
    for s in SPLIT_RATIOS:
        if abs(r / s - 1) < 0.002:
            price_move = (new["value"] / new["shares"]) / (old["value"] / old["shares"]) * s
            if 0.5 < price_move < 2:
                return s
    return 1


# Securities the name matcher can't place: renamed, merged away, or tracking stocks.
CUSIP_TICKERS = {
    "00507V109": "ATVI", "067901108": "B", "22160K105": "COST", "23331A109": "DHI", "14040H105": "COF",
    "609207105": "MDLZ", "650111107": "NYT", "674599105": "OXY", "92556H206": "PARA", "693475105": "PNC",
    "756577102": "RHT", "76131D103": "QSR", "78462F103": "SPY", "862121100": "STOR", "87165B103": "SYF",
    "874039100": "TSM", "881624209": "TEVA", "891027104": "GL", "903293405": "USG", "910047109": "UAL",
    "922908363": "VOO", "02005N100": "ALLY", "02079K107": "GOOG", "02079K305": "GOOGL",
    "G5480U104": "LBTYA", "G5480U120": "LBTYK", "G9001E102": "LILA", "G9001E128": "LILAK",
    "047726302": "BATRK", "530909100": "LLYVA", "530909308": "LLYVK",
    "531229409": "LSXMA", "531229607": "LSXMK", "531229813": "LSXMA", "531229789": "LSXMK",
    "531229748": "LLYVA", "531229722": "LLYVK", "531229854": "FWONK", "531229755": "FWONK",
    "526057104": "LEN", "526057302": "LEN-B", "82968B103": "SIRI", "829933100": "SIRI",
}
# Display names for tracking stocks and share series, whose 13F names don't tell them apart.
CUSIP_NAMES = {
    "531229409": "Liberty SiriusXM Group, Series A", "531229813": "Liberty SiriusXM Group, Series A",
    "531229607": "Liberty SiriusXM Group, Series C", "531229789": "Liberty SiriusXM Group, Series C",
    "531229854": "Liberty Formula One Group, Series C", "531229755": "Liberty Formula One Group, Series C",
    "531229748": "Liberty Live Group, Series A", "530909100": "Liberty Live Holdings, Series A",
    "531229722": "Liberty Live Group, Series C", "530909308": "Liberty Live Holdings, Series C",
    "047726302": "Atlanta Braves Holdings, Series C", "92556H206": "Paramount Global, Class B",
}
CLASS_IN_TITLE = re.compile(r"\bCL(?:ASS)?\s+([A-C])\b")


def security_names(snaps, matcher):
    """{cusip: (ticker, display name)} for every position in the snapshots. Known CUSIPs first,
    then each name the security was listed under (with its share class), until one matches."""
    names = {}
    for snap in snaps:
        for p in snap["positions"].values():
            m = CLASS_IN_TITLE.search(p.get("cls", "").upper())
            names.setdefault(p["cusip"], []).append(p["name"] + (f" CLASS {m.group(1)}" if m else ""))
    out = {}
    for cusip, ns in names.items():
        if cusip in CUSIP_TICKERS:   # tickers may since belong to someone else: keep the 13F's own name
            tk = CUSIP_TICKERS[cusip]
            hit = matcher and cusip not in CUSIP_NAMES and (matcher.match(ns[-1]) or matcher.match(ns[-1], ocr=True))
            out[cusip] = (tk, CUSIP_NAMES.get(cusip) or (hit[1] if hit and hit[0] == tk else plain_name(ns[-1])))
            continue
        tk, title = "", ""
        for n in dict.fromkeys(reversed(ns)):  # most recent name first
            hit = matcher and (matcher.match(n) or matcher.match(n, ocr=True))
            if hit:
                tk, title = hit[0], hit[1]
                break
        out[cusip] = (tk, title or plain_name(ns[-1]))
    return out


def plain_name(n):
    """'NEW YORK TIMES CO MTN BE' -> 'New York Times Co': a 13F name without its listing suffixes."""
    n = re.sub(r"\s+(NEW|DEL|DE|MTN BE|CLASS [A-C])$", "", n.strip(), flags=re.I)
    n = re.sub(r"\s+(NEW|DEL)$", "", n, flags=re.I)
    return sec.tidy_title(n)


def by_security(snap, names):
    """A snapshot's positions keyed by ticker (CUSIPs change in some corporate actions) or CUSIP."""
    out = {}
    for p in snap["positions"].values():
        tk, title = names.get(p["cusip"], ("", p["name"]))
        k = (tk or p["cusip"]) + (":" + p["putCall"] if p.get("putCall") else "")
        q = out.setdefault(k, dict(p, ticker=tk, title=title, shares=0, value=0))
        q["shares"] += p["shares"]
        q["value"] += p["value"]
        if p.get("revealed"):
            q["revealed"] = p["revealed"]
    return out


def quarter(period):
    y, m = period[:4], int(period[5:7])
    return f"{y}-Q{(m - 1) // 3 + 1}"


def money_text(v):
    a = abs(v)
    if a >= 1e9:
        return f"${a / 1e9:.1f}B".replace(".0B", "B")
    if a >= 1e6:
        return f"${a / 1e6:.1f}M".replace(".0M", "M")
    if a >= 1e3:
        return f"${a / 1e3:.0f}K"
    return f"${a:,.0f}"


def trades_13f(inv, snaps, cik, names):
    """Each quarter's changes in holdings, as trades dated at the quarter's end.
    names: security_names(snaps, matcher)."""
    out = []
    for prev, cur in zip(snaps, snaps[1:]):
        P, C = by_security(prev, names), by_security(cur, names)
        for k in sorted(set(P) | set(C)):
            a, b = P.get(k), C.get(k)
            if (a and a["kind"] != "SH") or (b and b["kind"] != "SH"):
                continue  # bonds (principal amounts), not shares
            ratio = split_between(a, b) if a and b else 1
            before = (a["shares"] * ratio) if a else 0
            after = b["shares"] if b else 0
            delta = after - before
            if abs(delta) < max(1, 0.0005 * max(before, after)):
                continue
            ref = b if b and b["shares"] else a
            price = ref["value"] / ref["shares"] if ref["shares"] else 0
            if not b:
                price = a["value"] / a["shares"] / ratio if a["shares"] else 0
            amount = round(abs(delta) * price)
            buy = delta > 0
            pos = b or a
            tk = pos["ticker"]
            pc = pos.get("putCall")
            filed = (b or {}).get("revealed") or cur["filed"]  # kept confidential at first
            kind = "new" if buy and not before else "added" if buy else "sold all" if not after else "trimmed"
            note = (f"{kind.title()}: {abs(delta):,.0f} shares"
                    + (f" (held {before:,.0f} after a {ratio:g}-for-1 split)" if ratio != 1 else "")
                    + f"; {after:,.0f} held at the end of the quarter.")
            out.append({
                "investor": inv["id"], "owner": inv.get("ownerLabel", "Fund"), "asset": pos["title"],
                "ticker": tk or "", "assetType": "ST" if not pc else "OP", "txType": "P" if buy else ("S" if not after else "S (partial)"),
                "action": "buy" if buy else "sell", "instrument": (pc.lower() if pc else "stock"),
                "txDate": cur["period"], "notifDate": None, "filed": filed,
                "lagDays": (dt.date.fromisoformat(filed) - dt.date.fromisoformat(cur["period"])).days,
                "amountLow": amount, "amountHigh": amount, "amountText": "≈ " + money_text(amount),
                "shares": int(round(abs(delta))), "option": None, "realizedPnl": None,
                "description": note, "comment": "", "status": "New", "oldFormat": False,
                "docId": cur["accs"][0], "docUrl": doc_url(cik, cur["accs"][0]), "source": "13f",
                "quarter": quarter(cur["period"]), "cusip": pos["cusip"], "change": kind,
                "sharesAfter": int(after), "valueAfter": b["value"] if b else 0,
                "id": f"13f-{quarter(cur['period'])}-{k.replace(':', '-')}",
            })
    return out


# ---------------------------------------------------------------- Form 4
CODES = {"P": ("P", "buy"), "S": ("S", "sell"), "X": ("P", "exercise"), "M": ("P", "exercise")}


def read_form4(cik, f, inv):
    """Purchases and sales in one Form 4 where `cik` is a reporting owner; [] when it is not
    (e.g. a director's filing about the manager's own shares)."""
    root = strip_ns(ET.fromstring(sec.get(doc_url(cik, f["acc"], f["doc"]))))
    owners = [text(o, "reportingOwnerId/rptOwnerCik").lstrip("0") for o in root.iter("reportingOwner")]
    if _cik(cik) not in owners:
        return []
    issuer = text(root, "issuer/issuerName")
    syms = [x for x in re.split(r"[,/ ]+", text(root, "issuer/issuerTradingSymbol").upper()) if x]
    sym = syms[0] if syms else ""
    notes = {fn.get("id"): html.unescape(" ".join((fn.text or "").split())) for fn in root.iter("footnote")}
    groups = {}
    for tx in root.iter("nonDerivativeTransaction"):
        code = text(tx, "transactionCoding/transactionCode")
        if code not in CODES:
            continue
        day = text(tx, "transactionDate/value")[:10]
        price = num(text(tx, "transactionAmounts/transactionPricePerShare/value")) or 0
        n = num(text(tx, "transactionAmounts/transactionShares/value")) or 0
        left = num(text(tx, "postTransactionAmounts/sharesOwnedFollowingTransaction/value"))
        title = text(tx, "securityTitle/value")
        g = groups.setdefault((day, code, title), {"shares": 0, "cost": 0, "left": [], "fns": set()})
        g["shares"] += n
        g["cost"] += n * price
        g["left"].append(left)
        g["fns"] |= {x.get("id") for x in tx.iter("footnoteId")}
    out = []
    for i, ((day, code, title), g) in enumerate(sorted(groups.items())):
        t, action = CODES[code]
        tk = sym  # 'LEN, LEN.B': the class B row trades LEN.B
        m = re.search(r"\bclass ([a-c])\b", title, re.I)
        if m and len(syms) > 1:
            tk = next((x for x in syms if re.search(rf"[.\-]{m.group(1).upper()}$", x)), sym)
        if t == "S" and any(x for x in g["left"] if x):
            t = "S (partial)"
        avg = g["cost"] / g["shares"] if g["shares"] else 0
        amount = round(g["cost"])
        avg_note = next((notes[x] for x in sorted(g["fns"]) if x in notes and "weighted average" in notes[x].lower()), "")
        rng = re.search(r"ranging from \$([\d,]+(?:\.\d+)?) to \$([\d,]+(?:\.\d+)?)", avg_note)
        left = next((x for x in reversed(g["left"]) if x is not None), None)
        out.append({
            "investor": inv["id"], "owner": inv.get("ownerLabel", "Fund"), "asset": sec.tidy_title(re.sub(r"\s*/[A-Z]{2,4}/?\s*$|\s*\\[A-Z]{2}\\\s*$", "", issuer)),
            "ticker": tk.replace(".", "-"), "assetType": "ST", "txType": t, "action": action, "instrument": "stock",
            "txDate": day, "notifDate": None, "filed": f["filed"],
            "lagDays": (dt.date.fromisoformat(f["filed"]) - dt.date.fromisoformat(day)).days,
            "amountLow": amount, "amountHigh": amount, "amountText": money_text(amount),
            "shares": int(g["shares"]), "price": round(avg, 4), "option": None, "realizedPnl": None,
            "description": f"{title}: {g['shares']:,.0f} shares at ${avg:,.2f}" + (" average" if avg_note else "")
                           + (f" (${rng.group(1)} to ${rng.group(2)})" if rng else "")
                           + (f"; {left:,.0f} held after." if left is not None else "."),
            "comment": "", "status": "Amended" if f["form"].endswith("/A") else "New", "oldFormat": False,
            "docId": f["acc"], "docUrl": doc_url(cik, f["acc"]), "source": "form4", "sharesAfter": left,
            "id": f"f4-{f['acc']}-{i + 1}",
        })
    return out
