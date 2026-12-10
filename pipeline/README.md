# Congress Trades: data pipeline

`update.py` keeps the dashboard's data current: `data/meta.json` (the members and their totals),
`data/docs.json` (every report read, and how), `data/members.json` (the list of members of
Congress), and per investor `data/trades-<id>.json`, `data/perf-<id>.json`, `data/timing-<id>.json` and (fund managers)
`data/holdings-<id>.json`. An older single `data/trades.json` is read once and replaced by the
per-investor files; reports listed in meta.json's old `docs` move to docs.json.

## What it does
1. Downloads the House Clerk's yearly filing index (`{YEAR}FD.zip`) for the current and previous year
   (every year since `since` on the first run).
2. Finds every House member who files Periodic Transaction Reports (FilingType `P`), with
   `members.py`: `houseAll` in investors.json says since when (2025). The list of members of
   Congress comes from the public congress-legislators project (raw.githubusercontent.com,
   refreshed weekly, kept in `data/members.json`): it gives each member's name, party, state and
   district. Each filer in the index (last name and seat, such as `Khanna CA17`) is tied to a
   member by seat and last name, else by state and last name; filers who left office before the
   list was started are looked up once in the list of past members. Each one becomes an investor
   with a stable id made from the name (`ro-khanna`), unless investors.json already lists them,
   in which case its entry (id, role, note) is used. Then it finds each investor's reports.
   With `senateAll`, senators are found the same way: one search of the Senate's eFD site per run
   lists every Periodic Transaction Report, and each filer (last and first name, such as
   `Tuberville, Thomas H`) is tied to a senator by last name, using the first name (and common
   short forms, so `William` finds Bill Hagerty) only to tell apart senators who share one. A
   senator who was in the House since 2023 keeps their House seat, so their House reports stay
   on the same page.
3. Downloads any report it has not parsed before, extracts the text with `pdftotext -layout`
   (or the pdfplumber package when poppler is not installed; both give identical results),
   and parses each transaction: owner, security, ticker, type, dates, amount range, description,
   comments, option details (calls/puts, contracts, strike, expiry) and any realized gain/loss.
   A report with no text is a scan of a paper filing: `ocr.py` reads it (tesseract, pdftoppm,
   numpy and Pillow; without them the report is listed as unread). It finds the table's grid
   (turning pages scanned sideways or upside down), decides which type and amount boxes are
   marked by their ink, and OCRs only the name and date cells. Trades read this way carry
   `"ocr": true`, the page, and `unsure` (fields to check).
   `sec.py` finds their tickers by matching the company name against the SEC's list of
   companies (`tickerMatch`: exact, or close: a partly misread name, a suffix glued on, or a word
   the SEC leaves out, as in "Sempra Energy" for Sempra).
4. Links amended reports to the trades they restate, so each trade is counted once.
5. For fund managers (`"source": "sec_13f"`; none are tracked right now, see `later` in
   investors.json), `sec_filings.py` reads every 13F-HR report (and
   amendment) from SEC EDGAR, adds up each security's rows, puts share counts on the same
   footing across stock splits, and lists each quarter's changes as trades dated at the
   quarter's end (`"source": "13f"`, valued at the report's quarter-end price). With
   `"form4": true` it also reads the manager's Form 4 filings for exact purchases and sales
   (`"source": "form4"`). Needs the SEC_CONTACT environment variable (a contact email the SEC
   requires in each request).
6. Writes the data files (trades one per line), then prints one summary line:
   `{"new_filings": 0, "new_trades": 0, "trades_changed": [], "files": [...], "errors": [], "performance": {...}, "timing": {...}}`
   `files` lists the files in the data folder that were written.
7. Runs `perf.py` for the members whose trades changed, and for everyone once a new trading day
   has closed (each estimate runs to the latest final close: a session's bar counts from 16:15
   New York time). It downloads daily closing prices (Yahoo Finance's chart endpoint) once per
   ticker for all of them, plus SPY, and writes `data/perf-<investor>.json` for the Performance
   section: a time-weighted index of a copy of the disclosed stock trades (middle of each reported
   range, bought at the close on the trade date) against the S&P 500, current holdings of the copy,
   each purchase's return since against the S&P 500, latest closes and stock splits (for comparing
   option strikes with today's price). If any of a member's prices can't be fetched (a network
   error or throttling, as opposed to an unknown ticker), that member's old file is kept.
   For fund managers the copy holds exactly what each 13F report lists from its quarter's end
   to the next, and follows the Form 4 trades in between.
   When there is no copy to chart (every stock sale was of shares held before the reports begin),
   the file instead lists each sale with how the stock did after it against the S&P 500 (`sells`).
   From the same prices, `timing.py` writes `data/timing-<investor>.json` for the Timing section:
   how well timed each purchase and sale was. Each decision (trades in one stock, on one day, in one
   direction; options by their bet, so buying puts counts as selling) carries the close on the trade
   date as quoted that day, the stock's and the S&P 500's moves since, and the stock's return minus
   the S&P 500's (both with dividends) at trading-day offsets from 63 before to 252 after the trade,
   and at 5, 21, 63, 126 and 252 days after the first trading day after the report. Exercises,
   gifts, exchanges, S&P 500 index funds and 13F changes are left out. Raise `VERSION` in timing.py
   when its output changes: every member's file is then written again at the next run.
   Skip this step with `--no-perf`.
8. Adds each member's last-12-months result to `meta.json` (`beat`: copy and S&P 500 returns and
   the margin in percentage points, the same window as the page's 1Y view) and `active` (trades in
   reports filed in the last 12 months, restated trades counted once). The dashboard's member menu
   can be sorted by either; members with no copy are listed last in the market order. Members
   also get `rank` (place by `active` among all members of Congress with any, ties sharing a
   place), and meta.json lists the members serving now with no reports (`others`), so the page
   can show all of Congress. Each member also carries party, state, seat, chamber and `former`
   (no longer serving).
   `timing` (from each timing file, trades since `houseAll`'s year) gives, per basis (`trade`,
   `report`) and window in trading days, `[trades judged, mean edge in points, one-sided 95% lower
   bound of the edge, % that went the way they bet, distinct start days]`. The bound treats trades
   started on the same day as one cluster (a cluster-robust standard error, with Student's t for the
   number of days). The page ranks members by the bound at 63 days from the trade, among those with
   10 or more trades judged.

A report is marked `check` in docs.json if the number of parsed rows differs from the number of
transactions in the PDF, `ocr` if it was read by OCR, `empty` if it is a scanned form that says there is nothing to
report (some members file one every month), and `no_text` if it is a scan that could not be read
(handwritten forms and letters, for example). Such a report can be transcribed by hand into
`transcriptions.json` (its `about` says how; the ones there now were transcribed by Claude from the
scans): the next run turns it into trades marked `transcribed`, sets the report's status to
`transcribed` (or `empty`, or `copy` when it repeats an earlier report), and applies what a letter
says: a trade it `withdraws` as filed in error, or `replaces` with a correction, stays in the file
with `supersededBy` (and `withdrawn`) and is no longer counted. The scheduled task on claude.ai
transcribes new unreadable scans the same way when they are clearly legible, and lists them in its
summary. The dashboard lists unread reports. When `ocr.py` improves, raise `OCR_VERSION` in
`update.py` and unread scans are tried again; to re-read scans already read, remove their entries
from docs.json and run with `--only`. When `sec.py`'s matching improves, raise
`MATCH_VERSION`: the next run looks again for tickers of names read by OCR that had none.

## Run it
    python3 pipeline/update.py --config pipeline/investors.json --data-dir site/data
    python3 pipeline/update.py ... --full     # rebuild everything from scratch
    python3 pipeline/update.py ... --only ro-khanna   # one investor (or several: a,b); the rest keep their data
    SEC_CONTACT=you@example.com python3 pipeline/update.py ...   # the SEC asks for a contact email

Needs Python 3.9+ and either poppler's `pdftotext` or `pip install pdfplumber`; for scanned
reports also tesseract, pdftoppm, numpy and Pillow (`pip install -r requirements.txt`).
Network: disclosures-clerk.house.gov, efdsearch.senate.gov and efd-media-public.senate.gov,
raw.githubusercontent.com (the list of members),
www.sec.gov and data.sec.gov, and query1.finance.yahoo.com for prices.

The first run after adding the whole House reads about 1,000 reports (about 80 of them scans
for OCR) and takes about an hour; later runs read only new reports.

## Members of the House and Senate
Every member who files trade reports is tracked without listing them. To give one a note,
an earlier `since` (Nancy Pelosi's reports go back to 2019) or a different id, add an entry to
`investors.json`:

    {"id": "first-last", "name": "First Last", "group": "house",
     "role": "U.S. Representative, State (Party)",
     "source": "house_ptr", "match": {"last": "Last", "first": "First", "state": "CA"}, "since": 2022}

`state` (optional; two letters, or a seat such as `CA17`) tells apart members who share a name.
If the member was already tracked automatically under another id, the next run reads their
reports again under the new one. For a fund manager, see "Bring back fund
managers" in the top-level README.

## Senators
For `"source": "senate_ptr"`, `senate.py` lists and reads Periodic Transaction Reports from the
Senate's eFD site (efdsearch.senate.gov). That site asks each visitor to accept its terms of use
(reports may not be used for commercial purposes, credit ratings or soliciting money) before
searching; the client accepts them for each session, as the dashboard's owner has agreed to.
Electronically filed reports are read in full. Reports filed on paper are page images on
efd-media-public.senate.gov; `senate_paper.py` finds the form's grid, reads which Purchase/Sale
and amount boxes hold an X from the ink in them, and reads the asset names and dates by OCR.
A row that names an entity and marks no box heads the rows below it (shown as "Held through ...").
Trades read this way are marked like the House's scanned ones (`ocr`, `page`, `unsure`). A date
it can't read (faint scans lose the slashes) is set to the filing date and flagged; a ticker the
SEC doesn't list (a misread) is looked up again from the company name.
