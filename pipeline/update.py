#!/usr/bin/env python3
"""Famous-investor trade tracker: fetch, parse and publish public trade disclosures.

Sources
  house_ptr  U.S. House "Periodic Transaction Reports" (STOCK Act), from the
             Clerk of the House: https://disclosures-clerk.house.gov
             Yearly index:  /public_disc/financial-pdfs/{YEAR}FD.zip  (XML of every filing)
             Each report:   /public_disc/ptr-pdfs/{YEAR}/{DocID}.pdf
             Reports filed on paper are scans; ocr.py reads them when tesseract is installed,
             and sec.py finds their tickers from the company names (needs SEC_CONTACT).
             With "houseAll" in the config, every member who files is tracked (members.py names
             them from the public congress-legislators list, kept in data/members.json).
  senate_ptr U.S. Senate Periodic Transaction Reports, from efdsearch.senate.gov (senate.py).
             With "senateAll" in the config, every senator who files is tracked the same way.
  sec_13f    13F holdings reports and Form 4 trades from SEC EDGAR (sec_filings.py).

Usage
  python3 update.py --config investors.json --data-dir ../site/data
  python3 update.py ... --full          # ignore previous data and rebuild every year

The script is incremental: it reads data/meta.json to learn which filings it has
already parsed (data/docs.json), fetches only new ones, and rewrites data/trades-<id>.json
(one per investor) and data/meta.json. It prints one JSON summary line at the end: new_filings, new_trades,
trades_changed, newest, files (the data files it wrote), errors and performance.
  --only <id>   check one investor;  --no-perf   skip the performance estimate
Reads PDFs with `pdftotext` (poppler) when installed, otherwise with the pdfplumber package.
"""
import argparse, datetime as dt, io, json, os, re, shutil, subprocess, sys, tempfile, time, zipfile
import xml.etree.ElementTree as ET
import urllib.request

HOUSE = "https://disclosures-clerk.house.gov/public_disc"
UA = "investor-trade-tracker/1.0 (public disclosure research)"
SOURCE_VERSION = 5  # bump when parsing changes, to force a full rebuild
OCR_VERSION = 3     # bump when ocr.py improves, to retry scanned reports it could not read
SENATE_OCR_VERSION = 2   # the same for senate_paper.py (Senate reports filed on paper)
MATCH_VERSION = 2   # bump when sec.Matcher improves, to look again for tickers of names read by OCR


# ---------------------------------------------------------------- fetching
def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception as e:  # network hiccup: back off and retry
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def house_index(year):
    """All filings in the House yearly index, as dicts."""
    raw = get(f"{HOUSE}/financial-pdfs/{year}FD.zip")
    z = zipfile.ZipFile(io.BytesIO(raw))
    name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
    root = ET.fromstring(z.read(name))
    out = []
    for m in root:
        g = lambda t: (m.findtext(t) or "").strip()
        out.append({"last": g("Last"), "first": g("First"), "type": g("FilingType"),
                    "state": g("StateDst"), "year": g("Year"), "filed": g("FilingDate"),
                    "docId": g("DocID")})
    return out


def pdf_text(pdf_bytes):
    """Layout text of a PDF: poppler's pdftotext if installed, else pdfplumber (pip install pdfplumber)."""
    if shutil.which("pdftotext"):
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
            f.write(pdf_bytes)
            path = f.name
        try:
            return subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                                  text=True, check=True).stdout
        finally:
            os.unlink(path)
    try:
        import pdfplumber
    except ImportError:
        sys.exit("Needs a PDF reader: install poppler (brew install poppler) or run: pip install pdfplumber")
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        return "\n".join((pg.extract_text(layout=True) or "") for pg in pdf.pages)


# ---------------------------------------------------------------- parsing
DATE = r"\d{2}/\d{2}/\d{4}"
ROW = re.compile(
    rf"^\s*(?:\d{{6,}}\s+)?(?:(?P<owner>SP|JT|DC)\s+)?(?P<asset>.*?)\s+(?P<type>S \(partial\)|P|S|E)\s+"
    rf"(?P<tdate>{DATE})\s+(?P<ndate>{DATE})\s+(?P<amt>\$[\d,.]+(?:\s*-\s*(?:\$[\d,.]+)?)?|(?:Spouse/DC\s+)?Over(?:\s+\$[\d,.]+)?)(?P<rest>.*)$",
    re.I)
HEADER = re.compile(r"^\s*(ID\s+Owner\s+Asset|Type\s+Date|Gains\s*>|\$200\?|Filing ID)", re.I)
NOISE = re.compile(r"^\s*[a-g]\s*$")  # checkbox glyphs in older PDFs
END = re.compile(r"^\s*(\* For the complete list|I\s+CERTIFY|Digitally Signed)", re.I)
LABELS = [
    ("status", re.compile(r"^\s*(?:F\s+S|FILING\s+STATUS)\s*:\s*(.*)$", re.I)),
    ("subholding", re.compile(r"^\s*(?:S\s+O|SUBHOLDING\s+OF)\s*:\s*(.*)$", re.I)),
    ("description", re.compile(r"^\s*(?:D|DESCRIPTION)\s*:\s*(.*)$", re.I)),
    ("location", re.compile(r"^\s*(?:L|LOCATION)\s*:\s*(.*)$", re.I)),
    ("comment", re.compile(r"^\s*(?:C|COMMENTS?)\s*:\s*(.*)$", re.I)),
]
MONEY = re.compile(r"\$[\d,.]+")


def money(s):
    return float(s.replace("$", "").replace(",", "")) if s else None


def parse_report(text):
    """Turn a PTR's text into raw rows: asset, type, dates, amount, labels."""
    rows, cur, field = [], None, None
    lines = text.replace("\x00", " ").splitlines()  # pdfplumber gives the form's small-caps labels as NULs
    started = False
    for line in lines:
        if not started:
            started = bool(re.match(r"^\s*ID\s+Owner\s+Asset", line, re.I))
            continue
        if END.match(line):
            break
        if HEADER.match(line) or NOISE.match(line):
            continue
        m = ROW.match(line)
        if m:
            amt = m.group("amt")
            cur = {"owner": (m.group("owner") or "").upper(), "asset": [m.group("asset").strip()],
                   "type": m.group("type"), "tdate": m.group("tdate"), "ndate": m.group("ndate"),
                   "amount": [amt.strip()]}
            rows.append(cur)
            field = "asset"
            continue
        if cur is None:
            continue
        if not line.strip():
            if field not in ("asset",):
                field = None
            continue
        lab = next(((k, rx.match(line)) for k, rx in LABELS if rx.match(line)), None)
        if lab:
            field = lab[0]
            cur[field] = lab[1].group(1).strip()
            continue
        if field == "asset":
            mm = MONEY.search(line)
            left = line[:mm.start()] if mm else line
            if mm:
                cur["amount"].append(line[mm.start():].strip())
            if left.strip():
                cur["asset"].append(left.strip())
        elif field in ("description", "comment", "subholding", "location"):
            cur[field] = (cur.get(field, "") + " " + line.strip()).strip()
    return rows




def is_mangled(txt):
    """Older PDFs spell labels out (FILING STATUS:); a scrambled font shows them mixed-case."""
    labels = re.findall(r"(?im)^\s*(filing\s+status|description|location|comments?)\s*:", txt)
    return any(l != l.upper() for l in labels)
LOWER_OK = {"of", "and", "the", "de", "for", "in", "on", "a", "an"}


def fix_case(name):
    """Older House PDFs use a font that lower-cases some capitals. Best-effort repair."""
    out = []
    for w in name.split(" "):
        letters = re.sub(r"[^A-Za-z]", "", w)
        if not letters:
            out.append(w)
        elif out and out[-1].lower() == "class" and len(letters) == 1:
            out.append(w.upper())  # Class a -> Class A
        elif sum(c.isupper() for c in letters) >= 2 and any(c.islower() for c in letters) and len(letters) <= 6:
            out.append(w.upper())  # e.g. MoRN, llC, REoF
        elif w[0].islower() and w.lower() not in LOWER_OK:
            out.append(w[0].upper() + w[1:])
        else:
            out.append(w)
    return " ".join(out)


OPT = re.compile(r"(?P<n>[\d,]+)\s+(?P<kind>call|put)\s+options?", re.I)
STRIKE = re.compile(r"strike price of \$(?P<k>[\d,.]+)", re.I)
EXPIRY = re.compile(r"(?:expiration date of|expiring|expires?)\s+(?P<d>\d{1,2}/\d{1,2}/\d{2,4})", re.I)
PNL = re.compile(r"(gain|loss) of \$(?P<v>[\d,]+(?:\.\d+)?)", re.I)
SHARES = re.compile(r"([\d,]+)\s+(?:shares|units)", re.I)


def fix_text(s):
    s = re.sub(r"\b[A-Za-z]{2,6}\b", lambda m: m.group(0).upper()
               if sum(c.isupper() for c in m.group(0)) >= 2 and any(c.islower() for c in m.group(0)) else m.group(0), s)
    s = re.sub(r"\bllC\b", "LLC", s)
    return s[:1].upper() + s[1:]


def iso(d):
    for fmt in ("%m/%d/%Y", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(d, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def enrich(raw, inv, doc, mangled):
    asset = re.sub(r"\s+", " ", " ".join(raw["asset"])).strip()
    code = re.search(r"\[([A-Za-z]{2})\]\s*$", asset)
    code = code.group(1).upper() if code else ""
    asset = re.sub(r"\s*\[[A-Za-z]{2}\]\s*$", "", asset)
    tick = re.search(r"\(([A-Za-z.\-]{1,6})\)\s*$", asset)
    ticker = tick.group(1).upper() if tick else ""
    name = re.sub(r"\s*\([A-Za-z.\-]{1,6}\)\s*$", "", asset)
    if mangled:
        name = fix_case(name)
    amt = " ".join(raw["amount"])
    vals = [money(v) for v in MONEY.findall(amt)]
    low = vals[0] if vals else None
    high = vals[1] if len(vals) > 1 else (None if re.search(r"\bover\b", amt, re.I) else low)   # 'Spouse/DC Over $1,000,000'
    desc = raw.get("description", "")
    comment = raw.get("comment", "")
    if mangled:
        desc, comment = fix_text(desc), fix_text(comment)
    text = f"{desc} {comment}"
    t = raw["type"].upper().replace("(PARTIAL)", "(partial)")
    o = OPT.search(text)
    option = None
    if o and (code == "OP" or re.search(r"exercis|option", text, re.I)):
        k, e = STRIKE.search(text), EXPIRY.search(text)
        option = {"kind": o.group("kind").lower(), "contracts": int(o.group("n").replace(",", "")),
                  "strike": money(k.group("k")) if k else None, "expiry": iso(e.group("d")) if e else None}
    low_text = text.lower()
    if re.search(r"donor-advised|contribution|gift|donat", low_text):
        action = "donate"
    elif re.search(r"\bexercised\b", low_text):
        action = "exercise"
    elif t == "E":
        action = "exchange"
    elif t == "?":
        action = "unknown"  # OCR could not tell which type box was marked
    elif t == "P":
        action = "buy"
    else:
        action = "sell"
    if code == "OP" or (option and action in ("buy", "sell") and re.search(r"(purchased|sold|bought)\s+[\d,]+\s+(call|put)", low_text)):
        instrument = option["kind"] if option else "option"
    elif code in ("ST", "AB", "OL", "OT", "EF", "MF", "CS", "PS"):
        instrument = "stock" if code == "ST" else "other"
    else:
        instrument = "other"
    if code == "ST":
        instrument = "stock"
    sh = SHARES.search(desc)
    shares = int(sh.group(1).replace(",", "")) if sh and instrument in ("stock", "other") else None
    if option and instrument in ("call", "put", "option"):
        shares = option["contracts"] * 100
    pnl = PNL.search(comment) or PNL.search(desc)
    realized = (money(pnl.group("v")) * (-1 if pnl.group(1).lower() == "loss" else 1)) if pnl else None
    tdate, filed = iso(raw["tdate"]), iso(doc["filed"])
    lag = (dt.date.fromisoformat(filed) - dt.date.fromisoformat(tdate)).days if tdate and filed else None
    return {
        "investor": inv["id"], "owner": raw["owner"] or "Self", "asset": name, "ticker": ticker,
        "assetType": code, "txType": t, "action": action, "instrument": instrument,
        "txDate": tdate, "notifDate": iso(raw["ndate"]), "filed": filed, "lagDays": lag,
        "amountLow": low, "amountHigh": high, "amountText": re.sub(r"\s+", " ", amt),
        "shares": shares, "option": option, "realizedPnl": realized, "description": desc, "comment": comment,
        "status": (raw.get("status") or "New").split()[0].title(),
        "oldFormat": mangled, "docId": doc["docId"], "docUrl": f"{HOUSE}/ptr-pdfs/{doc['year']}/{doc['docId']}.pdf",
    }


def oddness(name):
    return sum(a != b for a, b in zip(name.split(" "), fix_case(name).split(" ")))


def canonical_names(trades, aliases):
    """One display name per security: fill missing tickers, prefer the cleanest spelling."""
    squash = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())
    by_name = {squash(t["asset"]): t["ticker"] for t in trades if t["ticker"]}
    for t in trades:
        if not t["ticker"]:
            t["ticker"] = aliases.get(t["asset"]) or by_name.get(squash(t["asset"]), "")
    groups = {}
    for t in trades:
        groups.setdefault(t["ticker"] or squash(t["asset"]), []).append(t)
    for g in groups.values():
        clean = sorted((t for t in g if not t.get("oldFormat") and not t.get("ocr")), key=lambda t: t["filed"])
        if clean:  # most recent spelling from a cleanly encoded filing
            best = clean[-1]["asset"]
        else:
            names = [t["asset"] for t in g]
            best = fix_case(min(names, key=lambda n: (oddness(n), -names.count(n), len(n))))
        for t in g:
            t["asset"] = best


def link_amendments(trades):
    """An amended filing restates earlier trades. Mark the earlier copy superseded."""
    key = lambda t: (t["investor"], t["ticker"] or t["asset"].lower(), t["txDate"], t["txType"], t["amountLow"])
    groups = {}
    for t in sorted(trades, key=lambda t: (t["filed"], t["docId"], t["id"])):
        t.pop("supersededBy", None)
        t.pop("withdrawn", None)
        groups.setdefault(key(t), []).append(t)
    for order in groups.values():
        for t in order:
            if t["status"] != "Amended" or t.get("transcribed"): # a transcribed correction names the trades it replaces
                continue
            for o in order:
                if o is not t and o["filed"] <= t["filed"] and o["docId"] != t["docId"] and "supersededBy" not in o:
                    o["supersededBy"] = t["docId"]
                    break


# ---------------------------------------------------------------- Senate
SENATE_TX = {"purchase": "P", "sale (full)": "S", "sale (partial)": "S (partial)", "sale": "S", "exchange": "E"}
SENATE_CODE = {"stock": "ST", "stock option": "OP", "corporate bond": "CS", "municipal security": "GS",
               "non-public stock": "OT", "other securities": "OT", "other": "OT", "cryptocurrency": "CT",
               "mutual fund": "MF", "exchange traded fund": "EF"}
SENATE_OWNER = {"self": "Self", "spouse": "SP", "joint": "JT", "child": "DC", "dependent child": "DC"}
SEN_OPT = re.compile(r"\s*Option Type:\s*(?P<kind>Call|Put)\s*Strike price:\s*\$?(?P<k>[\d,.]+)\s*Expires:\s*(?P<d>[\d/-]+)", re.I)
SEN_SUFFIX = re.compile(r"\s*-?\s*(?:Class [A-C] )?(?:Common Stock|Common Shares|Ordinary Shares|American Depositary Shares"
                        r"|Depositary Shares|Shares of Beneficial Interest|Capital Stock)\b.*$", re.I)


def senate_name(asset):
    """'MH Four Winds LLC Company: MH Four Winds LLC (New York, NY) Description: Partnership'
    -> ('MH Four Winds LLC', 'Partnership, New York, NY')."""
    m = re.match(r"(.*?)\s*Company:\s*(.*?)\s*(?:\(([^)]*)\))?\s*Description:\s*(.*)$", asset)
    if not m:
        return asset, ""
    name = m.group(1).strip() or m.group(2).strip()
    return name, ", ".join(x.strip() for x in (m.group(4), m.group(3)) if x and x.strip())


def senate_trade(r, inv, doc, status, tickers):
    """One row of an electronically filed Senate report, in the same shape as a House trade."""
    asset = re.sub(r"\s+", " ", r["asset"].replace("\xa0", " ")).strip()
    code = SENATE_CODE.get(r["assetType"].strip().lower(), "OT")
    o, option = SEN_OPT.search(asset), None
    if o:
        d = o.group("d")
        option = {"kind": o.group("kind").lower(), "contracts": None, "strike": money(o.group("k")),
                  "expiry": d if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) else iso(d)}
        asset, code = asset[:o.start()].strip(), "OP"
    asset, about = senate_name(asset)
    if code in ("ST", "OP"):
        asset = (SEN_SUFFIX.sub("", asset).replace(" (The)", "").strip(" -,") or asset)
    ticker = r["ticker"].strip().upper()
    ticker = "" if ticker in ("--", "N/A") else ticker
    tick = re.search(r"\s*\(([A-Z][A-Z.\-]{0,5})\)\s*$", asset)   # 'Nestle SA Sponsored ADR (NSRGY)'
    if tick:
        ticker, asset = ticker or tick.group(1), asset[:tick.start()].strip()
    if re.search(r"\(stock\)", asset, re.I):   # paper forms: 'Alpha Teknova Inc (Stock)(TKNO)'
        asset, code = re.sub(r"\s*\(stock\)", "", asset, flags=re.I).strip(), "ST"
    lead = re.match(r"([A-Z][A-Z.\-]{0,5})(?: - (.+))?$", asset)   # 'CEG - Constellation Energy Corporation', 'META'
    if lead and code in ("ST", "OP") and (lead.group(2) or not ticker):
        ticker, asset = ticker or lead.group(1), lead.group(2) or asset
    if code == "ST" and re.search(r"\bnotes?\b|\blinked\b", asset, re.I):   # structured notes are not shares
        code = "OT"
    if not ticker and code == "ST":
        hit = tickers.match(asset, ocr=False)
        if hit:
            ticker = hit[0]
    amt = r["amount"].strip()
    vals = [money(v) for v in MONEY.findall(amt)]
    low = vals[0] if vals else None
    high = vals[1] if len(vals) > 1 else (None if amt.lower().startswith("over") else low)
    comment = "" if r["comment"].strip() in ("--", "") else r["comment"].strip()
    t = SENATE_TX.get(r["type"].strip().lower(), "?")
    if re.search(r"donor-advised|contribution|gift|donat", comment, re.I):
        action = "donate"
    elif re.search(r"\bexercised\b", comment, re.I):
        action = "exercise"
    else:
        action = {"P": "buy", "E": "exchange", "?": "unknown"}.get(t, "sell")
    instrument = (option["kind"] if option else "option") if code == "OP" else "stock" if code == "ST" else "other"
    tdate, filed = iso(r["tdate"]), doc["filed"]
    lag = (dt.date.fromisoformat(filed) - dt.date.fromisoformat(tdate)).days if tdate and filed else None
    return {
        "investor": inv["id"], "owner": SENATE_OWNER.get(r["owner"].strip().lower(), r["owner"].strip() or "Self"),
        "asset": asset, "ticker": ticker, "assetType": code, "txType": t, "action": action, "instrument": instrument,
        "txDate": tdate, "notifDate": None, "filed": filed, "lagDays": lag,
        "amountLow": low, "amountHigh": high, "amountText": amt, "shares": None, "option": option,
        "realizedPnl": None, "description": about, "comment": comment, "status": status,
        "oldFormat": False, "docId": doc["docId"], "docUrl": doc["url"],
    }


def senate_paper_trades(sc, r, inv, doc, status, tickers):
    """Trades in a Senate report filed on paper, read from its page images by OCR."""
    import senate_paper
    pages = [sc.image(u) for u in sc.paper_pages(r["url"])]
    filed = dt.date.fromisoformat(doc["filed"])
    rows, problems = senate_paper.read_report(pages, filed)
    doc["pages"], doc["ocrTried"] = len(pages), SENATE_OCR_VERSION
    if problems:
        doc["ocrProblems"] = problems[:5]
    got = []
    for x in rows:
        raw = {"tdate": x["tdate"].strftime("%m/%d/%Y") if x["tdate"] else "", "owner": x["owner"], "ticker": "--",
               "asset": x["asset"] or "(name unreadable)", "assetType": "Other", "type": x["type"],
               "amount": x["amount"], "comment": ""}
        t = senate_trade(raw, inv, doc, status, tickers)
        t["ocr"], t["page"], t["unsure"] = True, x["page"], list(x["unsure"])
        if t["ticker"] and tickers.listed(t["ticker"]) is False:   # a misread ticker such as 'FKNO'
            hit = tickers.match(t["asset"], ocr=True)
            t["ticker"] = hit[0] if hit else ""
            if not hit:
                t["unsure"].append("ticker")
        if x.get("heldBy"):
            t["description"] = f"Held through {x['heldBy']}"
        if not t["txDate"]:
            t["txDate"], t["lagDays"], t["txDateFrom"] = doc["filed"], None, "filing"
        got.append(t)
    return got


def efd_key(r):
    """(last, first) as the Senate's search gives a filer, tidied: 'Hagerty, IV' -> 'Hagerty', 'BLUMENTHAL' -> 'Blumenthal'."""
    last, first = re.sub(r",.*$", "", r["last"]).strip(), r["first"].strip()
    if last.isupper():
        last = last.title()
    if first.isupper():
        first = first.title()
    return last, first


def sen_rules(inv):
    return inv.get("senateMatch") or rules(inv)


def sen_covers(mt, key):
    """Does a match rule ({last, first?}) pick out a Senate filer (last, first)?"""
    import members as M
    return M.fold(key[0]) == M.fold(mt["last"]) and (not mt.get("first") or M.fold(key[1]).startswith(M.fold(mt["first"])))


def run_senate(senators, docs, trades, tickers, errors, new_docs, year, sc, search, can_ocr=False):
    """New Senate reports for each senator. Paper reports are read by OCR when tesseract is installed;
    otherwise they are listed with a link. search(start) lists the Senate's reports filed since start."""
    have = {d["investor"] for d in docs.values()}
    start = {inv["id"]: dt.date(year - 1, 1, 1) if inv["id"] in have else dt.date(inv.get("since", year), 1, 1) for inv in senators}
    reps = search(min(start.values())) if senators else []
    if reps is None:
        return
    for r in sorted(reps, key=lambda r: (r["filed"], r["id"])):
        if "senator" not in r["office"].lower():
            continue
        key = efd_key(r)
        inv = next((i for i in senators if any(sen_covers(mt, key) for mt in sen_rules(i))), None)
        if not inv or r["filed"] < start[inv["id"]].isoformat():
            continue
        old = docs.get(r["id"])
        if old and not (r["kind"] == "paper" and can_ocr and old.get("status") == "no_text"
                        and old.get("ocrTried") != SENATE_OCR_VERSION):
            continue
        doc = {"docId": r["id"], "investor": inv["id"], "filed": r["filed"], "url": r["url"], "chamber": "senate"}
        try:
            status = "Amended" if "amend" in r["title"].lower() else "New"
            if r["kind"] == "paper":
                got = senate_paper_trades(sc, r, inv, doc, status, tickers) if can_ocr else []
                doc["status"] = "ocr" if got else "no_text"
                if got:
                    doc["unsure"] = sum(1 for t in got if t["unsure"])
            else:
                got = [senate_trade(x, inv, doc, status, tickers) for x in sc.ptr_rows(r["url"])]
                doc["status"] = "ok" if got else "check"
                time.sleep(0.3)
            doc["trades"] = len(got)
            for n, t in enumerate(got):
                t["id"] = f"{doc['docId'][:8]}-{n + 1}"
            trades[:] = [t for t in trades if t.get("docId") != doc["docId"]] + got
            docs[doc["docId"]] = doc
        except Exception as e:
            errors.append(f"Senate report {r['url']}: {e}")
        new_docs.append(doc["docId"])


# ---------------------------------------------------------------- transcribed reports
KINDS = {"stock": ("ST", "stock"), "fund": ("EF", "other"), "bond": ("GS", "other"), "crypto": ("CT", "other"),
         "private": ("OT", "other")}


def load_transcriptions(path, errors):
    """transcriptions.json: reports OCR could not read, transcribed from the scans (see its "about")."""
    if not os.path.exists(path):
        return {}
    try:
        return json.load(open(path)).get("reports", {})
    except ValueError as e:
        errors.append(f"transcriptions.json could not be read: {e}")
        return {}


def apply_transcriptions(trans, docs, trades, errors):
    """Trades for each report that is otherwise unread and has a transcription. A transcribed report is
    left alone by OCR from then on; its trades are rebuilt from the transcription on every run."""
    import ocr
    for doc_id, rep in trans.items():
        d = docs.get(doc_id)
        if not d or not (d.get("status") == "no_text" or d.get("transcribed")):
            continue   # not read yet, or read automatically after all
        if rep.get("member") != d["investor"] or rep.get("filed") not in (None, d.get("filed")):
            errors.append(f"Transcription of report {doc_id} names {rep.get('member')} filing on {rep.get('filed')}, "
                          f"but the report is {d['investor']}'s of {d.get('filed')}; not used")
            continue
        got, filed = [], dt.date.fromisoformat(d["filed"])
        for n, r in enumerate(rep.get("rows", [])):
            lo, hi = ocr.AMOUNTS["ABCDEFGHIJ".index(r["amount"])]
            code, instrument = KINDS.get(r.get("kind"), ("OT", "other"))
            got.append({
                "investor": d["investor"], "owner": r.get("owner") or "Self", "asset": r["asset"], "ticker": r.get("ticker", ""),
                "assetType": code, "txType": r["type"], "action": {"P": "buy", "E": "exchange"}.get(r["type"], "sell"),
                "instrument": instrument, "txDate": r["date"], "notifDate": r.get("notified"), "filed": d["filed"],
                "lagDays": (filed - dt.date.fromisoformat(r["date"])).days,
                "amountLow": lo, "amountHigh": hi, "amountText": f"${lo:,} - ${hi:,}" if hi else f"Over ${lo - 1:,}",
                "shares": None, "option": None, "realizedPnl": None,
                "description": r.get("description", ""), "comment": r.get("comment", ""),
                "status": "Amended" if rep.get("replaces") else "New", "oldFormat": False,
                "docId": doc_id, "docUrl": d.get("url") or f"{HOUSE}/ptr-pdfs/{d['year']}/{doc_id}.pdf",
                "transcribed": True, "page": r.get("page"),
                "id": f"{doc_id if d.get('chamber') != 'senate' else doc_id[:8]}-{n + 1}"})
        trades[:] = [t for t in trades if t.get("docId") != doc_id] + got
        d.update({"status": "copy" if rep.get("copyOf") else "empty" if rep.get("nothing") else "transcribed",
                  "trades": len(got), "transcribed": True})
        for k in ("note", "copyOf"):
            if rep.get(k):
                d[k] = rep[k]
            else:
                d.pop(k, None)
        d.pop("unsure", None)


def apply_withdrawals(trans, docs, trades, errors):
    """Trades a transcribed report takes back (filed in error) or corrects: kept, but no longer counted."""
    by_id = {t["id"]: t for t in trades}
    for doc_id, rep in trans.items():
        if not (docs.get(doc_id) or {}).get("transcribed"):
            continue
        for k in ("withdraws", "replaces"):
            for tid in rep.get(k, []):
                t = by_id.get(tid)
                if not t:
                    errors.append(f"Transcription of report {doc_id}: trade {tid} to {k[:-1]} was not found")
                    continue
                t["supersededBy"] = doc_id
                if k == "withdraws":
                    t["withdrawn"] = True


# ---------------------------------------------------------------- scanned reports
def ocr_ready():
    """True when tesseract, pdftoppm, numpy and Pillow are all installed."""
    try:
        import ocr
    except ImportError:
        return False
    return ocr.available()


def nothing_to_report(pdf_bytes):
    import ocr
    try:
        return ocr.says_nothing(pdf_bytes)
    except Exception:
        return False


def ocr_rows(pdf_bytes, filed):
    """(rows, problems) of a scanned report: problems name pages whose table could not be found."""
    import ocr
    return ocr.parse_scanned(pdf_bytes, filed)


class Tickers:
    """Loads the SEC's company list the first time an OCR'd name needs a ticker."""

    def __init__(self, errors):
        self.m, self.tried, self.errors = None, False, errors

    def match(self, name, ocr=True):
        if not self.tried:
            self.tried = True
            try:
                import sec
                self.m = sec.Matcher.load(cache=os.path.join(tempfile.gettempdir(), "sec_company_tickers.json"))
            except Exception as e:
                self.errors.append(f"SEC company list (tickers for reports that name only the company): {e}")
        return self.m.match(name, ocr=ocr) if self.m else None

    def listed(self, ticker):
        """True/False when the SEC list loaded: is this a ticker it knows? None when it didn't load."""
        self.match("")   # loads the list on first use
        if not self.m:
            return None
        if not hasattr(self, "all"):
            self.all = {t for ts in self.m.cik_tickers.values() for t in ts}
        return ticker.upper() in self.all


def rematch(trades, tickers):
    """Look again for the tickers of names read by OCR that found none (after the matcher improves)."""
    import sec
    seen, n = {}, 0
    for t in trades:
        if not t.get("ocr") or t.get("ticker") or not t.get("asset"):
            continue
        if t["asset"] not in seen:
            seen[t["asset"]] = tickers.match(t["asset"])
        hit = seen[t["asset"]]
        if hit:
            t["ticker"], t["tickerMatch"] = hit[0], "exact" if hit[2] else "close"
            if not (hit[2] and not hit[3]):
                t["asset"] = hit[1]
            if t.get("instrument") == "other":
                t["instrument"] = "stock"
            n += 1
    return n


def finish_ocr(t, raw, tickers):
    """Name and ticker for a trade read by OCR; flags say what to check against the original."""
    import sec
    t["ocr"], t["page"] = True, raw.get("page")
    t["unsure"] = list(raw.get("unsure") or [])
    if not t["txDate"]:  # the trade date could not be read: place it at the notification (or filing) date
        t["txDate"], t["lagDays"] = t["notifDate"] or t["filed"], None
        t["txDateFrom"] = "notification" if t["notifDate"] else "filing"
        if "date" not in t["unsure"]:
            t["unsure"].append("date")
    hit = tickers.match(t["asset"])
    if hit:
        # A name that matched exactly was read correctly: keep its wording. Otherwise use the SEC's.
        t["ticker"] = hit[0]
        t["asset"] = sec.ocr_name(t["asset"]) if hit[2] and not hit[3] else hit[1]
        t["tickerMatch"] = "exact" if hit[2] else "close"
        if t["instrument"] == "other":
            t["instrument"] = "stock"
    else:
        t["asset"] = sec.ocr_name(t["asset"])
    return t


# ---------------------------------------------------------------- SEC filers
def compact(rep):
    return dict(rep, positions=[[p["cusip"], p["name"], p["cls"], p["putCall"], p["kind"], p["shares"], p["value"]]
                                for p in rep["positions"].values()])


def expand(rep):
    pos = {}
    for c, n, cl, pc, kind, sh, v in rep["positions"]:
        pos[c + (":" + pc if pc else "")] = {"cusip": c, "name": n, "cls": cl, "putCall": pc, "kind": kind, "shares": sh, "value": v}
    return dict(rep, positions=pos)


def run_sec(inv, data_dir, docs, trades, tickers, errors, new_docs):
    """13F holdings (and Form 4 trades, with "form4": true) of one SEC filer. Returns the quarterly
    holdings for the performance estimate, or None. Keeps earlier data when EDGAR can't be reached."""
    import sec_filings as S
    cik = inv["sec"]["cik"]
    since = f"{inv.get('since', 2019)}-01-01"
    hpath = os.path.join(data_dir, f"holdings-{inv['id']}.json")
    held = json.load(open(hpath)) if os.path.exists(hpath) else {"reports": []}
    reports = [expand(r) for r in held["reports"]]
    seen = {r["acc"] for r in reports}
    try:
        for f in S.filings(cik, ("13F-HR", "13F-HR/A"), since):
            if f["acc"] not in seen:
                reports.append(S.read_13f(cik, f))
                new_docs.append(f["acc"])
    except Exception as e:
        errors.append(f"13F reports for {inv['name']}: {e}")
    if not reports:
        return None
    snaps = S.merge_13f(reports)
    tickers.match("")  # load the SEC company list
    names = S.security_names(snaps, tickers.m)
    keep = [t for t in trades if not (t["investor"] == inv["id"] and t.get("source") == "13f")]
    trades[:] = keep + S.trades_13f(inv, snaps, cik, names)
    if inv.get("form4"):
        try:
            for f in S.filings(cik, ("4", "4/A"), since):
                if f["acc"] in docs:
                    continue
                got = S.read_form4(cik, f, inv)
                docs[f["acc"]] = {"docId": f["acc"], "investor": inv["id"], "filed": f["filed"], "form": f["form"],
                                  "status": "ok" if got else "other", "trades": len(got)}
                trades[:] = [t for t in trades if t.get("docId") != f["acc"]] + got
                if got:
                    new_docs.append(f["acc"])
        except Exception as e:
            errors.append(f"Form 4 filings for {inv['name']}: {e}")
    # Holdings as the dashboard shows them: each quarter's total, and the latest report in full.
    quarters, targets = [], []
    for sn in snaps:
        by = S.by_security(sn, names)
        shares_only = {k: p for k, p in by.items() if p["kind"] == "SH" and not p.get("putCall")}
        tot = sum(p["value"] for p in by.values())
        quarters.append({"period": sn["period"], "filed": sn["filed"], "value": tot, "positions": len(by)})
        want = {}
        for p in shares_only.values():
            if p["ticker"]:
                want[p["ticker"]] = want.get(p["ticker"], 0) + p["value"]
        targets.append((sn["period"], want))
    last = S.by_security(snaps[-1], names)
    tot = sum(p["value"] for p in last.values()) or 1
    latest = sorted(({"ticker": p["ticker"], "name": p["title"], "cusip": p["cusip"], "shares": p["shares"],
                      "value": p["value"], "pct": round(100 * p["value"] / tot, 2), "putCall": p.get("putCall")}
                     for p in last.values()), key=lambda x: -x["value"])
    out = {"cik": cik, "asOf": snaps[-1]["period"], "filed": snaps[-1]["filed"], "latest": latest, "quarters": quarters,
           "reports": [compact(r) for r in sorted(reports, key=lambda r: (r["filed"], r["acc"]))]}
    write_json(hpath, out)
    return targets


# Fields every trade keeps; the others are left out when empty, to keep the files small.
TRADE_KEYS = {"investor", "owner", "asset", "ticker", "txType", "action", "instrument", "txDate", "filed", "lagDays",
              "amountLow", "amountHigh", "status", "docId", "id"}


def slim(t):
    return {k: v for k, v in t.items() if k in TRADE_KEYS or v not in (None, "", False, [])}


def snapshot(trades):
    return json.dumps(sorted((slim(t) for t in trades), key=lambda t: t["id"]), sort_keys=True)


def uses(inv, source):
    """An investor's main source, or one listed in alsoSources (a member who moved between chambers)."""
    return inv["source"] == source or source in inv.get("alsoSources", [])


def beat_summary(path, today):
    """How far a copy of the member's stock trades beat the S&P 500 over the last 12 months, worked out
    as the page's 1Y view does (from the first day of the month a year back to today), or None."""
    try:
        with open(path) as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    if not p.get("days"):
        return None
    start, a = dt.date.fromisoformat(p["start"]), dt.date(today.year - 1, today.month, 1)
    D = [start + dt.timedelta(days=n) for n in p["days"]]
    i0 = next((k for k, d in enumerate(D) if d >= a), None)
    i1 = max((k for k, d in enumerate(D) if d <= today), default=None)
    if i0 is None or i1 is None or i1 - i0 < 2:
        return None
    c, s = p["copy"][i1] / p["copy"][i0] - 1, p["spy"][i1] / p["spy"][i0] - 1
    return {"from": D[i0].isoformat(), "to": D[i1].isoformat(), "copy": round(c * 100, 1), "sp500": round(s * 100, 1),
            "beat": round((c - s) * 100, 1),
            "buys": sum(1 for b in p.get("buys", []) if a.isoformat() <= b["date"] <= today.isoformat()),
            # different stocks the copy held in the period: those held now and those bought in it
            "stocks": len({h["ticker"] for h in p.get("holdings", []) if h.get("value", 0) > 0}
                          | {b["ticker"] for b in p.get("buys", []) if a.isoformat() <= b["date"] <= today.isoformat()})}


def write_json(path, obj, lines=False):
    """Write atomically, so a reader never sees half a file."""
    with open(path + ".tmp", "w") as f:
        if lines:  # one record per line keeps diffs and partial reads easy
            f.write("[\n" + ",\n".join(json.dumps(t, separators=(",", ":")) for t in obj) + "\n]\n")
        else:
            json.dump(obj, f, separators=(",", ":"))
    os.replace(path + ".tmp", path)


# ---------------------------------------------------------------- members
def covers(mt, f):
    """Does a match rule ({last, first?, state?}) pick out this House index entry? A two-letter state
    matches any of its districts; a seat such as 'CA17' matches only itself."""
    import members as M
    if M.fold(f["last"]) != M.fold(mt["last"]):
        return False
    if mt.get("first") and not f["first"].lower().startswith(mt["first"].lower()):
        return False
    st, fs = (mt.get("state") or "").upper(), (f.get("state") or "").upper()
    return not st or (fs == st if len(st) > 2 else fs.startswith(st))


def rules(inv):
    return [inv["match"]] + inv.get("alsoMatch", [])


def congress_members(cfg, book, index, search, year, today, errors):
    """Every member who has filed a Periodic Transaction Report since cfg["houseAll"]["since"] (House) or
    cfg["senateAll"]["since"] (Senate): the list of members is refreshed weekly, new filers are found in
    the House index and the Senate's search and tied to a member, and each one not already in
    investors.json becomes an investor. Returns (auto investors, {investor id: member facts})."""
    import members as M
    if M.stale(book, today):
        try:
            M.refresh(book, M.fetch_roster(), today)
        except Exception as e:
            errors.append(f"List of members of Congress (kept the copy from {book.get('asOf') or 'never'}): {e}")
    configured = cfg["investors"]
    house_all, senate_all = cfg.get("houseAll"), cfg.get("senateAll")
    if house_all:
        filers = {}
        for y in range(max(house_all["since"], year - 1), year + 1):
            for f in index(y) or []:
                if f["type"] == "P" and f["last"] and f["state"]:
                    filers.setdefault((f["last"], f["state"].upper()), f["first"])
        M.link_filers(book, filers)
    if senate_all:
        reps = search(dt.date(max(senate_all["since"], year - 1), 1, 1))
        if reps is not None:
            M.link_senators(book, {efd_key(r) for r in reps if "senator" in r["office"].lower()})
    M.merge_orphans(book)
    if any(m.get("chamber") in ("house", "senate") and not m.get("bioguide") and not m.get("looked") for m in book["members"]):
        try:   # filers who had left office before this list was started: party and name from past members
            M.fill_former(book, M.fetch_roster(M.HISTORY_URL))
        except Exception as e:
            errors.append(f"List of past members of Congress: {e}")
    keys, efd = {}, set()
    for m in book["members"]:
        for k in m.get("fd", []):
            keys[tuple(k[:2])] = k[2] if len(k) > 2 else ""
        efd.update(tuple(k) for k in m.get("efd", []))
    keys_of = {inv["id"]: {k for k, first in keys.items()
                           if any(covers(mt, {"last": k[0], "state": k[1], "first": first}) for mt in rules(inv))}
               for inv in configured if uses(inv, "house_ptr")}
    efd_of = {inv["id"]: {k for k in efd if any(sen_covers(mt, k) for mt in sen_rules(inv))}
              for inv in configured if uses(inv, "senate_ptr")}
    ids = {i["id"] for i in configured}
    M.link_configured(book, configured, keys_of, efd_of)
    M.assign_ids(book, ids)
    auto = M.auto_investors(book, ids, set().union(*keys_of.values()) if keys_of else set(),
                            house_all["since"] if house_all else year, house_all.get("group", "house") if house_all else "house",
                            covered_efd=set().union(*efd_of.values()) if efd_of else set(),
                            senate={"since": senate_all["since"], "group": senate_all.get("group", "senate")} if senate_all else None
                            ) if house_all or senate_all else []
    if not house_all:   # Senate only: leave House filers to investors.json
        auto = [i for i in auto if uses(i, "senate_ptr")]
        for i in auto:
            if i["source"] == "house_ptr":
                i.pop("match"); i.pop("alsoMatch", None); i.pop("alsoSources", None)
                i["source"], i["match"] = "senate_ptr", dict(i["senateMatch"][0])
    return auto, {m["id"]: M.facts(m) for m in book["members"] if m.get("id")}


def rank_congress(investors):
    """Each member's place in Congress (House and Senate together) by trades in reports filed in the
    last 12 months (ties share a place)."""
    counted = [m for m in investors if m.get("chamber") in ("house", "senate") and (m.get("active") or {}).get("trades")]
    counts = sorted((m["active"]["trades"] for m in counted), reverse=True)
    for m in investors:
        m.pop("rank", None)
    for m in counted:
        m["rank"] = {"active": counts.index(m["active"]["trades"]) + 1, "of": len(counted)}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--config", default=os.path.join(here, "investors.json"))
    ap.add_argument("--data-dir", default=os.path.join(here, "..", "site", "data"))
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--no-perf", action="store_true", help="skip the price download and performance estimate")
    ap.add_argument("--only", help="update only these investor ids, comma-separated (others keep their data)")
    a = ap.parse_args()

    import members as M
    cfg = json.load(open(a.config))
    os.makedirs(a.data_dir, exist_ok=True)
    mpath = os.path.join(a.data_dir, "meta.json")
    dpath = os.path.join(a.data_dir, "docs.json")
    bpath = os.path.join(a.data_dir, "members.json")
    meta = json.load(open(mpath)) if os.path.exists(mpath) and not a.full else {}
    if meta.get("sourceVersion") != SOURCE_VERSION:
        meta = {}
    now = dt.datetime.now(dt.timezone.utc)
    year = now.year
    try:
        from zoneinfo import ZoneInfo
        local_today = now.astimezone(ZoneInfo("America/New_York")).date()
    except Exception:
        local_today = now.date()
    errors, new_docs = [], []

    indexes = {}

    def index(y):
        """The House index for a year, downloaded once per run (None when it can't be fetched)."""
        if y not in indexes:
            try:
                indexes[y] = house_index(y)
            except Exception as e:
                errors.append(f"House index {y}: {e}")
                indexes[y] = None
        return indexes[y]

    import senate
    sc, searches = senate.Client(), {}

    def sen_search(start):
        """Senate reports filed from start to today, searched once per run (None when the search fails)."""
        wider = [d for d, r in searches.items() if d <= start and r is not None]
        if wider:
            return [r for r in searches[min(wider)] if r["filed"] >= start.isoformat()]
        try:
            searches[start] = sc.search_ptrs(start, now.date())
        except Exception as e:
            errors.append(f"Senate disclosures search: {e}")
            searches[start] = None
        return searches[start]

    book = M.load(bpath)
    book_before = json.dumps(book, sort_keys=True)
    auto, facts = congress_members(cfg, book, index, sen_search, year, local_today, errors)
    every = cfg["investors"] + auto

    # Trades live in one file per investor; trades.json is the older single file, read once to migrate.
    trades, legacy = [], os.path.join(a.data_dir, "trades.json")
    if meta and os.path.exists(legacy):
        trades = [t for t in json.load(open(legacy))
                  if not os.path.exists(os.path.join(a.data_dir, f"trades-{t['investor']}.json"))]
    for inv in every:
        tp = os.path.join(a.data_dir, f"trades-{inv['id']}.json")
        if meta and os.path.exists(tp):
            trades.extend(json.load(open(tp)))
    # Which reports have been read: docs.json (meta.json held them before it grew too large)
    old_docs = (json.load(open(dpath)) if os.path.exists(dpath) else meta.get("docs", [])) if meta else []
    docs = {d["docId"]: d for d in old_docs}
    docs_before = json.dumps(sorted(docs.values(), key=lambda d: d["docId"]), sort_keys=True)
    before_ids = {t["id"] for t in trades}
    by_inv = {}
    for t in trades:
        by_inv.setdefault(t["investor"], []).append(t)
    before = {i["id"]: snapshot(by_inv.get(i["id"], [])) for i in every}

    only = {x.strip() for x in (a.only or "").split(",") if x.strip()}
    chosen = [i for i in every if not only or i["id"] in only]
    house = [i for i in chosen if uses(i, "house_ptr")]
    known_ids = {i["id"] for i in every}
    docs = {k: d for k, d in docs.items() if d["investor"] in known_ids}   # investors taken off the list
    have = {d["investor"] for d in docs.values()}
    first = {i["id"]: (year - 1 if i["id"] in have else i.get("since", year)) for i in house}  # new investors: full history
    years = range(min(first.values(), default=year), year + 1) if house else []
    can_ocr = ocr_ready()
    tickers = Tickers(errors)
    for y in years:
        ix = index(y)
        if ix is None:
            continue
        by_last = {}
        for f in ix:
            if f["type"] == "P":
                by_last.setdefault(M.fold(f["last"]), []).append(f)
        for inv in house:
            if y < max(inv.get("since", 0), first[inv["id"]]):
                continue
            mine = {f["docId"]: f for mt in rules(inv) for f in by_last.get(M.fold(mt["last"]), []) if covers(mt, f)}
            for f in sorted(mine.values(), key=lambda f: (f["filed"], f["docId"])):
                old = docs.get(f["docId"])
                if old and not (can_ocr and old.get("status") == "no_text" and old.get("ocrTried") != OCR_VERSION):
                    continue
                doc = {"docId": f["docId"], "investor": inv["id"], "year": f["year"],
                       "filed": iso(f["filed"]) and f["filed"]}
                try:
                    pdf = get(f"{HOUSE}/ptr-pdfs/{f['year']}/{f['docId']}.pdf")
                    txt = pdf_text(pdf)
                    time.sleep(0.4)
                    if len(txt.strip()) < 200:  # a scan of a paper report
                        rows, problems = ocr_rows(pdf, f["filed"]) if can_ocr else (None, [])
                        if can_ocr:
                            doc["ocrTried"] = OCR_VERSION   # a scan OCR can't read is retried only when OCR changes
                        got = [finish_ocr(enrich(r, inv, doc, False), r, tickers) for r in rows or []]
                        doc["status"] = "ocr" if got else "no_text"
                        if not got and can_ocr and nothing_to_report(pdf):
                            doc["status"] = "empty"   # a monthly form that says "Nothing to report"
                        if got:
                            doc["unsure"] = sum(1 for t in got if t["unsure"])
                        if problems:
                            doc["ocrProblems"] = problems[:5]
                    else:
                        rows = parse_report(txt)
                        mangled = is_mangled(txt)
                        got = [enrich(r, inv, doc, mangled) for r in rows]
                        expected = len(re.findall(rf"{DATE}\s+{DATE}", txt))
                        doc["status"] = "ok" if got and len(got) == expected else "check"
                    doc["trades"] = len(got)
                    trades = [t for t in trades if t.get("docId") != doc["docId"]]
                    for n, t in enumerate(got):
                        t["id"] = f"{doc['docId']}-{n + 1}"
                    trades.extend(got)
                except Exception as e:
                    doc["status"], doc["trades"] = "error", 0
                    errors.append(f"Filing {f['docId']} ({inv['name']}): {e}")
                doc["filed"] = iso(f["filed"])
                if doc["status"] != "error":
                    docs[doc["docId"]] = doc
                new_docs.append(doc["docId"])

    senators = [i for i in chosen if uses(i, "senate_ptr")]
    if senators:
        try:
            run_senate(senators, docs, trades, tickers, errors, new_docs, year, sc, sen_search, can_ocr)
        except Exception as e:
            errors.append(f"Senate disclosures: {e}")

    targets = {}
    for inv in chosen:
        if inv["source"] == "sec_13f":
            try:
                t = run_sec(inv, a.data_dir, docs, trades, tickers, errors, new_docs)
                if t:
                    targets[inv["id"]] = t
            except Exception as e:
                errors.append(f"{inv['name']}: {e}")

    trans = load_transcriptions(os.path.join(here, "transcriptions.json"), errors)
    apply_transcriptions(trans, docs, trades, errors)
    trades = [t for t in trades if t["investor"] in known_ids]
    if meta.get("matchVersion") != MATCH_VERSION:
        rematch(trades, tickers)
    by_inv = {}
    for t in trades:
        by_inv.setdefault(t["investor"], []).append(t)
    for mine in by_inv.values():  # each investor's reports keep their own spellings
        for _ in range(2):  # second pass settles names that the first pass linked to a ticker
            canonical_names(mine, cfg.get("tickerAliases", {}))
    link_amendments(trades)
    apply_withdrawals(trans, docs, trades, errors)
    trades.sort(key=lambda t: (t["txDate"] or "", t["filed"] or "", t["id"]), reverse=True)
    by_inv = {}
    for t in trades:
        by_inv.setdefault(t["investor"], []).append(t)

    investors, changed_ids, written = [], [], []
    docs_of = {}
    for d in docs.values():
        docs_of.setdefault(d["investor"], []).append(d)
    for inv in every:
        mine = by_inv.get(inv["id"], [])
        tp = os.path.join(a.data_dir, f"trades-{inv['id']}.json")
        if snapshot(mine) != before.get(inv["id"]):
            changed_ids.append(inv["id"])
        if inv["id"] in changed_ids or not os.path.exists(tp):
            written.append(inv["id"])
            write_json(tp, [slim(t) for t in mine], lines=True)
        mdocs = docs_of.get(inv["id"], [])
        live = [t for t in mine if not t.get("supersededBy")]
        investors.append({k: inv[k] for k in ("id", "name", "role", "source", "note", "group", "short", "form4") if k in inv}
                         | facts.get(inv["id"], {}) | {
            "trades": len(mine),
            "filings": sum(1 for d in mdocs if d.get("status") != "other") + len({t["docId"] for t in mine if t.get("source") == "13f"}),
            "lastFiled": max([d["filed"] for d in mdocs if d.get("status") != "other" and d.get("filed")]
                             + [t["filed"] for t in mine if t.get("filed")], default=None),
            "lastTrade": max((t["txDate"] for t in live if t["txDate"]), default=None),
            "unreadFilings": [d for d in mdocs if d.get("status") in ("no_text", "check", "error")],
            "ocrFilings": sum(1 for d in mdocs if d.get("status") == "ocr"),
            "transcribedFilings": sum(1 for d in mdocs if d.get("transcribed")),
            "ocrTrades": sum(1 for t in live if t.get("ocr")),
        })
    in_list = {i["id"] for i in every}
    whole = {c for c, k in (("house", "houseAll"), ("senate", "senateAll")) if cfg.get(k)}
    others = sorted(({"name": m["name"], "party": m.get("party"), "seat": M.seat(m), "chamber": m["chamber"]} for m in book["members"]
                     if m.get("chamber") in whole and m.get("inOffice") and m.get("id") not in in_list),
                    key=lambda m: (m["seat"][:2], m["chamber"] != "senate", m["name"]))
    since_all = min((cfg[k]["since"] for k in ("houseAll", "senateAll") if cfg.get(k)), default=None)
    old_meta = meta
    meta = {
        "sourceVersion": SOURCE_VERSION,
        "matchVersion": MATCH_VERSION,
        "checkedAt": now.isoformat(timespec="seconds"),
        "schedule": cfg.get("schedule", ""),
        "lastChangedAt": now.isoformat(timespec="seconds") if changed_ids else old_meta.get("lastChangedAt", now.isoformat(timespec="seconds")),
        "groups": cfg.get("groups", []),
        "investors": investors,
        # members serving now with no trade reports in the period covered (so all of Congress can be listed)
        "others": {"since": f"{since_all}-01-01", "members": others} if whole else None,
        "membersAsOf": book.get("asOf"),
        "sources": [s for s in SOURCES if any(uses(i, s["id"]) for i in every)],
        "errors": errors,
    }
    meta = {k: v for k, v in meta.items() if v is not None}
    docs_now = sorted(docs.values(), key=lambda d: d["docId"])
    extra_files = []
    if json.dumps(docs_now, sort_keys=True) != docs_before or not os.path.exists(dpath):
        write_json(dpath, docs_now, lines=True)
        extra_files.append("docs.json")
    M.save(bpath, book)
    if json.dumps(book, sort_keys=True) != book_before:
        extra_files.append("members.json")
    write_json(mpath, meta)
    if os.path.exists(legacy) and all(os.path.exists(os.path.join(a.data_dir, f"trades-{i['id']}.json")) for i in every):
        os.remove(legacy)  # migrated
    perf_summary, timing_summary = None, {}
    if not a.no_perf:
        import perf  # prices for the performance estimate; any failure here leaves the trade data alone
        import timing
        log = lambda m: print(m, file=sys.stderr)
        try:
            # Worked out again only for members whose trades changed, or once a new trading day has closed
            # (each estimate runs to the latest final daily close), or when there is no estimate yet
            # (or the timing file is missing or from an older timing.py).
            latest = perf.latest_bar(log)
            due = {i["id"] for i in chosen if i["id"] in changed_ids or i["id"] in targets
                   or (latest and (perf.as_of(os.path.join(a.data_dir, f"perf-{i['id']}.json")) or "") < latest)
                   or not timing.current(os.path.join(a.data_dir, f"timing-{i['id']}.json"))}
            perf_summary = perf.write_all([t for i in due for t in by_inv.get(i, [])], a.data_dir, log=log,
                                          targets={k: v for k, v in targets.items() if k in due},
                                          timing_summary=timing_summary)
        except Exception as e:
            perf_summary = {"error": str(e)}
    # the menu is ordered by these, so they are refreshed for every member on every run
    year_ago = (local_today - dt.timedelta(days=365)).isoformat()
    import timing
    for m in meta["investors"]:
        m.pop("beat", None)
        # how well timed their trades were, since the whole House and Senate are tracked (the same span for all)
        m.pop("timing", None)
        tf = timing.load(os.path.join(a.data_dir, f"timing-{m['id']}.json"))
        if tf:
            m["timing"] = timing.summary(tf, since=f"{since_all}-01-01" if since_all else None)
        # perf false: no estimate file (no priced stock trades), so the page doesn't ask for one
        m["perf"] = os.path.exists(os.path.join(a.data_dir, f"perf-{m['id']}.json"))
        b = beat_summary(os.path.join(a.data_dir, f"perf-{m['id']}.json"), local_today)
        if b:
            m["beat"] = b
        # trades in reports filed in the last 12 months (amended ones counted once): the menu's "most active"
        m["active"] = {"since": year_ago, "trades": sum(1 for t in by_inv.get(m["id"], []) if not t.get("supersededBy")
                                                        and year_ago < (t.get("filed") or "") <= local_today.isoformat())}
    rank_congress(meta["investors"])
    write_json(mpath, meta)
    fresh_trades = [t for t in trades if t["id"] not in before_ids and not t.get("supersededBy")]
    new_trades = len(fresh_trades)
    names = {i["id"]: i.get("short") or i["name"] for i in every}
    newest = sorted(fresh_trades, key=lambda t: (t.get("filed") or "", t.get("txDate") or ""), reverse=True)[:20]
    print(json.dumps({"new_filings": len(new_docs), "new_trades": new_trades, "trades_changed": changed_ids,
                      "newest": [{"investor": names.get(t["investor"], t["investor"]), "ticker": t.get("ticker") or t["asset"][:24],
                                  "trade": t.get("change") or t["action"], "amount": t.get("amountText"),
                                  "date": t.get("quarter") or t.get("txDate"), "filed": t.get("filed")} for t in newest],
                      "files": ["meta.json"] + extra_files + [f"trades-{i}.json" for i in written]
                               + [f"holdings-{i}.json" for i in targets]
                               + [f"perf-{i}.json" for i, v in (perf_summary or {}).items() if isinstance(v, dict) and "error" not in v]
                               + [f"timing-{i}.json" for i, v in timing_summary.items() if isinstance(v, int)],
                      "errors": errors, "performance": perf_summary,
                      "timing": {"members": sum(1 for v in timing_summary.values() if isinstance(v, int)),
                                 "errors": {i: v["error"] for i, v in timing_summary.items() if isinstance(v, dict)}}}))
    return 1 if errors and not docs else 0


SOURCES = [
    {"id": "house_ptr", "name": "Clerk of the U.S. House, Periodic Transaction Reports",
     "url": "https://disclosures-clerk.house.gov/FinancialDisclosure"},
    {"id": "senate_ptr", "name": "U.S. Senate Electronic Financial Disclosures, Periodic Transaction Reports",
     "url": "https://efdsearch.senate.gov/search/"},
    {"id": "sec_13f", "name": "SEC EDGAR: 13F holdings reports and Form 4",
     "url": "https://www.sec.gov/edgar/search/"},
]


if __name__ == "__main__":
    sys.exit(main())
