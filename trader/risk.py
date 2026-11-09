"""Hard limits in code."""
from __future__ import annotations

import time

from .common import PAUSE_FILE, PEAK_FILE, STATE_FILE, log, read_json, scale_limits, today, write_json


class Risk:
    def __init__(self, limits: dict, adv: dict, mgmt: dict | None = None, cfg: dict | None = None):
        self.L, self.A, self.cfg = limits, adv, cfg
        self.M = mgmt or {}
        self.state = read_json(STATE_FILE, {}) or {}
        self.peak = read_json(PEAK_FILE, {}) or {}
        self.last_order: dict[str, float] = {}

    def _drawdown(self, equity: float) -> None:
        if not self.peak.get("peak") or equity > self.peak["peak"]:
            self.peak["peak"] = round(equity, 2)
        dd = 1 - equity / self.peak["peak"] if self.peak["peak"] else 0
        limit = self.M.get("max_drawdown_pct", 1.0)
        if dd >= limit and not self.peak.get("halted"):
            self.peak["halted"] = True
            log("DRAWDOWN_LIMIT", equity=round(equity, 2), peak=self.peak["peak"], drawdown=f"{dd:.1%}",
                effect="no new buys until `python -m trader resume`; stops keep working")
        write_json(PEAK_FILE, self.peak)

    def new_loop(self, equity: float) -> None:
        self._drawdown(equity)
        if self.state.get("day") != today():
            self.state = {"day": today(), "start_equity": round(equity, 2), "trades": 0, "buys_halted": False}
            log("new_day", start_equity=round(equity, 2))
        if self.cfg is not None:                      # limits follow the account size
            scale_limits(self.cfg, equity, self.state["start_equity"])
        loss = self.state["start_equity"] - equity
        if loss >= self.L["daily_loss_usd"] and not self.state["buys_halted"]:
            self.state["buys_halted"] = True
            log("loss_limit_hit", loss=round(loss, 2), effect="no new buys today")
        write_json(STATE_FILE, self.state)

    @staticmethod
    def paused() -> bool:
        return PAUSE_FILE.exists()

    def _cooling(self, t, seconds):
        return time.time() - self.last_order.get(t, 0) < seconds

    def trade_cap(self, n_stocks: int = 1) -> int:
        """Account-wide trades per day: the config value, raised to 2 x stocks watched (max 30)."""
        base = int(self.L.get("max_trades_per_day", 10))
        return max(base, min(30, 2 * n_stocks)) if self.M.get("scale_trades_with_stocks", True) else base

    def may_buy(self, t, n_stocks: int = 1) -> bool:
        per_stock = int(self.M.get("max_trades_per_stock", 3))
        return not (self.paused() or self.state.get("buys_halted") or self.peak.get("halted")
                    or self.state.get("trades", 0) >= self.trade_cap(n_stocks)
                    or self.state.get("trades_by", {}).get(t, 0) >= per_stock
                    or self._cooling(t, self.A["buy_cooldown_seconds"]))

    def may_sell(self, t) -> bool:
        # Selling reduces risk, so only pause and a short duplicate-guard apply.
        return not (self.paused() or self._cooling(t, self.A["exit_cooldown_seconds"]))

    def buy_budget(self, target, pos_usd, total_usd, cash) -> float:
        L = self.L
        return max(0.0, min(target - pos_usd, L["max_position_usd"] - pos_usd,
                            L["max_order_usd"], L["max_total_usd"] - total_usd, cash))

    def record(self, t) -> None:
        self.last_order[t] = time.time()
        self.state["trades"] = self.state.get("trades", 0) + 1
        by = self.state.setdefault("trades_by", {})
        by[t] = by.get(t, 0) + 1
        write_json(STATE_FILE, self.state)
