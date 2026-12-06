"""Senate Periodic Transaction Reports from the Senate's Electronic Financial Disclosure site (efdsearch.senate.gov).

The site asks visitors to accept its terms of use (its prohibition on commercial use and on
soliciting donations) before searching; this client does that, then lists reports through the
site's own search endpoint. Reports filed electronically are HTML tables and are parsed here;
reports filed on paper are page images (efd-media-public.senate.gov), read by senate_paper.py.
"""
import datetime as dt, html, http.cookiejar, json, re, time, urllib.parse, urllib.request

EFD = "https://efdsearch.senate.gov"
UA = "investor-trade-tracker/1.0 (public disclosure research)"


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.ready = False

    def _req(self, path, data=None, referer=None, tries=4):
        url = path if path.startswith("http") else EFD + path
        body = urllib.parse.urlencode(data, doseq=True).encode() if data is not None else None
        for i in range(tries):
            try:
                rq = urllib.request.Request(url, data=body, headers={"User-Agent": UA, "Referer": referer or EFD + "/search/"})
                if data is not None:
                    tok = self._cookie("csrftoken")
                    if tok:
                        rq.add_header("X-CSRFToken", tok)
                with self.op.open(rq, timeout=60) as r:
                    return r.read().decode("utf-8", "replace"), r.geturl()
            except Exception:
                if i == tries - 1:
                    raise
                time.sleep(2 * (i + 1))

    def _cookie(self, name):
        return next((c.value for c in self.jar if c.name == name), None)

    def agree(self):
        """Accept the site's terms of use for this session."""
        page, _ = self._req("/search/home/")
        m = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page)
        if not m:
            raise RuntimeError("Senate eFD: agreement form not found")
        self._req("/search/home/", {"prohibition_agreement": "1", "csrfmiddlewaretoken": m.group(1)}, referer=EFD + "/search/home/")
        self.ready = True

    def search_ptrs(self, start, end, last_name=""):
        """Periodic Transaction Reports submitted between start and end (dates).
        Returns [{first, last, office, title, url, kind (ptr|paper), filed (YYYY-MM-DD), id}]."""
        if not self.ready:
            self.agree()
        out, offset = [], 0
        while True:
            data = {"start": str(offset), "length": "100", "report_types": "[11]", "filer_types": "[]",
                    "submitted_start_date": start.strftime("%m/%d/%Y 00:00:00"),
                    "submitted_end_date": end.strftime("%m/%d/%Y 23:59:59"),
                    "candidate_state": "", "senator_state": "", "office_id": "", "first_name": "",
                    "last_name": last_name, "csrfmiddlewaretoken": self._cookie("csrftoken") or ""}
            txt, _ = self._req("/search/report/data/", data)
            js = json.loads(txt)
            for first, last, office, link, filed in js.get("data", []):
                m = re.search(r'href="([^"]+)"[^>]*>(.*?)</a>', link, re.S)
                if not m:
                    continue
                url, title = EFD + m.group(1), html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
                kind = "paper" if "/paper/" in url else "ptr"
                mo, d, y = filed.split("/")
                out.append({"first": first.strip(), "last": last.strip(), "office": office.strip(), "title": title,
                            "url": url, "kind": kind, "filed": f"{y}-{int(mo):02d}-{int(d):02d}",
                            "id": url.rstrip("/").split("/")[-1]})
            offset += 100
            if offset >= js.get("recordsFiltered", 0):
                break
            time.sleep(0.4)
        return out

    def paper_pages(self, url):
        """Image URLs of a report filed on paper, in page order."""
        page, _ = self._req(url)
        if "prohibition_agreement" in page:   # the session lapsed
            self.agree()
            page, _ = self._req(url)
        return re.findall(r'<img[^>]+src="(https://efd-media-public\.senate\.gov/[^"]+)"', page)

    def image(self, url):
        """One page image (bytes)."""
        for i in range(4):
            try:
                rq = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(rq, timeout=60) as r:
                    return r.read()
            except Exception:
                if i == 3:
                    raise
                time.sleep(2 * (i + 1))

    def ptr_rows(self, url):
        """Transactions in an electronically filed PTR: the table's rows as dicts."""
        page, _ = self._req(url)
        if "prohibition_agreement" in page:   # the session lapsed
            self.agree()
            page, _ = self._req(url)
        body = re.search(r"<tbody>(.*?)</tbody>", page, re.S)
        rows = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1) if body else "", re.S):
            cells = [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c))).strip()
                     for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(cells) >= 9:
                rows.append(dict(zip(["n", "tdate", "owner", "ticker", "asset", "assetType", "type", "amount", "comment"], cells[:9])))
        return rows


def senator_key(r):
    return f"{r['last']}|{r['first']}"


if __name__ == "__main__":
    c = Client()
    today = dt.date.today()
    reps = c.search_ptrs(today - dt.timedelta(days=365), today)
    print(len(reps), "reports;", sum(r["kind"] == "paper" for r in reps), "on paper")
    print(reps[:2])
