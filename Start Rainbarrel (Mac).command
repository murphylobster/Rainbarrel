#!/bin/bash
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python is not installed. Install it from https://www.python.org/downloads/ and run this again."
  read -n 1 -s -r -p "Press any key to close."; exit 1
fi
if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up Rainbarrel. This takes a minute..."
  python3 -m venv .venv && .venv/bin/python -m pip install --quiet --upgrade pip \
    && .venv/bin/python -m pip install --quiet -r requirements.txt \
    || { echo "Setup failed."; read -n 1 -s -r; exit 1; }
fi
exec .venv/bin/python -m rainbarrel
