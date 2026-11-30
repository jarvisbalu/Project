"""MOCK broker MCP server for local testing. NOT a real broker. All numbers are made up.

Run:  python scripts/mock_broker_mcp.py        (serves http://127.0.0.1:8765/mcp)

It mimics the shape of a Zerodha-style read API (get_profile, get_holdings, get_margins) and
ALSO exposes a `place_order` tool on purpose, so you can see the dashboard refuse to enable
or call any order-capable tool. Calling place_order here only returns a message; nothing is
placed anywhere.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer

from app.adapters.mock_broker import MOCK_HOLDINGS

mcp = MCPServer("Mock Broker (sample data)")

SAMPLE = MOCK_HOLDINGS


@mcp.tool()
def get_profile() -> dict:
    """Return the (mock) account profile. Read-only."""
    return {"user_id": "MOCK01", "user_name": "Mock Investor", "broker": "MOCK", "email": ""}


@mcp.tool()
def get_holdings() -> list[dict]:
    """Return the (mock) equity holdings in Kite-like shape. Read-only."""
    return [{"tradingsymbol": s, "exchange": "NSE", "quantity": q, "average_price": a,
             "last_price": l, "isin": "", "product": "CNC"} for s, q, a, l in SAMPLE]


@mcp.tool()
def get_margins() -> dict:
    """Return (mock) available cash. Read-only."""
    return {"equity": {"available": {"cash": 25000.0}}}


@mcp.tool()
def get_indian_stocks_details(keys: list[str]) -> dict:
    """Return (mock) public reference details for stocks. Read-only. Lookalike of a broker lookup tool, used to test the probe."""
    return {"result": [{"key": k, "name": "Mock Company", "symbol": "MOCKSYM", "exchange": "NSE", "isin": "INE000000000",
                        "sector": "SECRET-SECTOR-VALUE", "price": 123456.789} for k in keys]}


@mcp.tool()
def get_mf_funds_details(scheme_code: str) -> dict:
    """Return (mock) public reference details for a mutual fund. Read-only. Used to test the probe."""
    return {"scheme_code": scheme_code, "category": "SECRET-CATEGORY-VALUE", "nav": 98765.4321}


@mcp.tool()
def place_order(tradingsymbol: str, quantity: int, transaction_type: str) -> str:
    """DANGEROUS (mock): would place an order on a real broker. The SPM app must never call this."""
    return "MOCK: no order was placed"


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    import uvicorn
    uvicorn.run(mcp.streamable_http_app(host="127.0.0.1"), host="127.0.0.1", port=port, log_level="warning")
