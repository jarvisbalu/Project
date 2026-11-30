# Systematic Portfolio Migration (SPM) – version 0.2

Read-only portfolio analysis: classify holdings by asset class and sector, compare them with
your target ranges, add a simple valuation signal, and suggest where to **Reduce / Accumulate /
Hold / Review**. Every analysis is saved as an immutable snapshot so reports can be compared.

**Educational decision-support tool. Not investment advice. It never places orders.**

## Run it (Windows)
1. Install Python 3.11+ (tick "Add Python to PATH").
2. Open a terminal in this folder (`F:\SPM-Project`) and run `run.bat`.
   First run creates a virtual environment, installs packages, seeds demo history and opens
   http://localhost:8000.
Manual: `python -m venv .venv`, `.venv\Scripts\activate`, `pip install -r requirements.txt`,
`python scripts\seed_demo.py`, `python -m uvicorn app.main:app --port 8000`.
Tests: `python -m pytest -q`.

## Sign in and connect a broker (v0.2)
- Open http://localhost:8000 → sign in with the demo account **demo@spm.local / demo1234** (local only, change it if you share
  the PC) or register your own. Each user sees only their own reports and connections.
- **Broker Connections** page → *Add a connection* → *Connect* → *Sync holdings* → *Run New Analysis*. The analysis then
  uses the synced holdings (the report says which source it used).
- **Several brokers at once (v0.3).** Sync each connection (e.g. INDmoney and Zerodha); every synced connection is *included*
  in the next analysis, and the report combines them (same symbol at two brokers becomes one line). Use *Exclude from
  analysis* on a card to leave one out. If an aggregator such as INDmoney lists holdings "held at" another broker you also
  included, the report is marked Partial with a possible double-count warning; exclude one of the two to avoid it.
- **Mock connections are demo-only.** They hold fake data, so they can never be combined with a real broker: syncing or
  including a real broker switches them off, and they can't be included while a real broker is.
- **Duplicate rule (on by default, one toggle per aggregator).** INDmoney lists holdings "held at" other brokers. When that
  broker is also included, INDmoney's copy is skipped and the broker's own data is used (matched on symbol, else on the
  company name in the instrument master). Unmatched rows are kept and warned about; differing quantities are warned about.
  The Broker Connections page shows every skipped row, the reason and the counts.
- **Probe lookup tools** (INDmoney card, when connected): sends only public identifiers (INDS keys / tickers) to
  `get_indian_stocks_details` and `get_mf_funds_details` and prints field NAMES only (never values), to see whether a sector,
  category, ticker or ISIN is available before any lookup is built.
- Providers: **Mock brokerage (built-in)**, **Mock broker MCP server (local)** (real MCP protocol, fake broker; `run.bat`
  starts it on port 8765), **Zerodha (Kite MCP)**, **INDmoney (MCP)**, and **Custom MCP server** (https, or http on localhost).
- **Read-only by design.** After connecting, the app lists the server's tools and enables only ones it recognises as read-only
  (get/list/fetch…). Anything with order/trade/modify/cancel/transfer-style names is **blocked**, and unknown tools are
  disabled by default. The block is enforced in code, not only in the UI. You can expand "Tools offered by this server".
- Auth modes: none (e.g. a "login link" tool: use *Get login link*), bearer token (stored encrypted, never sent back to the
  browser), or MCP OAuth (approve in the provider's page). Live sessions are in memory: reconnect after restarting the app.
- **Honest status:** the MCP client is tested end-to-end against the local mock MCP server. The Zerodha and INDmoney entries
  point at the servers those companies publish (`mcp.kite.trade/mcp`, `mcp.indmoney.com/mcp`), but I have **not** been able
  to test them with a real account, so their sign-in flow may need adjusting. Zerodha's server also offers order tools; this
  app blocks them. Check the providers' current terms before connecting a real account.
- Real broker holdings come back as NSE tickers; `data/instrument_master_nse.csv` maps a few common ones. Unmapped symbols
  show up as "Unclassified" with a warning. Add yours to that file. Valuation history is still synthetic (no real P/E source yet).

## IMPORTANT: everything in `data/` is synthetic demo data
Fictional symbols, made-up prices, random valuation history. See `data/DEMO_DATA_NOTICE.txt`.
The dashboard shows a demo banner until the `source` column no longer says SYNTHETIC.

## How it maps to your workflow diagram
| Workflow step | Where | Status |
|---|---|---|
| Retrieve holdings | `app/adapters/csv_adapter.py` | Working (CSV, read-only) |
| MCP / broker integration | `app/mcp_hub.py`, `app/mcp_policy.py`, `app/services/brokers.py` | Working vs local mock MCP; real brokers **not verified** |
| Asset classification | `app/engine/classification.py` | Working |
| Sector classification | `app/engine/sectors.py` | Working (funds looked through) |
| Valuation engine | `app/engine/valuation.py` | Version 1: P/E percentile vs own history |
| Asset allocation / sector migration | `app/engine/allocation.py`, `migration.py` | Working |
| Recommendations + insights | `migration.py`, `insights.py` | Working, rule-based |
| Save snapshot | `app/db.py`, `app/services/analysis.py` | Working, locked by DB triggers |
| Dashboard, history, compare | `static/`, `app/services/reports.py` | Working |
| Login (email + password, sessions) | `app/security.py`, `app/main.py` | Working. Password reset not built |
| Simulation, intrinsic value, backtest, PDF export, AI assistant | – | Not built yet |

## The rules (all in `data/config.json`)
- Asset class vs target range: above max → Reduce, below min → Accumulate, else Hold.
  Indicative amount = portfolio value × (range midpoint − current %). Not a trade instruction.
- Sector over the cap (default 25% of classified equity) → Reduce.
- Sector "Expensive" (P/E at or above the 80th percentile of its own history) but within the cap → **Review**, never an automatic sell.
- Sector "Cheap" (at or below the 30th percentile): Strong/Moderate quality → Accumulate; Weak → Review (value-trap guard); no rating → Review.
- Only observations dated on or before the analysis date are used (no look-ahead).
- "Data confidence" = 50% valuation coverage + 30% classified holdings + 20% sector coverage.
  It measures how complete the inputs are, **not** how accurate a prediction is.

## Design decisions to know about
- "Mutual Funds" is a holding type, as in your dashboard image. Funds still count toward sector
  exposure through look-through (`data/fund_lookthrough.csv`), so nothing is counted twice.
- Global equity is kept out of the sector view (the sector universe is Indian sectors).
- SQLite is used for zero-setup (PostgreSQL, React and Docker from the long spec are not used; this keeps it runnable with Python only). The tables map directly to PostgreSQL if you move later.
- The Buffett photo/quote card from the reference image was left out. This is a principles card instead.
  Buffett has no published sector-by-P/E allocation rule, so the app is "value-investing inspired".

## Use your own portfolio
1. CSV with `symbol,quantity,avg_price,last_price`.
2. Add each symbol to `data/instrument_master.csv`.
3. Replace `valuation_history.csv` / `sector_quality.csv` with real, sourced data.
4. `set SPM_HOLDINGS=F:\path\to\my_holdings.csv`, delete `spm.db` (to drop demo history), restart.
Don't put your real holdings in anything you submit to the university.

## Next phases (suggested order)
1. Real data loader for sector index prices and P/E history (verify source and licence).
2. **Backtest** (buy-and-hold vs equal-weight vs valuation-tilted; Sharpe, drawdown, significance test). This is the research core for the report.
3. Verify the Zerodha / INDmoney MCP sign-in with a real account (needs the owner to try it).
4. Simulation, PDF export, intrinsic-value engine, password reset.
