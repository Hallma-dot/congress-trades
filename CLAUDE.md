# Notes for Claude

Congress Trades: a static dashboard (`site/index.html`, no build step) over JSON in `site/data/`,
written by `pipeline/update.py`. `README.md` explains the project; `pipeline/README.md` explains
the pipeline in detail. Read both before changing anything.

## How changes reach the site
- This repository is the master copy. GitHub Actions (`.github/workflows/update-and-publish.yml`)
  runs `update.py` twice each weekday, commits `site/data` and deploys `site/` to GitHub Pages.
  A push only redeploys; the data update runs on schedule or with Run workflow.
- Claude may not be able to push here. If it can't, hand the owner whole files to upload on
  github.com (`/upload/main/<folder>`) or a one-line edit to make in the browser, one step at
  a time, with direct links. Before handing over a file, clone the repository and check that
  the file has not changed on GitHub since the copy you edited.
- Never hand over or upload `site/data` files: the bot rewrites them twice each weekday.

## Working on it
- Clone anonymously: `git clone https://github.com/Hallma-dot/congress-trades.git`.
- Test pipeline changes on a copy of the data:
  `python3 pipeline/update.py --config pipeline/investors.json --data-dir <copy> --only <ids>`
  (`--no-perf` skips prices), then compare the copy with `site/data`: only the trades you meant
  to change should differ.
- Test the page in Playwright by serving the files from disk with route interception; cloud
  sessions may not be allowed to run a local web server or reach github.io.
- Each run recomputes amendment links (`link_amendments`) and transcription effects
  (`apply_transcriptions`, `apply_withdrawals`) for all trades, so fixing that code fixes the
  data at the next run.
- Raise `OCR_VERSION` / `MATCH_VERSION` in `update.py` to make the next run retry unread scans /
  re-match tickers.

## Transcriptions
`pipeline/transcriptions.json` holds reports OCR could not read (status `no_text` in
`site/data/docs.json`), transcribed from the scans: its `about` gives the format. Copy only what
the scan shows; leave out a ticker unless certain; never guess a date, amount or box. Leave a
report unread if any part is unclear.

## Privacy
Never put a personal email address in this repository. The SEC contact the pipeline needs is the
repository secret `SEC_CONTACT`. The owner keeps private working notes in their own claude.ai
account (the "Congress Trades" artifact, `notes/HANDOFF.md`).
