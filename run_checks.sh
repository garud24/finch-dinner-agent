#!/usr/bin/env bash
# Run: ./run_checks.sh   (mock server must be running; no LLM key needed)
set -e
cd "$(dirname "$0")"
python3 ingest_crm.py
python3 ingest_venues.py
python3 -m unittest discover -s tests -t . -v