"""Paths and configuration. Everything can be overridden with environment variables."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("SPM_DATA_DIR", ROOT / "data"))
# On Vercel the deployment bundle is read-only; only /tmp is writable (and ephemeral).
_DEFAULT_DB = Path("/tmp/spm.db") if os.environ.get("VERCEL") else ROOT / "spm.db"
DB_PATH = Path(os.environ.get("SPM_DB_PATH", _DEFAULT_DB))
# The holdings file the "Run New Analysis" button reads. Point this at your own CSV.
HOLDINGS_PATH = Path(os.environ.get("SPM_HOLDINGS", DATA_DIR / "sample_holdings.csv"))
STATIC_DIR = ROOT / "static"


def load_config(data_dir: Path | None = None) -> dict:
    path = (data_dir or DATA_DIR) / "config.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)
