"""Base interface for trading strategies.

A strategy is a pure signal generator: given a sequence of candles and a
direction hint ("buy" or "sell"), produce a Signal or return None.

Position state is owned by the bot (live) or backtest engine; the optional
`position` attribute is preserved for the backtest engine's tracking convenience.

Add a new strategy by:
1. Creating `strategies/your_strategy_name.py` with `class YourStrategy(BaseStrategy)`.
2. Implementing `on_candle(candles, target) -> Optional[Signal]`.
3. Overriding `reset_state()` if your strategy carries cross-candle state
   (e.g., a pending sweep).
4. Registering it in `strategies/__init__.py`.
"""

from abc import ABC, abstractmethod
from typing import Optional

from models import Candle, Position, Signal


class BaseStrategy(ABC):
    name: str = "BaseStrategy"

    def __init__(self):
        self.position: Optional[Position] = None

    @abstractmethod
    def on_candle(self, candles: list[Candle], target: str) -> Optional[Signal]:
        ...

    def reset_state(self) -> None:
        """Clear any state carried across bars. Default: no-op."""

    def open_position(self, signal: Signal, size: int) -> None:
        self.position = Position(
            entry_price=signal.entry_price,
            direction=signal.direction,
            size=size,
            stop_loss=signal.stop_loss,
            target=signal.target,
            opened_at=signal.timestamp,
        )

    def close_position(self) -> None:
        self.position = None
