#!/bin/bash
# One-time setup on a Mac: a private Python environment with the PDF reader, then a first refresh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "This needs Python 3.9 or newer. If macOS offered to install developer tools, accept and run this again;"
  echo "otherwise install Python from https://www.python.org/downloads/macos/"
  exit 1
fi
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
# Scanned paper reports are read with OCR when tesseract and poppler are installed (optional).
if ! command -v tesseract >/dev/null || ! command -v pdftoppm >/dev/null; then
  if command -v brew >/dev/null; then
    read -r -p "Install tesseract and poppler with Homebrew, to read scanned reports? [y/N] " yn
    [[ "$yn" =~ ^[Yy] ]] && brew install tesseract poppler
  else
    echo "Optional: install Homebrew (https://brew.sh), then 'brew install tesseract poppler', to read scanned reports."
  fi
fi
# The SEC asks automated clients for a contact email; it is kept in .sec-contact on this Mac only.
if [ ! -s .sec-contact ]; then
  read -r -p "Contact email to send to the SEC with each request (used to look up tickers from company names): " contact
  [ -n "$contact" ] && printf '%s\n' "$contact" > .sec-contact && chmod 600 .sec-contact
fi
echo "Checking for new filings (the first run can take several minutes)..."
"$ROOT/mac/update.sh"
echo
echo "Setup done. Open the dashboard with:  ./mac/start.sh"
