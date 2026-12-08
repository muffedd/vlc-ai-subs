#!/usr/bin/env bash
# Start the AI Subtitles app (opens your browser).
cd "$(dirname "$0")"
if [ -x venv/bin/python3 ]; then exec venv/bin/python3 app/server.py; fi
exec python3 app/server.py
