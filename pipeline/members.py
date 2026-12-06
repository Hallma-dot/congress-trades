"""Members of Congress: who they are (name, party, state, district), and which members file Periodic
Transaction Reports (House or Senate), so every filer can be tracked without listing them by hand.

The list of members comes from the congress-legislators project (github.com/unitedstates/congress-legislators,
public domain), refreshed weekly. It is kept in data/members.json, which also remembers members
who have left office (with the party they had), so their reports stay labelled.
"""
import datetime as dt, json, os, re, unicodedata, urllib.request

ROSTER_URL = "https://raw.githubusercontent.com/unitedstates/congress-legislators/gh-pages/legislators-current.json"
HISTORY_URL = "https://raw.githubusercontent.com/unitedstates/congress-legislators/gh-pages/legislators-historical.json"
UA = "investor-trade-tracker/1.0 (public disclosure research)"
SEATS_SINCE = "2023-01-01"   # House seats held since then are kept for senators (their House reports)
REFRESH_DAYS = 7
BOOK_VERSION = 2   # bump when refresh() keeps something new, to refresh the list on the next run
PARTY = {"Democrat": "D", "Republican": "R", "Independent": "I", "Libertarian": "L"}
STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho",
    "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas",
    "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia", "PR": "Puerto Rico", "GU": "Guam",
    "VI": "U.S. Virgin Islands", "AS": "American Samoa", "MP": "Northern Mariana Islands"}
TERRITORIES = {"DC", "PR", "GU", "VI", "AS", "MP"}


def fold(s):
    """Lower-case ASCII letters only: 'Velázquez' -> 'velazquez', 'McClain Delaney' -> 'mcclaindelaney'."""
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower())


def slug(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    words = [w for w in re.split(r"[^a-z0-9]+", s) if w and w not in ("jr", "sr", "ii", "iii", "iv")]
    return "-".join(words)


def display_name(n):
    """The name a member goes by, from the official one: 'Charles J. "Chuck" Fleischmann' -> 'Chuck Fleischmann',
    'H. Morgan Griffith' -> 'Morgan Griffith', 'Marjorie Taylor Greene' stays as it is."""
    full = (n.get("official_full") or "").replace(",", "")
    if not full:
        first = n.get("nickname") or n.get("first", "")
        if first.endswith(".") and n.get("middle") and not n["middle"].endswith("."):
            first = n["middle"]
        name = f"{first} {n.get('last', '')}".strip()
        return f"{name} {n['suffix']}" if n.get("suffix") else name
    nick = re.search(r'"([^"]+)"\s*', full)
    if nick:
        full = nick.group(1) + " " + full[nick.end():]
    words = [w for w in full.split() if not re.fullmatch(r"[A-Z]\.", w)]
    if n.get("nickname") and words and words[0] == n.get("first"):   # 'Bradley Scott Schneider' -> 'Brad Schneider'
        last = n.get("last", "").split()
        tail = words[-len(last) - (1 if n.get("suffix") else 0):] if last and words[-len(last) - (1 if n.get("suffix") else 0):][:len(last)] == last else words[1:]
        words = [n["nickname"]] + tail
    return " ".join(words)


def fd_name(first, last):
    """A name from the House index: 'Charles J. "Chuck"', 'Fleischmann' -> 'Chuck Fleischmann'."""
    nick = re.search(r'"([^"]+)"', first)
    f = nick.group(1) if nick else (re.sub(r"\b(Mr|Mrs|Ms|Dr|Hon)\b\.?", "", first).split() or [""])[0]
    return f"{f} {last}".strip()


def fetch_roster(url=ROSTER_URL):
    rq = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(rq, timeout=120) as r:
        return json.load(r)


def same_last(a, b, loose=False):
    """'Delaney' and 'McClain Delaney' are the same member when the seat already agrees (loose)."""
    a, b = fold(a), fold(b)
    return bool(a and b) and (a == b or (loose and (a.endswith(b) or b.endswith(a))))


def given(n):
    """The first names a member may file under: first, nickname and middle ('Marion', 'Mike', 'Michael')."""
    return [x for x in (n.get("first"), n.get("nickname"), n.get("middle")) if x]


# common short forms, for a first name filed in full ('William F') when the list has the short one ('Bill')
NICKNAMES = {
    "william": "bill billy will", "james": "jim jimmy jamie", "thomas": "tom tommy", "michael": "mike mick",
    "david": "dave", "robert": "bob bobby rob", "richard": "rick dick rich", "charles": "chuck charlie",
    "edward": "ed ted", "theodore": "ted", "joseph": "joe", "john": "jack", "christopher": "chris",
    "daniel": "dan danny", "steven": "steve", "stephen": "steve", "anthony": "tony", "kenneth": "ken",
    "timothy": "tim", "patrick": "pat", "gregory": "greg", "jeffrey": "jeff", "benjamin": "ben",
    "nicholas": "nick", "gerald": "jerry", "jerome": "jerry", "lawrence": "larry", "ronald": "ron",
    "donald": "don", "douglas": "doug", "andrew": "andy drew", "alexander": "alex", "samuel": "sam",
    "matthew": "matt", "peter": "pete", "bernardo": "bernie", "bernard": "bernie", "frederick": "fred",
    "margaret": "maggie peggy", "elizabeth": "liz beth betsy", "katherine": "katie kate kathy",
    "catherine": "cathy kate", "patricia": "patty pat", "deborah": "debbie deb", "susan": "sue"}
FORMAL = {}
for _f, _ns in NICKNAMES.items():
    for _n in _ns.split():
        FORMAL.setdefault(_n, set()).add(_f)


def given_ok(m, first):
    """Does a first name as filed ('A. Mitchell', 'Thomas H', 'BERNIE') fit the member's names?"""
    words = [fold(w) for w in re.split(r"[\s.,]+", first or "") if len(fold(w)) > 1]
    names = [fold(x) for x in m.get("given", []) if fold(x)]
    if not names:
        return True
    same = lambda a, b: a.startswith(b) or b.startswith(a) or bool(({a} | FORMAL.get(a, set())) & ({b} | FORMAL.get(b, set())))
    return any(same(a, b) for a in words for b in names)


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"asOf": None, "members": []}


def stale(book, today):
    return (book.get("v") != BOOK_VERSION or not book.get("asOf")
            or (today - dt.date.fromisoformat(book["asOf"])).days >= REFRESH_DAYS)


def refresh(book, roster, today):
    """Bring the book up to date with the current members: new ones added, everyone's party and seat
    refreshed, and those no longer serving marked as former (keeping what was known about them)."""
    by_bio = {m["bioguide"]: m for m in book["members"] if m.get("bioguide")}
    current = set()
    for r in roster:
        t = r["terms"][-1]
        if t["type"] not in ("rep", "sen"):
            continue
        bio = r["id"]["bioguide"]
        current.add(bio)
        m = by_bio.get(bio)
        if not m:
            m = {"bioguide": bio}
            book["members"].append(m)
            by_bio[bio] = m
        m.update({"name": display_name(r["name"]), "last": r["name"]["last"], "chamber": "house" if t["type"] == "rep" else "senate",
                  "state": t["state"], "party": PARTY.get(t.get("party"), (t.get("party") or "?")[:1]), "inOffice": True,
                  "given": given(r["name"])})
        if t["type"] == "rep":
            m["district"] = int(t.get("district") or 0)
        else:
            m.pop("district", None)
        # a senator who was in the House lately still files (or filed) House reports under that seat
        seats = sorted({f"{x['state']}{int(x.get('district') or 0):02d}" for x in r["terms"]
                        if x["type"] == "rep" and x["end"] >= SEATS_SINCE})
        if t["type"] == "sen" and seats:
            m["houseSeats"] = seats
        else:
            m.pop("houseSeats", None)
    for m in book["members"]:
        if m.get("bioguide") and m["bioguide"] not in current:
            m["inOffice"] = False
    merge_orphans(book)
    book["asOf"], book["v"] = today.isoformat(), BOOK_VERSION


def merge_orphans(book):
    """A filer first known only from a disclosure index (a member sworn in after the last refresh, or a
    representative who has since become a senator) is folded into the member record once the list has
    them, keeping the id and filings already linked."""
    for o in [m for m in book["members"] if not m.get("bioguide")]:
        key = "fd" if o.get("chamber") == "house" else "efd"
        hit = [m for m in book["members"] if m.get("bioguide") and not m.get(key) and same_last(m.get("last"), o.get("last"))
               and (m.get("chamber") == o.get("chamber") or (key == "fd" and m.get("houseSeats")))]
        if key == "efd":
            hit = [m for m in hit if any(given_ok(m, k[1]) for k in o.get("efd", []))]
        else:
            hit = [m for m in hit if m.get("state") == o.get("state")]
        if o.get("district") is not None:
            seat_ = f"{o.get('state')}{o['district']:02d}"
            hit = [m for m in hit if (m.get("chamber") == "house" and m.get("district") == o["district"])
                   or seat_ in m.get("houseSeats", [])] or hit
        if len(hit) == 1:
            hit[0][key] = o.get(key, [])
            if o.get("id"):
                hit[0]["id"] = o["id"]
            book["members"].remove(o)


def fill_former(book, history):
    """Party, full name and member id, from the list of past members, for filers who left office before
    this list was started (they are not in the current list)."""
    for m in book["members"]:
        if m.get("bioguide") or m.get("looked") or m.get("chamber") not in ("house", "senate"):
            continue
        m["looked"] = True
        kind, best = ("rep" if m["chamber"] == "house" else "sen"), None
        for r in history:
            terms = [t for t in r["terms"] if t["type"] == kind and (kind == "sen" or t["state"] == m.get("state"))]
            if not terms or not same_last(r["name"]["last"], m.get("last")):
                continue
            t = max(terms, key=lambda t: t["end"])
            if kind == "rep":
                score = (int(t.get("district") or 0) == m.get("district"), t["end"])
            else:   # a senator is known by name alone: the first name must agree, and the term be recent
                if t["end"] < SEATS_SINCE or not any(given_ok({"given": given(r["name"])}, k[1]) for k in m.get("efd", [])):
                    continue
                score = (True, t["end"])
            if not best or score > best[0]:
                best = (score, r, t)
        if best:
            _, r, t = best
            m.update({"bioguide": r["id"]["bioguide"], "name": display_name(r["name"]), "last": r["name"]["last"],
                      "state": t["state"], "party": PARTY.get(t.get("party"), (t.get("party") or "?")[:1]), "inOffice": False,
                      "given": given(r["name"])})
            m.pop("looked", None)


def has_key(m, key):
    return any(k[:2] == list(key[:2]) for k in m.get("fd", []))


def link_filers(book, filers):
    """Tie each House filer (last name and seat as the House index gives them, e.g. ('Khanna', 'CA17'))
    to a member: by seat and last name, else by state and last name; an unknown filer is added from
    the index alone (no party). Each member keeps the [last, seat, first] they file under in "fd"."""
    house = [m for m in book["members"] if m.get("chamber") == "house" or m.get("houseSeats")]
    for (last, dst), first in sorted(filers.items()):
        key = [last, dst, first]
        if any(has_key(m, key) for m in house):
            continue
        st, dist = dst[:2], int(dst[2:] or 0)
        at = lambda m: (m.get("chamber") == "house" and m.get("state") == st and m.get("district") == dist) or dst in m.get("houseSeats", [])
        hit = [m for m in house if at(m) and same_last(m.get("last"), last, loose=True)]
        if not hit:
            hit = [m for m in house if m.get("state") == st and same_last(m.get("last"), last)]
            if len(hit) > 1:
                hit = [m for m in hit if m.get("inOffice")]
        if len(hit) == 1:
            m = hit[0]
        else:
            m = {"name": fd_name(first, last), "last": last, "chamber": "house", "state": st, "district": dist,
                 "party": None, "inOffice": None}
            book["members"].append(m)
            house.append(m)
        m.setdefault("fd", []).append(key)


def efd_name(last, first):
    """A name from the Senate's search: ('McConnell', 'A. Mitchell') -> 'Mitchell McConnell'."""
    words = [w for w in re.split(r"\s+", first or "") if w and not re.fullmatch(r"[A-Za-z]\.?", w)]
    return f"{words[0] if words else ''} {last}".strip()


def link_senators(book, filers):
    """Tie each Senate filer ((last, first) as the Senate's search gives them) to a senator: by last name,
    with the first name to tell apart senators who share one; an unknown filer is added from the search
    alone. Each member keeps the [last, first] they file under in "efd"."""
    sen = [m for m in book["members"] if m.get("chamber") == "senate"]
    for last, first in sorted(filers):
        key = [last, first]
        if any(k == key for m in sen for k in m.get("efd", [])):
            continue
        cands = [m for m in sen if same_last(m.get("last"), last)]
        hit = [m for m in cands if given_ok(m, first)]
        if len(hit) > 1:
            hit = [m for m in hit if m.get("inOffice")] or hit
        if not hit and len(cands) == 1 and cands[0].get("inOffice"):
            hit = cands   # the only senator with that last name, filing under a name the list doesn't give ('Rafael' for Ted Cruz)
        if len(hit) == 1:
            m = hit[0]
        else:
            m = {"name": efd_name(last, first), "last": last, "chamber": "senate", "state": None, "party": None,
                 "inOffice": None, "given": [first]}
            book["members"].append(m)
            sen.append(m)
        m.setdefault("efd", []).append(key)


def link_configured(book, investors, keys_of, efd_keys_of=None):
    """Give members already listed in investors.json their configured id. keys_of maps a configured
    House investor's id to the filer keys ([last, seat]) its match picks out of the House index;
    efd_keys_of does the same for Senate investors and the Senate's [last, first]."""
    for inv in investors:
        mt, src = inv.get("match", {}), inv.get("source")
        if src not in ("house_ptr", "senate_ptr"):
            continue
        chamber = "house" if src == "house_ptr" else "senate"
        keys = [list(k) for k in keys_of.get(inv["id"], ())]
        efd = [list(k) for k in (efd_keys_of or {}).get(inv["id"], ())]
        cands = [m for m in book["members"] if any(has_key(m, k) for k in keys) or any(k in m.get("efd", []) for k in efd)]
        if not cands:
            cands = [m for m in book["members"] if m.get("chamber") == chamber and same_last(m.get("last"), mt.get("last"), loose=True)]
            st = (mt.get("state") or next((c for c, n in STATES.items() if n in inv.get("role", "")), "") or "")[:2].upper()
            if len(cands) > 1 and st:
                cands = [m for m in cands if m.get("state") == st] or cands
            if len(cands) > 1:
                cands = [m for m in cands if m.get("inOffice")] or cands
        if len(cands) == 1:
            m = cands[0]
            m["id"] = inv["id"]
            if not m.get("party"):
                p = re.search(r"\(([DRIL])\)", inv.get("role", ""))
                m["party"] = p.group(1) if p else None


def assign_ids(book, reserved=()):
    """A stable id for every member: kept once given, else made from the name (state added if taken)."""
    taken = {m["id"] for m in book["members"] if m.get("id")} | set(reserved)
    for m in sorted(book["members"], key=lambda m: (m.get("bioguide") or "~", m.get("name", ""))):
        if m.get("id"):
            continue
        base = slug(m.get("name", "")) or "member"
        i = base if base not in taken else f"{base}-{(m.get('state') or '').lower()}"
        n = 2
        while i in taken:
            i, n = f"{base}-{n}", n + 1
        m["id"] = i
        taken.add(i)


def seat(m):
    """'CA-17', 'WY-AL' (at large), 'DC' (a delegate), or the state for a senator."""
    st = m.get("state") or ""
    if m.get("chamber") != "house" or st in TERRITORIES:
        return st
    d = m.get("district")
    return f"{st}-{'AL' if not d else d}"


def role(m):
    st = STATES.get(m.get("state"), m.get("state") or "")
    title = ("Delegate" if m.get("state") in TERRITORIES and m.get("state") != "PR" else
             "Resident Commissioner" if m.get("state") == "PR" else "U.S. Representative") if m.get("chamber") == "house" else "U.S. Senator"
    if m.get("inOffice") is False:
        title = "Former " + title
    return (f"{title}, {st}" if st else title) + (f" ({m['party']})" if m.get("party") else "")


def auto_investors(book, configured_ids, covered, since, group="house", covered_efd=(), senate=None):
    """Investors for every member who has filed a report and is not in investors.json (covered: the
    filer keys that configured investors already pick up). senate: {"since", "group"} to include
    Senate filers too."""
    out = []
    for m in book["members"]:
        fd = m.get("fd", []) if m.get("chamber") == "house" or m.get("houseSeats") else []
        efd = m.get("efd", []) if senate else []
        if not (fd or efd) or m["id"] in configured_ids:
            continue
        if all(tuple(k[:2]) in covered for k in fd) and all(tuple(k) in covered_efd for k in efd):
            continue
        inv = {"id": m["id"], "name": m["name"], "short": m.get("last") or m["name"].split()[-1], "role": role(m),
               "group": senate["group"] if m.get("chamber") == "senate" and senate else group, "auto": True}
        sources, starts = [], []
        if fd:   # one entry per seat the House index has filed them under (a district can change at redistricting)
            sources.append("house_ptr")
            starts.append(since)
            inv["match"] = {"last": fd[0][0], "state": fd[0][1]}
            if fd[1:]:
                inv["alsoMatch"] = [{"last": k[0], "state": k[1]} for k in fd[1:]]
        if efd:
            sources.append("senate_ptr")
            starts.append(senate["since"])
            inv["senateMatch"] = [{"last": k[0], "first": k[1]} for k in efd]
            inv.setdefault("match", dict(inv["senateMatch"][0]))
        inv["source"], inv["since"] = sources[0], min(starts)
        if sources[1:]:
            inv["alsoSources"] = sources[1:]
        out.append(inv)
    return sorted(out, key=lambda i: i["name"])


def facts(m):
    """What the dashboard shows about a member besides the trades."""
    return {k: v for k, v in {"party": m.get("party"), "state": m.get("state"), "seat": seat(m), "chamber": m.get("chamber"),
                              "former": True if m.get("inOffice") is False else None, "bioguide": m.get("bioguide")}.items() if v is not None}


def save(path, book):
    book["members"].sort(key=lambda m: (m.get("chamber") or "", m.get("state") or "", m.get("district") or 0, m.get("name") or ""))
    with open(path + ".tmp", "w") as f:
        json.dump(book, f, separators=(",", ":"), ensure_ascii=False)
    os.replace(path + ".tmp", path)
