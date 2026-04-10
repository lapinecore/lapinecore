#!/usr/bin/env bash
# Run from repo root: bash .lapine/setup.sh
set -e

python3 -m venv .lapine/venv
.lapine/venv/bin/pip install -q -r .lapine/requirements.txt
echo "Done. Run the feed with: .lapine/venv/bin/python .lapine/update_feed.py"
