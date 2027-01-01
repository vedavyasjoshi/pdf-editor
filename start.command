#!/bin/bash
# Double-click in Finder (or run ./start.command) to open the PDF editor.
cd "$(dirname "$0")" && exec .venv/bin/python app.py
