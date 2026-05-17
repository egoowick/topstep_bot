import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from instruments import get_instrument
from models import Candle, CandleDirection, Position
from risk_manager import RiskConfig, RiskManager


# Bars-per-year lookup for Sharpe annualization. Assumes a ~23h futures session.
# Daily uses the standard 252 trading days.
BARS_PER_YEAR = {
    "minute_1":  252 * 23 * 60,   # 347,760
    "minute_5":  252 * 23 * 12,   # 69,552
    "minute_15": 252 * 23 * 4,    # 23,184
    "hour_1":    252 * 23,        # 5,796
    "daily":     252,
}


@dataclass
class BacktestConfig:
    strategy_name: str = "aplus"
    contract_symbol: str = "CON.F.US.MNQ.M26"
    account_id: str = ""
    days_back: int = 30
    timeframe: str = "minute_1"
    initial_balance: float = 100000.0
    commission_per_contract: float = 2.50
    slippage_ticks: float = 0.25
    csv_path: str = ""
    csv_timeframe: str = ""
    risk_config: Optional[RiskConfig] = None  # if None, uses RiskConfig defaults


@dataclass
class BacktestResult:
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    net_pnl: float = 0.0
    gross_pnl: float = 0.0
    max_drawdown: float = 0.0
    max_drawdown_pct: float = 0.0
    sharpe_ratio: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    largest_win: float = 0.0
    largest_loss: float = 0.0
    avg_trade_pnl: float = 0.0
    profit_factor: float = 0.0
    starting_balance: float = 0.0
    ending_balance: float = 0.0
    equity_curve: list = field(default_factory=list)
    trades_log: list = field(default_factory=list)
    start_date: str = ""
    end_date: str = ""
    total_candles: int = 0
    open_position_at_end: bool = False
    unrealized_pnl_at_end: float = 0.0


class Backtester:
    def __init__(self, config: BacktestConfig, strategy_class, username: str = "", api_key: str = ""):
        self.config = config
        self.strategy_class = strategy_class
        self.username = username
        self.api_key = api_key
        self.broker = None
        self.candles: list[Candle] = []
        self.strategy = None
        self.instrument = get_instrument(config.contract_symbol)
        # Bar-time clock: RiskManager's daily roll uses the CURRENT BAR's timestamp,
        # not wall-clock. This is what makes max_daily_loss / max_trades_per_day
        # apply per-trading-day across the backtest, not across the whole run.
        self._current_bar_time: datetime = datetime.now()
        self.risk: RiskManager = RiskManager(
            config.risk_config or RiskConfig(),
            instrument=self.instrument,
            clock=lambda: self._current_bar_time,
        )
        self.result = BacktestResult()

    def load_csv(self, csv_path: str = None) -> list[Candle]:
        path = csv_path or self.config.csv_path
        if not path or not os.path.exists(path):
            raise FileNotFoundError(f"CSV file not found: {path}")

        print(f"Loading CSV: {path}")
        candles = []

        with open(path, "r") as f:
            f.readline()  # skip header
            for line in f:
                parts = line.strip().split(",")
                if len(parts) < 5:
                    continue
                try:
                    dt = datetime.fromisoformat(parts[0].strip())
                    o = float(parts[1])
                    h = float(parts[2])
                    l = float(parts[3])
                    c = float(parts[4])
                    v = float(parts[5]) if len(parts) > 5 else 0
                    candles.append(Candle(timestamp=dt, open=o, high=h, low=l, close=c, volume=v))
                except (ValueError, IndexError):
                    continue

        candles.sort(key=lambda x: x.timestamp)
        if candles:
            self.result.start_date = candles[0].timestamp.strftime("%Y-%m-%d")
            self.result.end_date = candles[-1].timestamp.strftime("%Y-%m-%d")
            self.result.total_candles = len(candles)
        print(f"Loaded {len(candles)} bars from {self.result.start_date} to {self.result.end_date}")
        self.candles = candles
        return candles

    async def fetch_bars(self):
        if self.config.csv_path:
            self.load_csv(self.config.csv_path)
            return self.candles

        from topstep import BarUnit

        unit_map = {
            "minute_1":  (BarUnit.MINUTE, 1),
            "minute_5":  (BarUnit.MINUTE, 5),
            "minute_15": (BarUnit.MINUTE, 15),
            "hour_1":    (BarUnit.HOUR, 1),
            "daily":     (BarUnit.DAY, 1),
        }
        unit, number = unit_map.get(self.config.timeframe, (BarUnit.MINUTE, 1))

        end = datetime.now(timezone.utc)
        start = end - timedelta(days=self.config.days_back)
        print(f"Fetching {self.config.days_back} days of {self.config.timeframe} data...")

        from bot import TopstepBroker

        self.broker = TopstepBroker(
            self.username,
            self.api_key,
            self.config.account_id,
            self.config.contract_symbol,
        )
        await self.broker.connect()
        bars = await self.broker._client.history.retrieve_bars(
            contract_id=self.broker._contract.id,
            start=start, end=end, unit=unit, unit_number=number,
        )
        self.candles = [
            Candle(
                timestamp=bar.timestamp,
                open=float(bar.open), high=float(bar.high),
                low=float(bar.low), close=float(bar.close),
                volume=float(getattr(bar, "volume", 0)),
            )
            for bar in bars
        ]
        await self.broker.close()
        if self.candles:
            self.result.start_date = self.candles[0].timestamp.strftime("%Y-%m-%d")
            self.result.end_date = self.candles[-1].timestamp.strftime("%Y-%m-%d")
            self.result.total_candles = len(self.candles)
        print(f"Loaded {len(self.candles)} bars from {self.result.start_date} to {self.result.end_date}")
        return self.candles

    def run(self):
        self.strategy = self.strategy_class()
        balance = self.config.initial_balance
        self.result.starting_balance = balance
        peak = balance

        print(f"Running backtest: {self.result.start_date} -> {self.result.end_date}")
        print(f"Starting balance: ${balance:,.2f}\n")

        position = None
        candles = self.candles
        slippage_price = self.config.slippage_ticks * self.instrument.tick_size

        # Initialize bar-time clock and reset RiskManager state to the data's
        # first day so daily caps apply per trading-day, not across the whole run.
        if candles:
            self._current_bar_time = candles[0].timestamp
            self.risk.state.trading_date = candles[0].timestamp.date()

        for i in range(1, len(candles)):
            self._current_bar_time = candles[i].timestamp
            if not position and self.risk.can_open_position():
                # See note in trading_bot._process_candle: don't reset state
                # between passes; strategy may need cross-bar memory.
                for direction in ("buy", "sell"):
                    signal = self.strategy.on_candle(candles[: i + 1], direction)
                    if signal is None or not self.risk.validate_signal(signal):
                        continue
                    size = self.risk.calculate_position_size(signal, balance)
                    if size <= 0:
                        continue
                    entry = (
                        signal.entry_price + slippage_price
                        if signal.direction == CandleDirection.BULLISH
                        else signal.entry_price - slippage_price
                    )
                    position = Position(
                        entry_price=entry,
                        direction=signal.direction,
                        size=size,
                        stop_loss=signal.stop_loss,
                        target=signal.target,
                        opened_at=candles[i].timestamp,
                    )
                    self.strategy.open_position(signal, size)
                    break

            if position:
                position.update_pnl(candles[i].close)
                outcome = None
                if position.is_stopped_out(candles[i].close):
                    outcome = "stopped_out"
                elif position.is_target_hit(candles[i].close):
                    outcome = "target_hit"

                if outcome is not None:
                    pnl_points = position.pnl  # = (price_delta) * size
                    pnl_dollars = pnl_points * self.instrument.point_value
                    commission = self.config.commission_per_contract * position.size * 2
                    pnl_net = pnl_dollars - commission
                    balance += pnl_net
                    self.result.trades_log.append(
                        self._trade_dict(position, candles[i], pnl_net, outcome)
                    )
                    self.risk.record_trade(pnl_net, outcome)
                    position = None
                    self.strategy.position = None
                    self.strategy.reset_state()

            self.result.equity_curve.append({"time": candles[i].timestamp, "balance": balance})
            peak = max(peak, balance)
            dd = peak - balance
            if dd > self.result.max_drawdown:
                self.result.max_drawdown = dd
                self.result.max_drawdown_pct = (dd / peak * 100) if peak > 0 else 0

        # EOF: do NOT add open-position unrealized PnL to balance.
        # Report it separately so realized stats are accurate.
        if position is not None:
            position.update_pnl(candles[-1].close)
            unrealized_dollars = position.pnl * self.instrument.point_value
            self.result.open_position_at_end = True
            self.result.unrealized_pnl_at_end = round(unrealized_dollars, 2)
            print(
                f"\n[INFO] Position still open at end of data: "
                f"{position.direction.value} {position.size} @ {position.entry_price:.2f}, "
                f"unrealized ${unrealized_dollars:,.2f} (not counted in net P&L)"
            )

        self._finalize_results(balance)
        return self.result

    def _trade_dict(self, position: Position, candle: Candle, pnl: float, outcome: str) -> dict:
        return {
            "entry_time": position.opened_at.isoformat() if hasattr(position.opened_at, "isoformat") else str(position.opened_at),
            "exit_time": candle.timestamp.isoformat() if hasattr(candle.timestamp, "isoformat") else str(candle.timestamp),
            "direction": position.direction.value,
            "entry": round(position.entry_price, 2),
            "exit": round(candle.close, 2),
            "size": position.size,
            "pnl": round(pnl, 2),
            "outcome": outcome,
        }

    def _finalize_results(self, balance: float):
        r = self.result
        r.ending_balance = balance
        r.net_pnl = balance - self.config.initial_balance

        winners = [t for t in r.trades_log if t["outcome"] == "target_hit"]
        losers = [t for t in r.trades_log if t["outcome"] == "stopped_out"]

        r.total_trades = len(winners) + len(losers)
        r.winning_trades = len(winners)
        r.losing_trades = len(losers)
        r.win_rate = (r.winning_trades / r.total_trades * 100) if r.total_trades > 0 else 0

        gross_wins = sum(t["pnl"] for t in winners)
        gross_losses = abs(sum(t["pnl"] for t in losers)) if losers else 0
        r.profit_factor = (gross_wins / gross_losses) if gross_losses > 0 else 0

        r.gross_pnl = gross_wins + sum(t["pnl"] for t in losers)
        r.avg_win = gross_wins / len(winners) if winners else 0
        r.avg_loss = sum(t["pnl"] for t in losers) / len(losers) if losers else 0
        r.largest_win = max(t["pnl"] for t in winners) if winners else 0
        r.largest_loss = min(t["pnl"] for t in losers) if losers else 0
        r.avg_trade_pnl = r.gross_pnl / r.total_trades if r.total_trades > 0 else 0

        r.sharpe_ratio = self._compute_sharpe(r.equity_curve)

    def _compute_sharpe(self, equity_curve: list) -> float:
        if len(equity_curve) < 3:
            return 0.0
        returns = []
        for i in range(1, len(equity_curve)):
            prev = equity_curve[i - 1]["balance"]
            curr = equity_curve[i]["balance"]
            if prev > 0:
                returns.append((curr - prev) / prev)
        if not returns:
            return 0.0
        n = len(returns)
        mean_ret = sum(returns) / n
        variance = sum((x - mean_ret) ** 2 for x in returns) / n
        std_ret = math.sqrt(variance)
        if std_ret <= 0:
            return 0.0
        bars_per_year = BARS_PER_YEAR.get(self.config.timeframe, 252)
        return mean_ret / std_ret * math.sqrt(bars_per_year)

    def summary(self) -> dict:
        r = self.result
        return {
            "strategy": self.config.strategy_name,
            "period": f"{r.start_date} -> {r.end_date}",
            "trades": r.total_trades,
            "win_rate": f"{r.win_rate:.1f}%",
            "net_pnl": f"${r.net_pnl:,.2f}",
            "max_dd": f"${r.max_drawdown:,.2f} ({r.max_drawdown_pct:.1f}%)",
            "sharpe": f"{r.sharpe_ratio:.2f}",
            "pf": f"{r.profit_factor:.2f}",
            "open_at_end": r.open_position_at_end,
        }
