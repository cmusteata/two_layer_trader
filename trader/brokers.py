"""Paper broker (fake money, real prices from Yahoo Finance)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .common import PAPER_FILE, read_json, write_json


@dataclass
class Position:
    qty: float
    avg_cost: float


@dataclass
class Result:
    ok: bool
    fill_price: float | None = None
    message: str = ""
    order_id: str | None = None
    unknown: bool = False                 # (r162, RULES.md O6) no answer: the order may or may not have reached the broker


class AccountUnknown(RuntimeError):
    """(r162, RULES.md S7) The account reply had no cash figure: read again, never size an order from it."""


class Broker:
    """Interface shared by PaperBroker and RobinhoodBroker."""
    gives_spread = False                  # (r159) True: the broker quotes bid and ask, so a missing spread is "unknown" (rule O1)

    def spread_pct(self, t):
        return None                       # unknown (paper): spread guard not applied

    def prev_close(self, t):
        return None                       # unknown (paper): leader / breadth checks not applied
    def equity(self, prices):
        return self.cash() + sum(p.qty * prices.get(t, p.avg_cost) for t, p in self.positions().items())


class YahooPrices:
    def quotes(self, tickers):
        import yfinance as yf
        from .universe import quiet
        out = {}
        for t in tickers:
            try:
                with quiet():
                    px = yf.Ticker(t).fast_info["last_price"]
                if px and not math.isnan(px):
                    out[t] = float(px)
            except Exception:
                pass
        return out


class PaperBroker(Broker):
    def __init__(self, starting_cash: float, prices=None):
        self.prices = prices or YahooPrices()
        self.acct = read_json(PAPER_FILE) or {"cash": starting_cash, "positions": {}}
        self.last = {}

    def quotes(self, tickers):
        q = self.prices.quotes(tickers)
        self.last = {**self.last, **q}            # several quote requests per loop (r67): keep them all
        return q

    def cash(self):
        return self.acct["cash"]

    def positions(self):
        return {t: Position(**p) for t, p in self.acct["positions"].items() if p["qty"] > 0}

    def place_order(self, t, side, qty, limit, session="regular"):
        px = self.last.get(t)
        if px is None or (px > limit if side == "buy" else px < limit):
            return Result(False, message="price moved past limit")
        pos = self.acct["positions"].setdefault(t, {"qty": 0.0, "avg_cost": 0.0})
        if side == "buy":
            if qty * px > self.acct["cash"] + 1e-9:
                return Result(False, message="not enough cash")
            pos["avg_cost"] = (pos["qty"] * pos["avg_cost"] + qty * px) / (pos["qty"] + qty)
            pos["qty"] += qty
            self.acct["cash"] -= qty * px
        else:
            qty = min(qty, pos["qty"])
            pos["qty"] -= qty
            self.acct["cash"] += qty * px
        write_json(PAPER_FILE, self.acct)
        return Result(True, px, "paper fill")
