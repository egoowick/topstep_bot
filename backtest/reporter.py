import json
from datetime import datetime
from backtest.engine import BacktestResult


class Reporter:
    def __init__(self, result: BacktestResult, strategy_name: str):
        self.result = result
        self.strategy_name = strategy_name

    def print_results(self):
        r = self.result

        print(f"\n{'=' * 60}")
        print(f"  BACKTEST RESULTS — {self.strategy_name.upper()}")
        print(f"{'=' * 60}")
        print(f"  Period:          {r.start_date} → {r.end_date}")
        print(f"  Timeframe:       {r.total_candles} candles")
        print(f"{'=' * 60}")
        print(f"  Trades:          {r.total_trades} total  ({r.winning_trades}W / {r.losing_trades}L)")
        print(f"  Win Rate:        {r.win_rate:.1f}%")
        print(f"  Profit Factor:   {r.profit_factor:.2f}")
        print(f"{'=' * 60}")
        print(f"  Starting:        ${r.starting_balance:>12,.2f}")
        print(f"  Ending:          ${r.ending_balance:>12,.2f}")
        print(f"  Net P&L:         ${r.net_pnl:>12,.2f}")
        print(f"  Avg Trade:       ${r.avg_trade_pnl:>12,.2f}")
        print(f"  Avg Win:         ${r.avg_win:>12,.2f}")
        print(f"  Avg Loss:        ${r.avg_loss:>12,.2f}")
        print(f"  Largest Win:     ${r.largest_win:>12,.2f}")
        print(f"  Largest Loss:    ${r.largest_loss:>12,.2f}")
        print(f"{'=' * 60}")
        print(f"  Max Drawdown:    ${r.max_drawdown:>12,.2f} ({r.max_drawdown_pct:.1f}%)")
        print(f"  Sharpe Ratio:    {r.sharpe_ratio:>12.2f}")
        print(f"{'=' * 60}")
        self._print_recent_trades(5)

    def _print_recent_trades(self, n: int):
        trades = self.result.trades_log
        if not trades:
            print("\n  No trades completed.")
            return

        print(f"\n  Last {min(n, len(trades))} trades:")
        print(f"  {'#':>3}  {'Dir':>4}  {'Entry':>10}  {'Exit':>10}  {'PnL':>12}  {'Result'}")
        print(f"  {'-'*60}")
        for i, t in enumerate(trades[-n:]):
            pct = (t["pnl"] / self.result.starting_balance) * 100
            pct_str = f"({pct:+.2f}%)"
            print(f"  {len(trades)-n+i+1:>3}  {t['direction']:>4}  {t['entry']:>10.2f}  {t['exit']:>10.2f}  ${t['pnl']:>10.2f}  {t['outcome']} {pct_str}")
        print()

    def save_json(self, path: str = None) -> str:
        if path is None:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = f"backtest_{self.strategy_name}_{ts}.json"

        data = {
            "strategy": self.strategy_name,
            "period": f"{self.result.start_date} → {self.result.end_date}",
            "summary": {
                "total_trades": self.result.total_trades,
                "winning_trades": self.result.winning_trades,
                "losing_trades": self.result.losing_trades,
                "win_rate": round(self.result.win_rate, 2),
                "net_pnl": round(self.result.net_pnl, 2),
                "gross_pnl": round(self.result.gross_pnl, 2),
                "max_drawdown": round(self.result.max_drawdown, 2),
                "max_drawdown_pct": round(self.result.max_drawdown_pct, 2),
                "sharpe_ratio": round(self.result.sharpe_ratio, 4),
                "profit_factor": round(self.result.profit_factor, 4),
                "avg_win": round(self.result.avg_win, 2),
                "avg_loss": round(self.result.avg_loss, 2),
                "largest_win": round(self.result.largest_win, 2),
                "largest_loss": round(self.result.largest_loss, 2),
            },
            "equity_curve": [
                {"time": str(e["time"]), "balance": round(e["balance"], 2)}
                for e in self.result.equity_curve
            ],
            "trades": self.result.trades_log,
        }

        with open(path, "w") as f:
            json.dump(data, f, indent=2)

        return path