#!/bin/zsh
cd "${0:A:h}"
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv || exit 1
  .venv/bin/python -m pip install -r requirements.txt || exit 1
fi
open http://127.0.0.1:8000
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
