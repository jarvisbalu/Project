"""Creates a few past DEMO analyses so the dashboard has history, 'previous analysis',
trend and compare views to show. Prices are scaled by a seeded random factor: this is
fake history, not real performance. Safe to skip if you use your own holdings."""
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app.adapters.csv_adapter import CsvAdapter, ListAdapter
from app.data_loader import load_reference_data
from app.db import connect, init_db
from app.models import Holding
from app.services.analysis import run_analysis

random.seed(7)
init_db(config.DB_PATH)
conn = connect(config.DB_PATH)
ref = load_reference_data()
base = CsvAdapter(config.HOLDINGS_PATH).fetch_holdings()
now = datetime.now(timezone.utc)
factor = {h.symbol: random.uniform(0.84, 0.92) for h in base}   # start lower, drift up per symbol
for days_ago in (42, 28, 14, 7):
    for sym in factor:
        factor[sym] *= 1 + random.uniform(-0.02, 0.07)
    when = now - timedelta(days=days_ago)
    held = [Holding(h.symbol, h.quantity, h.avg_price, round(h.last_price * min(factor[h.symbol], 1.0), 2)) for h in base]
    aid = run_analysis(conn, ListAdapter(held, when, "DEMO history"), ref, executed_at=when)
    print(f"seeded analysis #{aid} ({days_ago} days ago)")
conn.close()
