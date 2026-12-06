"""Read Senate Periodic Transaction Reports filed on paper.

The Senate posts each paper report as page images (efd-media-public.senate.gov) of its form
"Periodic Disclosure of Financial Transactions". The form is a fixed grid, one transaction per
row: row number | identification of asset | Purchase | Sale | Exchange | transaction date |
eleven amount boxes. This finds the grid's lines, reads the boxes marked with an X from the ink
inside them (no OCR needed), and reads the asset names and dates with tesseract, after erasing
the grid lines so tesseract sees plain text.

Rows that name an entity but mark no box (for example "(S) Peter L Malkin Family 9 LLC:") head
the rows below them: those are holdings of that entity, and each trade notes it.
Needs tesseract, numpy and Pillow (as ocr.py does).
"""
import datetime as dt, io, os, re, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageFilter

TESS_ENV = {**os.environ, "OMP_THREAD_LIMIT": "1"}
AMOUNTS = ["$1,001 - $15,000", "$15,001 - $50,000", "$50,001 - $100,000", "$100,001 - $250,000",
           "$250,001 - $500,000", "$500,001 - $1,000,000", "Over $1,000,000", "$1,000,001 - $5,000,000",
           "$5,000,001 - $25,000,000", "$25,000,001 - $50,000,000", "Over $50,000,000"]
TYPES = ["Purchase", "Sale", "Exchange"]
OWNERS = {"S": "Spouse", "SP": "Spouse", "J": "Joint", "JT": "Joint", "DC": "Child"}
# the owner box: '(S)', and as OCR reads it '{8}', '(S$)', 'IS)', after stray marks such as 'Oe — ——'
OWNER_RX = re.compile(r"^[^A-Za-z0-9]*?(?:[A-Za-z]{1,3}[^A-Za-z0-9(]+){0,3}?[(I|]\s*(DC|SP|JT|S\$|S|J|5|8|\$|6S|SS)\s*\)\s*", re.I)   # '(S)', OCR'd '(6s)'
FOOTNOTE = re.compile(r"^\W{0,3}\(?\d\)\s*\w|^\W*previously reported", re.I)


def owner_of(name):
    """('Spouse', 'MH Four Winds LLC') from '(S) MH Four Winds LLC'."""
    name = name.translate(str.maketrans("{}[]", "()()"))
    m = OWNER_RX.match(name)
    if not m:
        return "Self", name
    code = m.group(1).upper()
    code = "S" if code in ("5", "8", "$", "6S", "SS", "S$") else code
    return OWNERS[code], name[m.end():]


def clean(name):
    name = re.sub(r"\s*\(\d\)\s*$", "", name.replace("’", "'"))   # footnote marker '(1)'
    # OCR's '(Stack)TKNO)', '(Stock\\(TKNO)', 'Ine' -> '(Stock)(TKNO)', 'Inc'
    name = re.sub(r"\(\s*St[a-z]{2}k\b\W*(?:([A-Z]{2,5})[)}\]])?",
                  lambda m: f"(Stock)({m.group(1)})" if m.group(1) else "(Stock) ", name)
    name = re.sub(r"\b[Ii][nr][ce]\b", "Inc", name)
    name = re.sub(r"^\(\s*\)\s*", "", name)                                   # an empty '()' owner box
    prev = None
    while prev != name:   # stray marks the OCR read at either end: 'Not Fade Away LLC ~ a'
        prev = name
        name = re.sub(r"\s+(?:[^\w()]+|[a-z])$", "", name.strip())
        name = re.sub(r"(?<=\))\s+\W*[a-z]{1,3}\W*$", "", name)   # '(TKNO) ee'
        name = re.sub(r"(\([A-Z]{1,5}\))(?:\s*(?:[A-Za-z]{1,4}|[^A-Za-z0-9\s()]+))+\s*$", r"\1", name)   # '(CVRX) Hee'
        name = re.sub(r"^(?:[^\w(]+|[a-z]{1,3})\s+(?=[A-Z(])", "", name)
    return name.strip(" '\"‘’“”:;,.-_—")
EXAMPLE = re.compile(r"IBM\s*Corp|Mic\w*\s*\(stock|NASDAQ|\bNYSE\b", re.I)   # the form's printed examples
DATE = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{2,4})")
MARK = 0.012   # share of a box's inside that is ink when it holds an X


def _groups(idx, gap=3):
    out = []
    for v in idx:
        if out and v - out[-1][-1] <= gap:
            out[-1].append(v)
        else:
            out.append([v])
    return [(g[0], g[-1]) for g in out]


def grid(dark):
    """(rows, columns): rows as (top, bottom) inside the lines; column lines as x centers."""
    h, w = dark.shape
    hl = _groups(np.where(dark[:, int(w * .16):int(w * .86)].mean(axis=1) > 0.5)[0])
    rows = [(a1 + 1, b0 - 1) for (a0, a1), (b0, b1) in zip(hl, hl[1:]) if 0.018 * h <= b0 - a1 <= 0.045 * h]
    runs = []   # the table body is the longest run of rows separated only by a line
    for r in rows:
        if runs and r[0] - runs[-1][-1][1] < 0.01 * h:
            runs[-1].append(r)
        else:
            runs.append([r])
    rows = max(runs, key=len, default=[])
    if len(rows) < 2:
        return rows, []
    votes = np.zeros(w)
    for top, bot in rows:   # a column line is dark down most of each row (scans are fainter)
        votes += dark[top:bot].mean(axis=0) > 0.45
    cols = [(x0 + x1) // 2 for x0, x1 in _groups(np.where(votes >= 0.5 * len(rows))[0])]
    # only lines inside the table: the widest span of the lines between rows (not a scan's edge)
    spans = []
    for (t0, b0), (t1, b1) in zip(rows, rows[1:]):
        runs = _groups(np.where(dark[b0 + 1:t1].any(axis=0))[0], gap=6) if t1 > b0 + 1 else []
        if runs:
            spans.append(max(runs, key=lambda r: r[1] - r[0]))
    if spans:
        left, right = min(r[0] for r in spans), max(r[1] for r in spans)
        cols = [c for c in cols if left - 8 <= c <= right + 8]
    return rows, cols


def _ink(dark, top, bot, x0, x1):
    my, mx = max(4, (bot - top) // 8), max(4, (x1 - x0) // 8)
    box = dark[top + my:bot - my, x0 + mx:x1 - mx]
    return float(box.mean()) if box.size else 0.0


def _ocr_column(gray, dark, rows, x0, x1, whitelist=None, scale=1):
    """Text in each row of one column: grid lines erased, one tesseract pass, words placed by row."""
    pad = 6
    crop = gray[rows[0][0] - 2:rows[-1][1] + 2, x0 + pad:x1 - pad].copy()
    cd = dark[rows[0][0] - 2:rows[-1][1] + 2, x0 + pad:x1 - pad]
    crop[cd.mean(axis=1) > 0.5, :] = 255          # horizontal lines
    crop[:, cd.mean(axis=0) > 0.5] = 255          # vertical lines
    img = Image.fromarray(crop)
    if scale != 1:
        img = img.resize((img.width * scale, img.height * scale), Image.LANCZOS)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        img.save(f.name, dpi=(300, 300))
        path = f.name
    cmd = ["tesseract", path, "stdout", "--psm", "11", "-l", "eng"]
    if whitelist:
        cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
    try:
        out = subprocess.run(cmd + ["tsv"], capture_output=True, text=True, env=TESS_ENV).stdout
    finally:
        os.unlink(path)
    y0 = rows[0][0] - 2
    texts = [[] for _ in rows]
    for ln in out.splitlines()[1:]:
        p = ln.split("\t")
        if len(p) < 12 or not p[11].strip() or float(p[10]) < 0:
            continue
        left, top, height = (int(p[i]) / scale for i in (6, 7, 9))
        yc = y0 + top + height / 2
        for i, (t, b) in enumerate(rows):
            if t - 4 <= yc <= b + 4:
                texts[i].append((top, left, p[11], float(p[10])))
                break
    out_rows = []
    for words in texts:   # words into lines by height on the page, then left to right
        lines = []
        for w in sorted(words):
            if lines and w[0] - lines[-1][0][0] < 18:
                lines[-1].append(w)
            else:
                lines.append([w])
        text = " ".join(x[2] for ln in lines for x in sorted(ln, key=lambda x: x[1]))
        out_rows.append((text, min([w[3] for w in words], default=100.0)))
    return out_rows


def _ocr_date_cell(gray, top, bot, x0, x1):
    """A second try at one date box, for scans whose slashes the column pass loses: the box
    alone, enlarged, ink thickened and thresholded, read as a single line."""
    crop = gray[top + 3:bot - 3, x0 + 8:x1 - 8].copy()
    cd = crop < 128
    crop[cd.mean(axis=1) > 0.5, :] = 255
    crop[:, cd.mean(axis=0) > 0.5] = 255
    img = Image.fromarray(crop)
    img = img.resize((img.width * 3, img.height * 3), Image.LANCZOS).filter(ImageFilter.MinFilter(3))
    img = Image.fromarray(np.where(np.array(img) < 170, 0, 255).astype(np.uint8))
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        img.save(f.name, dpi=(300, 300))
        path = f.name
    try:
        return subprocess.run(["tesseract", path, "stdout", "--psm", "7", "-c", "tessedit_char_whitelist=0123456789/"],
                              capture_output=True, text=True, env=TESS_ENV).stdout.strip()
    finally:
        os.unlink(path)


def deskew(img):
    """A page printed and scanned back in is often tilted a little: turn it so the grid is level."""
    w, h = img.size
    small = img.resize((w // 4, h // 4))
    score = lambda a: float(np.var((np.array(small.rotate(a, fillcolor=255)) < 160).sum(axis=1)))
    best = max(np.round(np.arange(-1.5, 1.51, 0.1), 2), key=score)
    return img.rotate(float(best), resample=Image.BICUBIC, fillcolor=255) if abs(best) >= 0.05 else img


def read_page(image_bytes, page_no):
    """Rows of one page image: dicts with asset, owner, type, tdate, amount, unsure, header."""
    gray = np.array(deskew(Image.open(io.BytesIO(image_bytes)).convert("RGB").convert("L")))
    dark = gray < 128
    rows, cols = grid(dark)
    if len(rows) < 2:
        return [], []   # a cover letter or another page without the form
    if len(cols) < 12:
        return [], []   # a table that isn't the form, such as one in a letter
    if len(cols) != 18:
        return [], [f"page {page_no}: {len(cols)} column lines found, expected 18"]
    names = _ocr_column(gray, dark, rows, cols[1], cols[2])
    dates = _ocr_column(gray, dark, rows, cols[5], cols[6], whitelist="0123456789/", scale=2)
    out = []
    for i, (top, bot) in enumerate(rows):
        name, conf = names[i]
        name = re.sub(r"\s+", " ", name.replace("|", " ")).strip(" _-—")
        if EXAMPLE.search(name) or FOOTNOTE.search(name):
            continue
        types = [TYPES[j] for j in range(3) if _ink(dark, top, bot, cols[2 + j], cols[3 + j]) > MARK]
        inks = [_ink(dark, top, bot, cols[6 + j], cols[7 + j]) for j in range(11)]
        amts = [j for j, v in enumerate(inks) if v > MARK]
        dtext = dates[i][0]
        if (types or amts) and not DATE.search(dtext):
            dtext = _ocr_date_cell(gray, top, bot, cols[5], cols[6])
        if not types and not amts and not DATE.search(dtext):
            if name and not FOOTNOTE.search(name):
                out.append({"header": True, "asset": clean(owner_of(name)[1]), "page": page_no})
            continue
        if len(types) != 1 and len(amts) != 1 and not DATE.search(dtext):
            continue   # text across the boxes, such as a footnote, not a transaction
        owner, name = owner_of(name)
        name = clean(name)
        unsure = []
        if len(types) != 1:
            unsure.append("type")
        if len(amts) != 1:
            unsure.append("amount")
        if not name or conf < 60:
            unsure.append("name")
        dm = DATE.search(dtext)
        tdate = None
        if dm:
            mo, d, y = (int(x) for x in dm.groups())
            y = y + 2000 if y < 100 else y
            try:
                tdate = dt.date(y, mo, d)
            except ValueError:
                tdate = None
        if not tdate:
            unsure.append("date")
        out.append({"header": False, "asset": name, "owner": owner,
                    "type": types[0] if len(types) == 1 else "?",
                    "amount": AMOUNTS[max(range(11), key=lambda j: inks[j])] if amts else "",
                    "tdate": tdate, "unsure": unsure, "page": page_no})
    return out, []


def read_report(pages, filed):
    """All transactions in a paper report. pages: image bytes in order. filed: date.
    Returns (rows, problems); each row also has 'heldBy' (the entity heading it, if any)."""
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda a: read_page(a[1], a[0] + 1), enumerate(pages)))
    rows, problems, parent = [], [], None
    for got, probs in results:
        problems += probs
        for r in got:
            if r["header"]:
                parent = r["asset"]
                continue
            r["heldBy"] = parent
            if r["tdate"] and not (filed - dt.timedelta(days=3 * 365) <= r["tdate"] <= filed):
                r["tdate"] = None
                r["unsure"].append("date")
            rows.append(r)
    return rows, problems
