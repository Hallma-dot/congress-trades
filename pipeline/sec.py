"""SEC EDGAR helpers: requests that follow the SEC's fair-access rules, and the SEC's list of
company names and tickers, used to find the ticker of a security named only by its company.

The SEC asks automated clients to name a contact in the User-Agent header. Set it in the
SEC_CONTACT environment variable (an email address); it is not stored in any file here.
"""
import bisect, difflib, json, os, re, time, urllib.error, urllib.request

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
_last = [0.0]


def user_agent():
    contact = os.environ.get("SEC_CONTACT", "").strip()
    if not contact:
        raise RuntimeError("set SEC_CONTACT to a contact email: the SEC requires one in the User-Agent")
    return f"investor-trade-tracker/1.0 {contact}"


def get(url, tries=4):
    """GET from sec.gov, at most about 6 requests a second (the SEC's limit is 10)."""
    for i in range(tries):
        wait = _last[0] + 0.17 - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            rq = urllib.request.Request(url, headers={"User-Agent": user_agent(), "Accept-Encoding": "identity"})
            with urllib.request.urlopen(rq, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or i == tries - 1:
                raise
        except Exception:
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))


# ---------------------------------------------------------------- names to tickers
DROP = {"CMN", "CMIN", "CMMN", "CVMN", "CVMIN", "CVIN", "CN", "VN", "COMMON", "STOCK", "SHARES", "SHS", "ORD",
        "ORDINARY", "ADR", "ADS", "SPONSORED", "SPON", "NEW", "THE", "CL", "INC", "INCORPORATED", "CORP",
        "CORPORATION", "CO", "COMPANY", "COMPARY", "LTD", "LIMITED", "PLC", "HOLDINGS", "HOLDING", "HLDGS",
        "NV", "SA", "AG", "SE", "LP", "LLC", "GROUP", "DE", "DEL", "ING", "NC", "IN", "CLASS", "COMPANIES", "REIT",
        "UNSPONSORED"}
LONG_DROP = [w for w in DROP if len(w) >= 7]
# Abbreviations in the SEC's list of 13(f) securities.
ABBREV = {"FINL": "FINANCIAL", "SVCS": "SERVICES", "INTL": "INTERNATIONAL", "PETE": "PETROLEUM", "WHSL": "WHOLESALE",
          "MFG": "MANUFACTURING", "INDS": "INDUSTRIES", "CAP": "CAPITAL", "CONTL": "CONTINENTAL", "AIRLS": "AIRLINES",
          "MTRS": "MOTORS", "BK": "BANK", "PAC": "PACIFIC", "COS": "COMPANIES", "AMER": "AMERICA", "TECHNOLOGIES": "TECHNOLOGIES",
          "SYS": "SYSTEMS", "COMMUNICATIO": "COMMUNICATIONS", "PHARMACEUTICALS": "PHARMACEUTICALS", "HLDG": "HOLDING",
          "MGMT": "MANAGEMENT", "TR": "TRUST", "RES": "RESOURCES", "ENTMT": "ENTERTAINMENT", "PPTYS": "PROPERTIES",
          "INTLINC": "INTERNATIONAL", "APT": "APARTMENT", "CMNTYS": "COMMUNITIES", "CMNTY": "COMMUNITY"}
OCR_FIX = str.maketrans({"0": "O", "1": "I", "5": "S", "8": "B", "7": "Z", "|": "I", "$": "S"})
CLASS_RX = re.compile(r"\bCLASS\s*([A-C8])\b|\bCL\s+([A-C])\b")
# Share classes whose tickers don't end in the class letter.
CLASS_TICKER = {("GOOGL", "C"): "GOOG", ("GOOG", "A"): "GOOGL"}
OPTIONISH = re.compile(r"\b(PUT|CALL|EXP|EURO|STRIKE|OPTIONS?|NOTES?|LINKED|BONDS?|TREASURY)\b", re.I)
# Words a broker adds after a company's name that the SEC's list leaves out ('Sempra Energy' for SEMPRA).
TAIL = {"INTERNATIONAL", "STORES", "ENERGY", "INDUSTRIES"}
# Suffixes OCR glues to the last word ('Jabilinc', 'Eaton Corp Plccmn', 'Zoetis Inc Cmnclassa').
GLUED = re.compile(r"(?:INC|CORP|PLC|LTD|CMN|CMIN|COM|CLASS[A-C]?|CL[A-C])+$")


def droppable(w, last):
    """Corporate suffixes and brokers' 'CMN' (common stock), including OCR misreadings of them."""
    if w in DROP or w.startswith("HLDG"):
        return True
    if last and (len(w) == 1 or re.fullmatch(r"C[A-Z]{0,3}N", w)):   # CMN read as CIIN, CHIN, CAIN...
        return True
    if len(w) >= 4 and any(d.startswith(w) or difflib.SequenceMatcher(None, w, d).ratio() >= 0.8 for d in LONG_DROP):
        return True   # INCORPORA, CORPORATIGN
    return False


def words_of(name, ocr=False):
    s = re.sub(r"\([^)]*\)", " ", name.upper())   # 'Caterpillar Inc (Delaware)', 'Clorox Co (The)'
    s = re.sub(r"(?<=\w)\s+COM(MON)?\b.*$", "", s)   # 'Intel Corp Com Usd0.001'
    if ocr:
        s = s.translate(OCR_FIX)
    s = re.sub(r"\bPUBLIC\s+LIM\w*(\s+COMP\w*)?", " PLC ", s)   # 'Medtronic Public Limited Compa(ny)'
    s = CLASS_RX.sub(" ", s).replace("&", " AND ")
    s = re.sub(r"[.'’]", "", s)
    words = [ABBREV.get(w, w) for w in re.split(r"[^A-Z0-9]+", s) if w]
    while words and droppable(words[-1], True):
        words.pop()
    return [w for w in words if not droppable(w, False)]


def key(name, ocr=False):
    return "".join(words_of(name, ocr))


def class_of(name):
    m = CLASS_RX.search(name.upper())
    c = m and (m.group(1) or m.group(2))
    return {"8": "B"}.get(c, c) if c else None


SMALL_WORDS = {"INC", "CO", "AND", "THE", "OF", "COM", "LTD", "PLC", "NEW", "TWO", "ONE", "OIL", "GAS", "AIR", "BIO",
               "BAY", "SUN", "BIG", "RED", "PRO", "FOR", "ON", "IN", "AT", "BY", "TO", "CAR", "BOX", "SEA", "ART"}


ACRONYMS = {"IBM", "CME", "AIG", "AES", "EOG", "UPS", "ADP", "AMC", "CSX", "ETF", "REIT", "BNY", "PNC", "SPY", "USA",
            "AMD", "CVS", "DTE", "ESG", "ICE", "KLA", "NXP", "ON", "PPG", "UBS", "AXA", "BHP", "ABB", "SAP"}


def tidy_title(t):
    """'MICRON TECHNOLOGY INC' -> 'Micron Technology Inc'; mixed-case titles are kept as they are."""
    t = re.sub(r"\s*/[A-Za-z]{2,4}/?\s*$", "", t).strip()   # 'Marriott International Inc /MD/'
    if t != t.upper():
        return t
    out = []
    for w in t.split():
        letters = re.sub(r"[^A-Z]", "", w)
        if not letters:
            out.append(w)
        elif "&" in w or (letters not in SMALL_WORDS and (len(letters) <= 2 or (
                len(letters) == 3 and (not re.search(r"[AEIOU]", letters) or letters in ACRONYMS)))):
            out.append(w)
        elif out and letters in ("OF", "AND", "THE", "FOR", "IN", "ON", "AT", "BY", "TO"):
            out.append(w.lower())
        else:
            w = w[0] + w[1:].lower()
            w = re.sub(r"(?<=[-/])[a-z]|(?<=^Mc)[a-z]", lambda m: m.group(0).upper(), w)
            out.append(w)
    return " ".join(out)


class Matcher:
    """Find the ticker for a company name, including names read by OCR with a few wrong letters."""

    def __init__(self, entries):
        self.by_key, self.by_sorted, self.cik_tickers, self.title = {}, {}, {}, {}
        for e in entries:  # the SEC lists each company's main ticker first
            self.cik_tickers.setdefault(e["cik_str"], []).append(e["ticker"])
            self.title.setdefault(e["cik_str"], e["title"])
            w = words_of(e["title"])
            if w:
                self.by_key.setdefault("".join(w), e["cik_str"])
                self.by_sorted.setdefault("".join(sorted(w)), e["cik_str"])
        self.keys = sorted(self.by_key)

    @classmethod
    def load(cls, cache=None):
        """From the SEC (needs SEC_CONTACT), or from a cached copy of company_tickers.json."""
        if cache and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 7 * 86400:
            data = json.load(open(cache))
        else:
            data = json.loads(get(TICKERS_URL))
            if cache:
                with open(cache, "w") as f:
                    json.dump(data, f)
        return cls(list(data.values()) if isinstance(data, dict) else data)

    def _pick(self, cik, name):
        ts = self.cik_tickers[cik]
        c = class_of(name)
        if c:
            for t in ts:
                if t.endswith(("-" + c, "." + c)):
                    return t
            if (ts[0], c) in CLASS_TICKER:
                return CLASS_TICKER[(ts[0], c)]
        return ts[0]

    def title_of(self, ticker):
        for cik, ts in self.cik_tickers.items():
            if ticker in ts:
                return tidy_title(self.title[cik])
        return None

    def _hit(self, cik, name, exact):
        t = self.title[cik]
        return self._pick(cik, name), tidy_title(t), exact, t != t.upper()

    def match(self, name, ocr=False):
        """(ticker, company title, exact?, title in mixed case?) or None.
        Fuzzy matches must be close and clearly the best."""
        if not name or OPTIONISH.search(name):
            return None
        for k in dict.fromkeys([key(name), key(name, ocr=True)] if ocr else [key(name)]):
            if len(k) >= 2 and k in self.by_key:
                cik = self.by_key[k]
                return self._hit(cik, name, True)
        inits = re.match(r"\s*([A-Z])\.\s?([A-Z])\.\s+(.+)$", name)   # 'D.R. Horton', filed by the SEC as 'HORTON D R'
        if inits:
            k = key(inits.group(3))
            if len(k) >= 4 and k in self.by_key:
                return self._hit(self.by_key[k], name, True)
        w = words_of(name)
        ks = "".join(sorted(w))
        if len(w) > 1 and ks in self.by_sorted:   # 'Charles Schwab' for 'SCHWAB CHARLES CORP'
            cik = self.by_sorted[ks]
            return self._hit(cik, name, True)
        if not ocr:
            return None
        k = key(name, ocr=True)
        g = GLUED.sub("", k)
        if g != k and len(g) >= 5 and g in self.by_key:
            return self._hit(self.by_key[g], name, False)
        w = words_of(name, ocr=True)
        while len(w) > 1 and w[-1] in TAIL:
            w.pop()
            t = "".join(w)
            if len(t) >= 6 and t in self.by_key:
                return self._hit(self.by_key[t], name, False)
        if len(k) < 6:
            return None
        if len(k) >= 10:   # a name cut short: 'Take-Two Interactive' for '... Interactive Software'
            i = bisect.bisect_left(self.keys, k)
            starts = []
            while i < len(self.keys) and self.keys[i].startswith(k) and len(starts) < 2:
                starts.append(self.keys[i]); i += 1
            if len(starts) == 1:
                cik = self.by_key[starts[0]]
                return self._hit(cik, name, False)
        near = difflib.get_close_matches(k, self.keys, n=3, cutoff=0.86)
        if not near:
            return None
        best = difflib.SequenceMatcher(None, k, near[0]).ratio()
        ciks = {self.by_key[n] for n in near}
        if len(ciks) > 1:
            second = max(difflib.SequenceMatcher(None, k, n).ratio() for n in near if self.by_key[n] != self.by_key[near[0]])
            if best - second < 0.04:
                return None
        cik = self.by_key[near[0]]
        return self._hit(cik, name, False)


def ocr_name(raw):
    """An OCR'd security name without the broker's 'CMN' (common stock) or stray marks, in title case."""
    words = raw.split()
    while words and ((len(words[-1]) == 1 and not (len(words) > 1 and words[-2].upper() == "CLASS"))
                     or re.fullmatch(r"C[A-Za-z]{0,3}N|COMMON|coun", words[-1])):
        words.pop()
    return tidy_title(" ".join(words) or raw)
