"""STRATEGY TEMPLATE — copy this file to start a new strategy.

Steps:
1. Copy this file as `strategies/your_strategy_name.py`.
2. Rename the class.
3. Implement `on_candle`.
4. Override `reset_state` if you carry cross-candle state.
5. Register the class in `strategies/__init__.py`.
"""

from typing import Optional

from models import Candle, CandleDirection, Signal
from strategies.base_strategy import BaseStrategy


class NewStrategy(BaseStrategy):
    name = "New Strategy"

    def __init__(self, fast_period: int = 10, slow_period: int = 30):
        super().__init__()
        self.fast_period = fast_period
        self.slow_period = slow_period

    def on_candle(self, candles: list[Candle], target: str) -> Optional[Signal]:
        if len(candles) < self.slow_period:
            return None

        closes = [c.close for c in candles]
        fast_ma = sum(closes[-self.fast_period:]) / self.fast_period
        slow_ma = sum(closes[-self.slow_period:]) / self.slow_period
        prev_fast = sum(closes[-self.fast_period - 1:-1]) / self.fast_period
        prev_slow = sum(closes[-self.slow_period - 1:-1]) / self.slow_period
        price = candles[-1].close

        if target == "buy" and prev_fast <= prev_slow and fast_ma > slow_ma:
            stop = price - 5.0
            target_price = price + 10.0
            return Signal(
                timestamp=candles[-1].timestamp,
                direction=CandleDirection.BULLISH,
                entry_price=price,
                stop_loss=stop,
                target=target_price,
                r_r_ratio=2.0,
                confidence=0.75,
                components={"fast_ma": fast_ma, "slow_ma": slow_ma},
            )
        if target == "sell" and prev_fast >= prev_slow and fast_ma < slow_ma:
            stop = price + 5.0
            target_price = price - 10.0
            return Signal(
                timestamp=candles[-1].timestamp,
                direction=CandleDirection.BEARISH,
                entry_price=price,
                stop_loss=stop,
                target=target_price,
                r_r_ratio=2.0,
                confidence=0.75,
                components={"fast_ma": fast_ma, "slow_ma": slow_ma},
            )
        return None
