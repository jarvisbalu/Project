"""Generates SYNTHETIC valuation history (monthly P/E, 10 years) and sector quality tags.
Deterministic (seed 42). This is NOT real market data."""
import csv
import random
from datetime import date
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
random.seed(42)

# sector: (long-run mean P/E, where it ends relative to its own history in "z" units)
SECTORS = {
    "Information Technology": (26, 2.0),     # ends expensive
    "Financials": (18, -1.6),                # ends cheap
    "Health Care": (30, 0.1),
    "Consumer Discretionary": (38, -1.3),    # ends cheap (but tagged Weak quality)
    "Industrials": (32, 0.4),
    "Consumer Staples": (45, 0.0),
    "Energy": (14, -0.2),
}
QUALITY = {
    "Information Technology": "Strong", "Financials": "Strong", "Health Care": "Moderate",
    "Consumer Discretionary": "Weak", "Industrials": "Moderate", "Consumer Staples": "Strong",
    "Energy": "Moderate",
}
N = 120  # months
end = date(2026, 11, 1)
months = []
y, m = end.year, end.month
for _ in range(N):
    months.append(date(y, m, 1))
    m -= 1
    if m == 0:
        y, m = y - 1, 12
months.reverse()

with open(DATA / "valuation_history.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["sector", "date", "metric", "pe", "source"])
    for sector, (mean, end_z) in SECTORS.items():
        z, zs = 0.0, []
        for _ in range(N):
            z = 0.9 * z + random.gauss(0, 0.35)
            zs.append(z)
        for i in range(N - 12, N):  # steer the last year toward the target level
            wgt = (i - (N - 13)) / 12
            zs[i] = zs[i] * (1 - wgt) + end_z * wgt
        for d, zz in zip(months, zs):
            w.writerow([sector, d.isoformat(), "P/E", round(mean * (1 + 0.15 * zz), 2), "SYNTHETIC_DEMO"])

with open(DATA / "sector_quality.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["sector", "quality", "source"])
    for s, q in QUALITY.items():
        w.writerow([s, q, "SYNTHETIC_DEMO"])
print("Wrote valuation_history.csv and sector_quality.csv (SYNTHETIC)")
