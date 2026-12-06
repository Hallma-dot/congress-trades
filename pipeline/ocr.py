"""Read scanned (image-only) House Periodic Transaction Reports with OCR.

Paper reports come as scans of a table: owner, asset name, a box per transaction type,
the trade and notification dates, and a box per amount band (A to K). Rather than OCR the
whole page, this finds the table's grid lines, decides which box in each row is marked by
how much ink it holds compared with the same box in other rows, and OCRs only the owner,
asset and date columns. Rows it cannot read cleanly come back flagged, not guessed.

Needs the `tesseract` and `pdftoppm` programs (tesseract-ocr and poppler-utils), Pillow and numpy.
"""
import io, os, re, shutil, subprocess, tempfile
from concurrent.futures import ThreadPoolExecutor

# One thread per tesseract; several run side by side instead.
TESS_ENV = {**os.environ, "OMP_THREAD_LIMIT": "1"}
import numpy as np
from PIL import Image

DPI = 200
AMOUNTS = [(1001, 15000), (15001, 50000), (50001, 100000), (100001, 250000), (250001, 500000),
           (500001, 1000000), (1000001, 5000000), (5000001, 25000000), (25000001, 50000000), (50000001, None)]


def available():
    return bool(shutil.which("tesseract") and shutil.which("pdftoppm"))


def pages(pdf_bytes):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "r.pdf")
        open(p, "wb").write(pdf_bytes)
        subprocess.run(["pdftoppm", "-r", str(DPI), "-gray", "-png", p, os.path.join(d, "pg")], check=True)
        for f in sorted(os.listdir(d)):
            if f.endswith(".png"):
                yield Image.open(os.path.join(d, f)).convert("L").copy()


def runs_mask(B, min_len, axis):
    """Pixels of B that belong to straight runs of at least min_len along axis (1 = horizontal)."""
    A = B if axis == 1 else B.T
    P = np.zeros((A.shape[0], A.shape[1] + 2), np.int8)
    P[:, 1:-1] = A
    d = np.diff(P, axis=1)
    s, e = np.argwhere(d == 1), np.argwhere(d == -1)
    keep = (e[:, 1] - s[:, 1]) >= min_len
    M = np.zeros(A.shape, bool)
    for (r, a), (_, b) in zip(s[keep], e[keep]):
        M[r, a:b] = True
    return M if axis == 1 else M.T


def orientations(img):
    """The ways to try reading a page, until one shows the table: as scanned, then (landscape
    forms scanned sideways onto portrait pages) a quarter turn left or right, or upside down."""
    if img.height > img.width:
        return [img, img.transpose(Image.ROTATE_90), img.transpose(Image.ROTATE_270)]
    return [img, img.transpose(Image.ROTATE_180)]


def deskew(img):
    """Straighten a scan by the angle that makes its long horizontal lines sharpest."""
    small = img.resize((img.width // 2, img.height // 2))
    B = np.asarray(small) < 150
    H = Image.fromarray((runs_mask(B, small.width // 25, 1) * 255).astype(np.uint8))
    best, score = 0.0, -1
    for a in np.arange(-2.0, 2.01, 0.1):
        prof = np.asarray(H.rotate(a, resample=Image.NEAREST)).sum(axis=1).astype(float)
        s = (prof ** 2).sum()
        if s > score:
            best, score = a, s
    return img.rotate(best, resample=Image.BICUBIC, fillcolor=255) if abs(best) > 0.05 else img


def lines(mask, axis, frac, merge=6):
    """Positions of grid lines: rows (axis=1) or columns (axis=0) where the mask is dense."""
    prof = mask.sum(axis=axis)
    span = mask.shape[axis]
    idx = np.where(prof > frac * span)[0]
    out, grp = [], []
    for i in idx:
        if grp and i - grp[-1] > merge:
            out.append(int(np.mean(grp)))
            grp = []
        grp.append(i)
    if grp:
        out.append(int(np.mean(grp)))
    return out


def tess(img, psm=6, whitelist=None):
    """Words with boxes from tesseract's TSV output."""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        img.save(f.name)
        path = f.name
    cmd = ["tesseract", path, "stdout", "--psm", str(psm), "-l", "eng"]
    if whitelist:
        cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
    try:
        out = subprocess.run(cmd + ["tsv"], capture_output=True, text=True, env=TESS_ENV).stdout
    finally:
        os.unlink(path)
    words = []
    for ln in out.splitlines()[1:]:
        p = ln.split("\t")
        if len(p) == 12 and p[11].strip() and float(p[10]) >= 0:
            words.append({"x": int(p[6]), "y": int(p[7]), "w": int(p[8]), "h": int(p[9]), "t": p[11], "c": float(p[10])})
    return words


NOTHING = re.compile(r"\bnothing\s+to\s+report|\bno\s+(?:reportable\s+)?transactions?\s+to\s+report", re.I)


def says_nothing(pdf_bytes):
    """True when a scan with no trades says so itself ('Nothing to report for May 2026'): some members
    file a form every month, so it is recorded as read, with no trades, rather than as unreadable."""
    for page in pages(pdf_bytes):
        for img in orientations(page):
            small = img.resize((img.width // 2, img.height // 2))
            if NOTHING.search(" ".join(w["t"] for w in tess(small, psm=11))):
                return True
    return False


def column_text(clean, x0, x1, rows, psm=6, whitelist=None, pad=3):
    """OCR one column strip once, then hand each word to the table row it sits in."""
    y0, y1 = rows[0][0], rows[-1][1]
    strip = clean.crop((x0 + pad, y0, x1 - pad, y1))
    big = strip.resize((strip.width * 2, strip.height * 2), Image.BICUBIC)
    words = tess(big, psm, whitelist)
    per = [[] for _ in rows]
    for w in words:
        cy = y0 + (w["y"] + w["h"] / 2) / 2
        for i, (a, b) in enumerate(rows):
            if a <= cy < b:
                per[i].append(w)
                break
    out = []
    for ws in per:
        ws.sort(key=lambda w: (round(w["y"] / 30), w["x"]))
        out.append((" ".join(w["t"] for w in ws).strip(), min((w["c"] for w in ws), default=0)))
    return out


def header_words(clean, x0, x1, y0, y1):
    """Header text of a column, read both upright and turned 90 degrees (forms print some sideways)."""
    if x1 - x0 < 6 or y1 - y0 < 6:
        return ""
    crop = clean.crop((x0, y0, x1, y1))
    texts = []
    for im in (crop, crop.rotate(90, expand=True), crop.rotate(-90, expand=True)):
        im = im.resize((im.width * 2, im.height * 2), Image.BICUBIC)
        texts.append(" ".join(w["t"] for w in tess(im, 6)).lower())
    return " ".join(texts)


def components(a):
    """Connected blobs of a small boolean image: their label image and bounding boxes (y0, x0, y1, x1)."""
    h, w = a.shape
    lab = np.zeros((h, w), np.int32)
    boxes = []
    for y, x in zip(*np.nonzero(a)):
        if lab[y, x]:
            continue
        n = len(boxes) + 1
        stack, lab[y, x] = [(y, x)], n
        y0, y1, x0, x1 = y, y, x, x
        while stack:
            cy, cx = stack.pop()
            y0, y1, x0, x1 = min(y0, cy), max(y1, cy), min(x0, cx), max(x1, cx)
            for ny in (cy - 1, cy, cy + 1):
                for nx in (cx - 1, cx, cx + 1):
                    if 0 <= ny < h and 0 <= nx < w and a[ny, nx] and not lab[ny, nx]:
                        lab[ny, nx] = n
                        stack.append((ny, nx))
        boxes.append((y0, x0, y1 + 1, x1 + 1))
    return lab, boxes


def tidy_cell(c):
    """Drop what is left of the grid inside a cell (specks touching its edge, hairlines) and trim to the text."""
    a = np.asarray(c) < 170
    lab, boxes = components(a)
    keep = np.zeros(len(boxes) + 1, bool)
    for i, (y0, x0, y1, x1) in enumerate(boxes, 1):
        H, W = a.shape
        h, w = y1 - y0, x1 - x0
        edge = y0 == 0 or x0 == 0 or y1 == H or x1 == W
        mid = 0.25 * H < (y0 + y1) / 2 < 0.75 * H
        thin = min(h, w) <= 4
        # Leftover bits of ruled lines are thin and hug an edge or run long; hyphens sit mid-height;
        # a glyph that merely touches the edge (text set tight against a column line) stays.
        if (w > 0.4 * W and h <= 5) or (h > 0.8 * H and w <= 5):
            keep[i] = False
        elif edge:
            keep[i] = not thin and h >= 0.3 * H
        else:
            keep[i] = not thin or mid
    a = keep[lab]
    ys, xs = np.nonzero(a)
    if len(ys):
        a = a[max(0, ys.min() - 6): ys.max() + 7, max(0, xs.min() - 6): xs.max() + 7]
    return Image.fromarray(np.where(np.pad(a, 10), 0, 255).astype(np.uint8))


TEXT_PX = float(os.environ.get("OCR_TEXT_PX", "45"))   # line height tesseract reads best, in pixels


def cell_text(clean, box, psm=7, whitelist=None, scale=None, tidy=False, grow=1.0):
    """OCR one cell, thresholded and enlarged so its text is a comfortable size (or by `scale`)."""
    x0, y0, x1, y1 = box
    m = 2 if tidy else 4
    c = clean.crop((x0 + m, y0 + m - 1, x1 - m, y1 - m + 1))
    if c.width < 8 or c.height < 8:
        return ""
    if tidy:
        c = tidy_cell(c)
    if scale is None:
        rows = np.nonzero((np.asarray(c) < 170).sum(axis=1) > 1)[0]
        h = (rows[-1] - rows[0] + 1) if len(rows) else c.height
        if psm != 7:
            h = h / max(1, round(h / 22))     # several lines: size by one line
        scale = min(5.0, max(1.0, grow * TEXT_PX / max(h, 8)))
    c = c.resize((int(c.width * scale), int(c.height * scale)), Image.LANCZOS).point(lambda v: 0 if v < 170 else 255)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        c.save(f.name)
        path = f.name
    cmd = ["tesseract", path, "stdout", "--psm", str(psm), "-l", "eng", "-c", "preserve_interword_spaces=1"]
    if whitelist:
        cmd += ["-c", f"tessedit_char_whitelist={whitelist}"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, env=TESS_ENV).stdout
    finally:
        os.unlink(path)


def text_lines(clean, box):
    """How many lines of text a cell holds: bands of inked rows, ignoring specks and rule remnants."""
    x0, y0, x1, y1 = box
    a = np.asarray(clean.crop((x0 + 6, y0 + 4, x1 - 6, y1 - 4))) < 170
    ink = a.sum(axis=1) > max(2, 0.01 * a.shape[1])
    bands, start = [], None
    for y, v in enumerate(list(ink) + [False]):
        if v and start is None:
            start = y
        elif not v and start is not None:
            bands.append(y - start)
            start = None
    return sum(h >= 0.5 * max(bands) for h in bands) if bands else 0


def owner_code(clean, box):
    """The owner code in a cell: SP, DC or JT; "" for a blank cell (the member); None when the cell
    holds something that can't be read."""
    x0, y0, x1, y1 = box
    if x1 - x0 < 20 or (np.asarray(clean.crop((x0 + 6, y0 + 4, x1 - 6, y1 - 4))) < 170).mean() < 0.01:
        return ""
    # Read freely (a bold D comes out as o or p) and take the near-misses of the three codes.
    for psm, kw in ((7, {"tidy": True}), (8, {"tidy": True}), (7, {"tidy": True, "grow": 1.4})):
        t = re.sub(r"[^A-Z0-9$]", "", cell_text(clean, box, psm, **kw).upper())
        if re.search(r"[S5$][PR]", t):
            return "SP"
        if re.search(r"[DOPQ0B]C", t):
            return "DC"
        if re.search(r"[JI1L]T", t):
            return "JT"
    return None


def clean_name(raw):
    """Keep the real words of an OCR'd name and drop specks the scan left behind."""
    parts = []
    for line in raw.splitlines():
        for chunk in re.split(r"\s{4,}|\|", line):
            chunk = chunk.strip(" '\"‘’“”`.,:;_-~—=()[]{}!")
            if len(re.findall(r"[A-Za-z0-9]", chunk)) >= 3 or re.fullmatch(r"[A-Z0-9&]{2}", chunk or ""):
                parts.append(chunk)
    name = re.sub(r"\s+", " ", " ".join(parts)).strip()
    words = name.split()
    # Specks after the name: a last word mostly of marks ('—s_i=#(w®', '_—C').
    while len(words) > 1 and len(words[-1]) >= 2 and len(re.findall(r"[A-Za-z0-9()&.,'/-]", words[-1])) < 0.67 * len(words[-1]):
        words.pop()
    return re.sub(r"\s+[^\sA-Za-z0-9&]{1,2}$", "", " ".join(words))


DATE_RX = re.compile(r"(\d{1,3})\s*[/\-.]\s*(\d{1,3})\s*[/\-.]\s*(\d{2,4})")
DIGITS = "0123456789/-."


def read_date(s, repair=False):
    """MM/DD/YYYY from OCR text, or None. With repair, fix the usual misreads of a typed 1
    (read as 4 or 7, or with a stray digit in front) when the date is otherwise impossible."""
    m = DATE_RX.search(re.sub(r"\s", "", s)) or DATE_RX.search(s)
    if not m:
        # Separators lost: eight digits ending in a year read as MMDDYYYY.
        m = re.fullmatch(r"(\d\d)(\d\d)(20\d\d)", re.sub(r"[^\d]", "", s))
    if not m:
        return None
    parts = [m.group(1), m.group(2)]
    y = int(m.group(3))
    y = y + 2000 if y < 100 else y
    if repair:
        for i, lim in ((0, 12), (1, 31)):
            v = parts[i]
            if len(v) == 3:
                v = v[1:]
            if int(v) > lim and v[0] in "479":
                v = "1" + v[1:]
            parts[i] = v
    mo, d = int(parts[0]), int(parts[1])
    if not (1 <= mo <= 12 and 1 <= d <= 31 and 2008 <= y <= 2099):
        return None
    return f"{mo:02d}/{d:02d}/{y}"


def _ymd(d):
    return (d[6:], d[:2], d[3:5])


def date_cell(clean, box, filed=None):
    """Read a date cell several ways. Returns (date, sure): sure when two readings agree
    without repair and the date is not after the filing date."""
    ok = lambda d: d and (not filed or _ymd(d) <= _ymd(filed))
    reads = []
    for kw in ({"tidy": True}, {}, {"tidy": True, "grow": 1.4}):
        t = cell_text(clean, box, 7, DIGITS, **kw)
        d = read_date(t)
        reads.append((d if ok(d) else None, t))
        good = [r for r, _ in reads if r]
        if len(good) >= 2 and len(set(good)) < len(good):
            return max(set(good), key=good.count), True
        if len(reads) == 2 and not any(t.strip() for _, t in reads):
            return "", True          # an empty cell
    good = [r for r, _ in reads if r]
    if good:
        return good[0], False
    for _, t in reads:
        d = read_date(t, repair=True)
        if ok(d):
            return d, False
    return "", False


def pick_marks(X, floor=0.05, base=None):
    """Which boxes in each row hold a mark. X is ink per row and box. Each box's empty level comes
    from the rows where it is not the strongest, so printed outlines don't count as marks.
    base: the ink of an empty box of this form (from boxes that are nearly always empty), used for a
    box marked on every row, which has no empty rows to learn from.
    Returns [(boxes, clear)] with the strongest first; clear when one box stands out."""
    n, k = X.shape
    if n == 0 or k == 0:
        return []
    top = X.argmax(axis=1)
    rest = np.median(X[np.arange(k)[None, :] != top[:, None]])
    empty = np.array([np.median(X[top != j, j]) if (top != j).any() else rest for j in range(k)])
    if base is not None:
        # A form where each line ticks two boxes ("Purchase" and "Partial Transaction"): a box's
        # "empty" level as strong as the page's marks means it is marked nearly everywhere.
        typical = float(np.median(X[np.arange(n), top]))
        empty = np.array([min(e, base) if typical > 0 and e > 0.5 * typical else e for e in empty])
    E = np.clip(X - empty[None, :], 0, None)
    # How strong a mark is depends on the form (a small typed x in a big box, a heavy tick):
    # judge each row against the page's typical mark.
    floor = max(0.012, min(floor, 0.35 * float(np.median(E.max(axis=1)))))
    out = []
    for r in range(n):
        sel = [int(j) for j in np.argsort(-E[r]) if E[r, j] > floor]
        if len(sel) > 1 and E[r, sel[0]] >= 2 * E[r, sel[1]]:
            sel = sel[:1]
        out.append((sel, len(sel) == 1))
    return out


def parse_scanned(pdf_bytes, filed=None):
    """Rows like update.parse_report gives, plus 'ocr': True and 'unsure' notes. Returns (rows, problems).
    filed (MM/DD/YYYY), when known, rules out trade dates read as later than the report."""
    rows_out, problems = [], []
    filed = read_date(filed) if filed else None
    last_kinds = None
    for pno, page in enumerate(pages(pdf_bytes), 1):
        found, why, tried = None, "table columns not found", False
        for img in orientations(page):
            img = deskew(img)
            A = np.asarray(img)
            B = A < 160
            W, Hh = img.width, img.height
            Hm = runs_mask(B, W // 30, 1)
            Vm = runs_mask(B, 18, 0)
            hl = lines(Hm, 1, 0.25)
            if len(hl) < 3:
                continue
            tried = True
            # The table is the lowest block of rules with a full set of columns; forms put boxes for
            # name and office above it, so try each rule as the table's top, from the highest down.
            for ti in range(len(hl) - 2):
                top, bot = hl[ti], hl[-1]
                vl = lines(Vm[top:bot], 0, 0.45)
                if len(vl) < 14:
                    continue
                widths = np.diff(vl)
                cols = list(zip(vl[:-1], vl[1:]))
                # The asset column is the widest; the two date columns are the first adjacent pair
                # clearly wider than the 10 or 11 amount boxes that follow them.
                asset_i = int(np.argmax(widths))
                cand = [i for i in range(asset_i + 1, len(cols) - 11) if widths[i] > 1.4 * np.median(widths[i + 2:]) and widths[i + 1] > 1.4 * np.median(widths[i + 2:])]
                if not cand:
                    why = "date columns not found"
                    continue
                di = cand[0]
                # Amount boxes are evenly spaced: a box twice as wide means a faint line was missed.
                step = float(np.median(widths[di + 2:]))
                amt = list(cols[di + 2:])
                while len(amt) < 11:
                    w, j = max(((x1 - x0) / step, j) for j, (x0, x1) in enumerate(amt))
                    if not 1.7 <= w <= 2.4:
                        break
                    x0, x1 = amt[j]
                    amt[j:j + 1] = [(x0, (x0 + x1) // 2), ((x0 + x1) // 2, x1)]
                cols = cols[:di + 2] + amt
                type_cols = list(range(asset_i + 1, di))
                amt_cols = list(range(di + 2, len(cols)))
                if not (2 <= len(type_cols) <= 6 and 10 <= len(amt_cols) <= 12):
                    why = f"unexpected layout ({len(type_cols)} type, {len(amt_cols)} amount columns)"
                    continue
                found = True
                break
            if found:
                break
        if not found:
            if tried:
                problems.append(f"page {pno}: {why}")
            continue
        # Walk up from the bottom while most column lines continue; the boxes above the table stop that.
        def through(y0, y1):
            return np.mean([Vm[y0 + 2:y1 - 2, max(0, x - 3):x + 4].any(axis=1).mean() > 0.6 for x in vl])
        hs = [y for y in hl if y >= top]
        k = len(hs) - 1
        while k > 0 and through(hs[k - 1], hs[k]) >= 0.3:
            k -= 1
        hl = hs[k:]
        if asset_i == 0:
            # The owner column's line can be faint: look for a weaker line near the asset column's left edge.
            x0, x1 = cols[0]
            prof = Vm[top:bot, x0 + 10:x0 + int(0.3 * (x1 - x0))].mean(axis=0)
            if len(prof) and prof.max() > 0.2:
                xs = x0 + 10 + int(np.argmax(prof))
                cols = [(x0, xs), (xs, x1)] + cols[1:]
                vl = [x0, xs] + vl[1:]
                widths = np.diff(vl)
                asset_i, di = 1, di + 1
                type_cols = [i + 1 for i in type_cols]
                amt_cols = [i + 1 for i in amt_cols]
        # Faint lines a scan lost half of: a weaker line that cuts a box as wide as the type boxes off
        # the right end of the asset column (names are left-aligned, so their letters can't), or that
        # splits a type box in two (type boxes hold only an x, so a line there is a box edge).
        def split(i, x):
            nonlocal cols, vl, widths, type_cols, amt_cols, di
            cols = cols[:i] + [(cols[i][0], x), (x, cols[i][1])] + cols[i + 1:]
            vl = sorted(set(vl) | {x})
            widths = np.diff([c[0] for c in cols] + [cols[-1][1]])
            type_cols = [j + (j > i) for j in type_cols] + ([i + 1] if i == asset_i or i in type_cols else [])
            type_cols = sorted(set(type_cols))
            amt_cols = [j + 1 for j in amt_cols]
            di += 1
        for x in lines(Vm[top:bot], 0, 0.3):
            if len(type_cols) >= 5 or any(abs(x - v) < 12 for v in vl):
                continue
            tw = [cols[i][1] - cols[i][0] for i in type_cols]
            x0, x1 = cols[asset_i]
            if x0 + 0.4 * (x1 - x0) < x < x1 and 0.6 * min(tw) <= x1 - x <= 1.4 * max(tw):
                split(asset_i, x)
                continue
            for i in type_cols:
                a, b = cols[i]
                if a + 0.45 * min(tw) <= x <= b - 0.45 * min(tw):
                    split(i, x)
                    break
        owner_i = asset_i - 1 if asset_i >= 1 and widths[asset_i - 1] < 0.5 * widths[asset_i] else None
        # Clean copy for OCR: grid lines painted white.
        # Only rules at the grid's own positions: tall letters in big type also make long strokes.
        near = np.zeros(A.shape, bool)
        for x in vl:
            near[:, max(0, x - 5):x + 6] = True
        rule = Vm & near
        near[:] = False
        for y in hl:
            near[max(0, y - 5):y + 6, :] = True
        rule |= Hm & near
        clean_arr = A.copy()
        clean_arr[rule] = 255
        if os.environ.get("OCR_DEBUG_DIR"):
            from PIL import ImageDraw
            im = img.convert("RGB")
            dr = ImageDraw.Draw(im)
            for y in hl:
                dr.line([(0, y), (W, y)], fill=(255, 0, 0), width=3)
            for i, (x0, x1) in enumerate(cols):
                c = (0, 160, 0) if i in type_cols else (200, 0, 200) if i in amt_cols else (0, 0, 255)
                dr.line([(x0, top), (x0, bot)], fill=c, width=3)
            im.resize((W // 2, Hh // 2)).save(os.path.join(os.environ["OCR_DEBUG_DIR"], f"grid-{pno}.png"))
        clean = Image.fromarray(clean_arr)
        # Header band: from the table top to the first row with an x-like mark under the dates.
        bands = list(zip(hl[:-1], hl[1:]))
        ink = lambda x0, x1, y0, y1, m=0.18: B[y0 + int((y1 - y0) * m): y1 - int((y1 - y0) * m), x0 + int((x1 - x0) * m): x1 - int((x1 - x0) * m)].mean() if y1 - y0 > 6 and x1 - x0 > 6 else 0
        # A data row has ink in both date cells and a sensible height.
        rh = np.median([b - a for a, b in bands])
        # Shaded heading bars (an account or trust name in reverse type) can share a band with
        # the row below them: cut the shaded strip off the top of the band.
        ax0, ax1 = cols[amt_cols[0]][0], cols[amt_cols[-1]][1]
        trimmed = []
        for a, b in bands:
            dark = np.nonzero(B[a + 3:b - 3, ax0:ax1].mean(axis=1) > 0.6)[0]
            if len(dark) and dark.max() + a + 3 < b - 0.5 * rh:
                a = int(dark.max() + a + 6)
            trimmed.append((a, b))
        bands = trimmed
        data = [(a, b) for a, b in bands if 0.5 * rh < (b - a) < 2.6 * rh and ink(*cols[di], a, b, 0.1) > 0.004 and ink(*cols[di + 1], a, b, 0.1) > 0.004
                and ink(*cols[asset_i], a, b, 0.05) < 0.5]
        if not data:
            continue
        head_y0, head_y1 = top, data[0][0]
        # Header labels for the type boxes, to know which is purchase, sale, partial sale or exchange.
        kinds = []
        for i in type_cols:
            h = header_words(clean, *cols[i], head_y0, head_y1)
            k = "partial" if "partial" in h else "exchange" if re.search(r"exch|xchan", h) else "gain" if re.search(r"gain|capital", h) \
                else "sale" if re.search(r"\bsal|sale|sold", h) else "purchase" if re.search(r"purch|urcha|buy", h) else "?"
            kinds.append(k)
        defaults = {3: ["purchase", "sale", "exchange"], 4: ["purchase", "sale", "partial", "exchange"],
                    5: ["purchase", "sale", "exchange", "gain", "partial"]}
        if "?" in kinds or len(set(kinds)) != len(kinds):
            # No readable header (often a continuation page): same layout as the last page, else the form's usual order.
            kinds = last_kinds if last_kinds and len(last_kinds) == len(kinds) else defaults.get(len(kinds), kinds)
        last_kinds = kinds
        # Ink in each box, compared with the same box's typical (empty) ink across the page's rows.
        # Ink in each box, measured inside a window that keeps clear of the box's border. Check-box
        # forms need a tight window (the printed square is not a mark); typed x's off-centre need a wider one.
        insets = {m: (np.array([[ink(*cols[i], a, b, m) for i in type_cols] for a, b in data]),
                      np.array([[ink(*cols[i], a, b, m) for i in amt_cols] for a, b in data])) for m in (0.35, 0.2, 0.12)}
        if os.environ.get("OCR_DEBUG"):
            np.set_printoptions(precision=3, suppress=True, linewidth=200)
            print("page", pno, "rows", data, "\ncols", cols, "type", type_cols, "dates", di, "amt", amt_cols)
            for m, (T_, M_) in insets.items(): print("inset", m, "\nT\n", T_[:8], "\nM\n", M_[:8])
        jobs = []
        for a, b in data:
            # Owner: SP (spouse), DC (dependent child), JT (joint), or blank for the member.
            jobs.append(lambda a=a, b=b: owner_code(clean, (cols[owner_i][0], a, cols[owner_i][1], b)) if owner_i is not None else "")
            # Two lines of text, or a row tall enough for them: read as a block, not one line.
            tall = (b - a) > 1.6 * rh or text_lines(clean, (cols[asset_i][0], a, cols[asset_i][1], b)) >= 2
            jobs += [lambda a=a, b=b, t=tall: clean_name(cell_text(clean, (cols[asset_i][0], a, cols[asset_i][1], b), 6 if t else 7)),
                     lambda a=a, b=b: date_cell(clean, (cols[di][0], a, cols[di][1], b), filed),
                     lambda a=a, b=b: date_cell(clean, (cols[di + 1][0], a, cols[di + 1][1], b), filed)]
        with ThreadPoolExecutor(max(2, os.cpu_count() or 2)) as ex:
            got = list(ex.map(lambda f: f(), jobs))
        owners = [got[4 * r] for r in range(len(data))]
        codes = [o for o in owners if o]
        usual = max(set(codes), key=codes.count) if codes else ""
        assets = [(got[4 * r + 1], 0) for r in range(len(data))]
        d1 = [got[4 * r + 2] for r in range(len(data))]
        d2 = [got[4 * r + 3] for r in range(len(data))]
        # Everything down to the printed example row is header.
        first = max((r + 1 for r in range(len(data)) if re.match(r"^\W*(example|exampie|exarnple)", assets[r][0], re.I)), default=0)
        # Rows that are trades: below the example, and not shaded heading bars (ink in every box).
        # (and not the column-label rows above the first dated row)
        dated = [r for r in range(len(data)) if d1[r][0] or d2[r][0]]
        first = max(first, dated[0] if dated else len(data))
        live = [r for r in range(first, len(data)) if not np.median(insets[0.35][1][r]) > 0.2]
        if not live:
            continue                # no trade rows on this page

        def clarity(m):
            T, M = insets[m]
            t, mk = pick_marks(T[live], base=float(np.median(M[live]))), pick_marks(M[live])
            return sum(a[1] + b[1] for a, b in zip(t, mk)), m
        MI = max(clarity(m) for m in insets)[1]
        T, M = insets[MI]
        tm, mm = [None] * len(data), [None] * len(data)
        base_m = float(np.median(M[live]))
        prim_i = [j for j, k in enumerate(kinds) if k in ("purchase", "sale", "exchange")]
        mod_i = [j for j, k in enumerate(kinds) if k in ("partial", "gain")]
        if prim_i and mod_i and len(prim_i) + len(mod_i) == len(kinds):
            # The type is the one purchase/sale/exchange box marked; "partial" and "capital gains"
            # qualify it and are read on their own (a faint x there doesn't make the type unclear).
            Tl = T[live]
            picks = [([prim_i[j] for j in sel], clear) for sel, clear in pick_marks(Tl[:, prim_i], base=base_m)]
            typical = float(np.median(Tl[:, prim_i].max(axis=1)))
            for j in mod_i:
                e = float(np.percentile(Tl[:, j], 20))      # its empty level, from its faintest rows
                e = base_m if e > 0.5 * typical else e      # marked on nearly every row: from the amount boxes
                thr = max(0.012, 0.35 * (typical - e))
                for q in range(len(picks)):
                    if Tl[q, j] - e > thr:
                        picks[q][0].append(j)
        else:
            picks = pick_marks(T[live], base=base_m)
        for r, t, mk in zip(live, picks, pick_marks(M[live])):
            tm[r], mm[r] = t, mk
        for r, (a, b) in enumerate(data):
            if tm[r] is None:
                continue            # header, or a shaded heading bar across the table
            unsure = []
            name = re.sub(r"\s+", " ", assets[r][0]).strip(" |_-—.")
            if not name or re.match(r"^(full\s*ass|provide full|.*ticker symbol)", name, re.I):
                continue
            (tdate, s1), (ndate, s2) = d1[r], d2[r]
            if not tdate and not ndate and not any(d1[q][0] or d2[q][0] for q in live if q < r):
                continue            # column labels above the first dated row
            if tdate and ndate and _ymd(tdate) > _ymd(ndate):
                s1 = s2 = False
            if not tdate or not s1 or not s2:
                unsure.append("date")
            tsel, tclear = tm[r]
            kind = [kinds[j] for j in tsel]
            if "purchase" in kind:
                typ = "P"
            elif "sale" in kind or "partial" in kind:
                typ = "S (partial)" if "partial" in kind else "S"
            elif "exchange" in kind:
                typ = "E"
            else:
                typ, _ = "?", unsure.append("type")
            # "Partial transaction" and "capital gains" qualify the one type box that is marked
            prim = [k for k in kind if k in ("purchase", "sale", "exchange")]
            if typ != "?" and not tclear and not (len(prim) <= 1 and set(kind) - {"partial", "gain"} == set(prim) and (prim or "partial" in kind)):
                unsure.append("type")
            msel, mclear = mm[r]
            band = [j for j in msel if j < 10]
            if len(band) == 1 and mclear:
                lo, hi = AMOUNTS[band[0]]
                amount = f"${lo:,} - ${hi:,}" if hi else f"Over ${lo - 1:,}"
            elif msel == [10] and len(amt_cols) == 11:
                amount = "Over $1,000,000"
            else:
                amount, _ = "", unsure.append("amount")
            if not tdate and not ndate and not tsel and not msel:
                continue            # a note line inside the table, not a trade
            ow = owners[r]
            if ow is None:          # a code too faint to read: the page's usual one, flagged
                ow = usual
                unsure.append("owner")
            rows_out.append({"owner": ow, "asset": [name], "type": typ, "tdate": tdate or "", "ndate": ndate or "",
                             "amount": [amount], "ocr": True, "unsure": unsure, "page": pno})
    return rows_out, problems
