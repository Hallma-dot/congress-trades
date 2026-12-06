# Congress Trades

A dashboard of the stock and option trades that members of Congress must disclose publicly:
every member of the House and Senate who has filed a trade report since January 2025, found
automatically. Trades come from Periodic
Transaction Reports filed with the Clerk of the U.S. House (disclosures-clerk.house.gov) and the
Senate (efdsearch.senate.gov); names, parties and districts come from the public
congress-legislators list. It is refreshed twice each weekday.

The All members section ranks everyone by trades reported in the last 12 months, or by how a copy
of their stock trades did against the S&P 500, and lists the members serving now with no trade
reports. Each member's page says where they rank in Congress.

Fund managers (Warren Buffett's Berkshire Hathaway, from 13F and Form 4 filings on SEC EDGAR) are
set aside for a later upgrade: the code is kept, and their entry waits in the `later` section of
`pipeline/investors.json`. See "Bring back fund managers" below.

You can run the same dashboard in three places. They work independently:

| Where | Updates | Cost |
|---|---|---|
| claude.ai (already live) | A Claude scheduled task, weekdays at 12:23 pm and 6:23 pm Eastern | Uses your Claude usage on each check |
| Your Mac | A background job on the Mac, at the same times, while the Mac is awake | Free |
| GitHub Pages | GitHub Actions, at the same times | Free for a public repository |

## What is in this folder

- `site/` holds the dashboard: `index.html`, its home-screen icon and its data in `site/data/`.
- `pipeline/update.py` downloads new filings, reads each one and updates `site/data/`
  (one `trades-<investor>.json` and `perf-<investor>.json` per member, plus `meta.json`,
  `docs.json` and `members.json`). `pipeline/investors.json` holds the settings and the members
  listed by hand; `members.py` finds every other member of the House or Senate who files. `senate.py` reads Senate reports; `ocr.py`
  reads scanned paper House reports; `sec.py` finds tickers from company names using the SEC's
  company list; `sec_filings.py` (fund managers, set aside for now) reads 13F and Form 4
  filings; `perf.py` estimates performance. See `pipeline/README.md`.
- `mac/` has the scripts for running it on a Mac.
- `.github/workflows/update-and-publish.yml` updates the data and publishes the site on GitHub.

## Run it on your Mac

1. Move the `investor-tracker` folder into your home folder, so it is at `~/investor-tracker`.
   Automatic updates cannot read the Desktop, Documents, Downloads or iCloud Drive folders.
2. Open Terminal and run:

       cd ~/investor-tracker
       ./mac/setup.sh

   This needs Python 3.9 or newer. If macOS offers to install developer tools, accept and run it
   again. If macOS says a script cannot be opened, run it as `bash mac/setup.sh` instead.
   Setup asks two things: whether to install tesseract and poppler with Homebrew (to read
   scanned paper reports; optional), and a contact email that is sent to the SEC with each
   request, as the SEC requires. The email is saved in `.sec-contact` on your Mac only.
3. Open the dashboard:

       ./mac/start.sh

   It opens at http://localhost:8765. Press Control-C in Terminal to stop it.
   Add `--lan` (`./mac/start.sh --lan`) to open it from a phone on the same Wi-Fi.
   On an iPhone, open it in Safari and choose Share → Add to Home Screen to get an app icon.

To keep it running in the background and updating by itself, run `./mac/install-autostart.sh`
(again with `--lan` if you like). It starts whenever you log in, checks for new filings twice each
weekday and shows a Mac notification when new trades appear. Logs are in
`~/Library/Logs/investor-tracker`. Undo it with `./mac/uninstall-autostart.sh`.

To refresh by hand at any time: `./mac/update.sh`.

## Put it on GitHub

1. On github.com, create a new empty **public** repository, for example `congress-trades`.
   (GitHub Pages is free for public repositories; private ones need a paid plan.)
2. In the new repository, open **Settings → Pages** and set **Source** to **GitHub Actions**.
   Then open **Settings → Secrets and variables → Actions**, choose **New repository secret**,
   name it `SEC_CONTACT` and enter the contact email for SEC requests.
3. In Terminal, push this folder (replace `YOUR-NAME`):

       cd ~/investor-tracker
       git init -b main
       git add .
       git commit -m "Congress Trades dashboard"
       git remote add origin https://github.com/YOUR-NAME/congress-trades.git
       git push -u origin main

4. The push publishes the site. Open the **Actions** tab to watch it; when it finishes, the
   dashboard is at `https://YOUR-NAME.github.io/congress-trades/`.
   To check for new filings right away, choose **Update trades and publish site → Run workflow**.

From then on GitHub checks twice each weekday and commits new trades (and the daily
performance update) to the repository.
Once the GitHub copy is working, you can ask Claude to turn off the claude.ai scheduled task
so you are not paying for the same check twice.

## Add another investor

Members of the House and Senate are added automatically when they file a trade report. To give one a note
or an earlier start, add an entry to `pipeline/investors.json`:

    {"id": "first-last", "name": "First Last", "group": "house",
     "role": "U.S. Representative, State (Party)",
     "source": "house_ptr", "match": {"last": "Last", "first": "First"}, "since": 2022}

A senator:

    {"id": "first-last", "name": "First Last", "group": "senate",
     "role": "U.S. Senator, State (Party)",
     "source": "senate_ptr", "match": {"last": "Last", "first": "First"}, "since": 2025}

The next update finds every report since `since`, and the dashboard's investor menu lists them.
Senate reports come from the Senate's eFD site, whose terms of use the update accepts for you
(reports may not be used for commercial purposes, credit ratings or soliciting money); see
`pipeline/README.md`. A member who moves from the House to the Senate is followed in both
automatically; one listed by hand keeps `"source": "house_ptr"` and adds
`"alsoSources": ["senate_ptr"]` (as Kevin Hern does).

## Bring back fund managers

Move Warren Buffett's entry from `later.investors` into `investors`, and the `funds` group from
`later.groups` into `groups`, in `pipeline/investors.json`. Another fund manager that files 13F
reports (find its CIK number on SEC EDGAR) looks like this:

    {"id": "manager-name", "name": "Manager Name", "group": "funds", "role": "Fund name",
     "source": "sec_13f", "sec": {"cik": 1234567}, "form4": true, "since": 2019,
     "ownerLabel": "Fund name"}

The next update rebuilds its holdings and trades from SEC EDGAR, which takes a few minutes. The
dashboard already handles 13F holdings, quarterly changes and Form 4 trades.

## About the data

- Members of Congress report trades over $1,000 by themselves, a spouse or dependent children.
  Nearly all of Nancy Pelosi's reported trades are her husband's.
- Some members file on paper. Those reports are scans, read here by OCR; each trade read that
  way is marked on the dashboard with a link to the original, which is the one to trust.
- Senate reports filed on paper (Senator Blumenthal's, for example) are page images of the
  Senate's form; they are read the same way, and marked the same way.
- Reports OCR can't read (handwritten forms, typed letters) are transcribed from the scans into
  `pipeline/transcriptions.json` and marked "Transcribed" on the page. The 19 such reports so far
  were transcribed by Claude; check any that matter against the original.
- A trade must be reported within 45 days, so the dashboard is as current as the filings, not
  the trades.
- Amounts are the ranges filers choose (for example $250,001 to $500,000), not exact values.
- Trades restated in amended reports are counted once. Shares given to a donor-advised fund are
  filed as sales and shown as donations.
- For information only. This is not investment advice.
