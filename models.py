from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional


class CandleDirection(Enum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


@dataclass
class Candle:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open

    @property
    def body_size(self) -> float:
        return abs(self.close - self.open)

    @property
    def upper_wick(self) -> float:
        return self.high - max(self.open, self.close)

    @property
    def lower_wick(self) -> float:
        return min(self.open, self.close) - self.low

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def direction(self) -> CandleDirection:
        if self.close > self.open:
            return CandleDirection.BULLISH
        elif self.close < self.open:
            return CandleDirection.BEARISH
        return CandleDirection.NEUTRAL

    def is_displacement(self, threshold: float = 0.6) -> bool:
        if self.direction == CandleDirection.NEUTRAL:
            return False
        body = self.body_size
        total_range = self.range
        if total_range == 0:
            return False
        return body / total_range >= threshold

    def is_wick_displacement(self, wick_ratio: float = 0.8) -> bool:
        if self.direction == CandleDirection.NEUTRAL:
            return False
        relevant_wick = self.upper_wick if self.is_bearish else self.lower_wick
        return relevant_wick / self.range >= wick_ratio


@dataclass
class SwingHigh:
    timestamp: datetime
    price: float
    index: int
    is_equal: bool = False
    is_session: bool = False
    is_trendline: bool = False
    is_consolidation: bool = False


@dataclass
class SwingLow:
    timestamp: datetime
    price: float
    index: int
    is_equal: bool = False
    is_session: bool = False
    is_trendline: bool = False
    is_consolidation: bool = False


@dataclass
class LiquiditySweep:
    timestamp: datetime
    direction: CandleDirection
    swept_level: float
    sweep_depth: float
    candle: Candle
    source_type: str


@dataclass
class FairValueGap:
    timestamp: datetime
    direction: CandleDirection
    high: float
    low: float
    midpoint: float
    filled: bool = False
    fill_timestamp: Optional[datetime] = None

    @property
    def range_size(self) -> float:
        return self.high - self.low

    def contains_price(self, price: float) -> bool:
        return self.low <= price <= self.high

    def is_filled(self, current_price: float) -> bool:
        if self.direction == CandleDirection.BULLISH:
            return current_price >= self.low
        else:
            return current_price <= self.high


@dataclass
class OrderBlock:
    timestamp: datetime
    direction: CandleDirection
    high: float
    low: float
    strength: float = 1.0
    used: bool = False

    @property
    def midpoint(self) -> float:
        return (self.high + self.low) / 2

    @property
    def range_size(self) -> float:
        return self.high - self.low

    def contains_price(self, price: float) -> bool:
        return self.low <= price <= self.high


@dataclass
class Signal:
    timestamp: datetime
    direction: CandleDirection
    entry_price: float
    stop_loss: float
    target: float
    r_r_ratio: float
    confidence: float
    components: dict
    sweep: Optional[LiquiditySweep] = None
    fvg: Optional[FairValueGap] = None


@dataclass
class Position:
    entry_price: float
    direction: CandleDirection
    size: int
    stop_loss: float
    target: float
    opened_at: datetime
    pnl: float = 0.0

    @property
    def is_open(self) -> bool:
        return self.pnl == 0.0

    def update_pnl(self, current_price: float):
        if self.direction == CandleDirection.BULLISH:
            self.pnl = (current_price - self.entry_price) * self.size
        else:
            self.pnl = (self.entry_price - current_price) * self.size

    def is_stopped_out(self, current_price: float) -> bool:
        if self.direction == CandleDirection.BULLISH:
            return current_price <= self.stop_loss
        return current_price >= self.stop_loss

    def is_target_hit(self, current_price: float) -> bool:
        if self.direction == CandleDirection.BULLISH:
            return current_price >= self.target
        return current_price <= self.target