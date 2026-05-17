import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Callable, Optional

from instruments import Instrument, dollars_per_contract, ticks_between
from models import Signal

log = logging.getLogger(__name__)


@dataclass
class RiskConfig:
    risk_per_trade_pct: float = 0.01
    max_risk_per_trade: float = 200.0
    max_daily_loss: float = 300.0
    max_trades_per_day: int = 5
    min_r_r_ratio: float = 2.0
    max_position_size: int = 10


@dataclass
class TradeRecord:
    pnl: float
    outcome: str
    timestamp: datetime


@dataclass
class RiskState:
    trading_date: date
    daily_pnl: float = 0.0
    trades_today: int = 0
    trades: list[TradeRecord] = field(default_factory=list)


class RiskManager:
    def __init__(
        self,
        config: RiskConfig,
        instrument: Instrument,
        clock: Optional[Callable[[], datetime]] = None,
    ):
        self.config = config
        self.instrument = instrument
        self._clock = clock or datetime.now
        self.state = RiskState(trading_date=self._clock().date())

    def calculate_position_size(self, signal: Signal, account_balance: float) -> int:
        risk_budget = min(
            self.config.max_risk_per_trade,
            account_balance * self.config.risk_per_trade_pct,
        )
        risk_per_contract = dollars_per_contract(
            signal.entry_price, signal.stop_loss, self.instrument,
        )
        if risk_per_contract <= 0:
            log.warning("Signal has zero stop distance — refusing to size")
            return 0
        size = int(risk_budget // risk_per_contract)
        return max(0, min(size, self.config.max_position_size))

    def validate_signal(self, signal: Signal) -> bool:
        if signal.r_r_ratio < self.config.min_r_r_ratio:
            log.warning(
                f"Signal rejected: R:R {signal.r_r_ratio:.2f} < {self.config.min_r_r_ratio}"
            )
            return False
        return True

    def can_open_position(self) -> bool:
        self._roll_day_if_needed()
        if self.state.daily_pnl <= -self.config.max_daily_loss:
            log.warning(f"Daily loss limit reached: ${self.state.daily_pnl:.2f}")
            return False
        if self.state.trades_today >= self.config.max_trades_per_day:
            log.warning(f"Max trades per day reached: {self.state.trades_today}")
            return False
        return True

    def record_trade(self, pnl: float, outcome: str) -> None:
        self._roll_day_if_needed()
        ts = self._clock()
        self.state.trades.append(TradeRecord(pnl=pnl, outcome=outcome, timestamp=ts))
        self.state.daily_pnl += pnl
        self.state.trades_today += 1
        log.info(
            f"Trade recorded: {outcome} PnL ${pnl:.2f} | "
            f"Daily PnL ${self.state.daily_pnl:.2f} | Trades today {self.state.trades_today}"
        )

    def _roll_day_if_needed(self) -> None:
        today = self._clock().date()
        if today != self.state.trading_date:
            log.info(
                f"Daily risk state rolled: {self.state.trading_date} → {today}"
            )
            self.state.trading_date = today
            self.state.daily_pnl = 0.0
            self.state.trades_today = 0
            self.state.trades.clear()

    def get_stop_loss_ticks(self, signal: Signal) -> float:
        return ticks_between(signal.entry_price, signal.stop_loss, self.instrument)

    def get_target_ticks(self, signal: Signal) -> float:
        return ticks_between(signal.target, signal.entry_price, self.instrument)

    def to_dict(self) -> dict:
        return {
            "trading_date": self.state.trading_date.isoformat(),
            "daily_pnl": self.state.daily_pnl,
            "trades_today": self.state.trades_today,
            "trades": [
                {
                    "pnl": t.pnl,
                    "outcome": t.outcome,
                    "timestamp": t.timestamp.isoformat(),
                }
                for t in self.state.trades
            ],
        }

    def load_from_dict(self, data: dict) -> None:
        # Build the new state first; only swap in if all fields parse cleanly,
        # so a partial parse never leaves self.state half-mutated.
        new_state = RiskState(
            trading_date=date.fromisoformat(data["trading_date"]),
            daily_pnl=float(data["daily_pnl"]),
            trades_today=int(data["trades_today"]),
            trades=[
                TradeRecord(
                    pnl=float(t["pnl"]),
                    outcome=t["outcome"],
                    timestamp=datetime.fromisoformat(t["timestamp"]),
                )
                for t in data.get("trades", [])
            ],
        )
        self.state = new_state
        # If loaded state is from a prior trading day, roll forward
        self._roll_day_if_needed()
