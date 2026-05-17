from typing import Optional

from models import Candle, CandleDirection, FairValueGap, LiquiditySweep, OrderBlock


class SweepDetector:
    def detect_sweep(
        self,
        candles: list[Candle],
        level: float,
        direction: CandleDirection,
        wick_threshold: float = 0.7,
    ) -> Optional[LiquiditySweep]:
        if len(candles) < 2:
            return None

        candle = candles[-1]
        if candle.range <= 0:
            return None

        if direction == CandleDirection.BULLISH:
            if candle.low > level:
                return None
            wick_ratio = (level - candle.low) / candle.range
            if wick_ratio < wick_threshold:
                return None
            depth = level - candle.low
        else:
            if candle.high < level:
                return None
            wick_ratio = (candle.high - level) / candle.range
            if wick_ratio < wick_threshold:
                return None
            depth = candle.high - level

        return LiquiditySweep(
            timestamp=candle.timestamp,
            direction=direction,
            swept_level=level,
            sweep_depth=depth,
            candle=candle,
            source_type="swing",
        )

    def detect_retest(
        self,
        candles: list[Candle],
        level: float,
        direction: CandleDirection,
    ) -> bool:
        if len(candles) < 3:
            return False
        recent = candles[-1]
        if direction == CandleDirection.BULLISH:
            return recent.low <= level
        return recent.high >= level

    def is_sweep_retested_and_reclaimed(
        self,
        candles: list[Candle],
        sweep: LiquiditySweep,
    ) -> bool:
        if len(candles) < 3:
            return False
        candle = candles[-1]
        if sweep.direction == CandleDirection.BULLISH:
            return candle.close > sweep.swept_level and candle.is_bullish
        return candle.close < sweep.swept_level and candle.is_bearish


class FVGDetector:
    def detect_fvg(self, candles: list[Candle]) -> Optional[FairValueGap]:
        if len(candles) < 3:
            return None

        c1 = candles[-3]
        c3 = candles[-1]

        if c3.low > c1.high:
            gap_low = c1.high
            gap_high = c3.low
            return FairValueGap(
                timestamp=c3.timestamp,
                direction=CandleDirection.BULLISH,
                high=gap_high,
                low=gap_low,
                midpoint=(gap_high + gap_low) / 2,
            )

        if c3.high < c1.low:
            gap_low = c3.high
            gap_high = c1.low
            return FairValueGap(
                timestamp=c3.timestamp,
                direction=CandleDirection.BEARISH,
                high=gap_high,
                low=gap_low,
                midpoint=(gap_high + gap_low) / 2,
            )

        return None

    def detect_all_fvgs(self, candles: list[Candle]) -> list[FairValueGap]:
        fvgs = []
        for i in range(2, len(candles)):
            fvg = self.detect_fvg(candles[: i + 1])
            if fvg:
                fvgs.append(fvg)
        return fvgs


class DisplacementDetector:
    def __init__(self, body_threshold: float = 0.6, wick_threshold: float = 0.8):
        self.body_threshold = body_threshold
        self.wick_threshold = wick_threshold

    def is_displacement_candle(self, candle: Candle) -> bool:
        return candle.is_displacement(self.body_threshold)

    def is_wick_displacement(self, candle: Candle) -> bool:
        return candle.is_wick_displacement(self.wick_threshold)

    def detect_displacement_sequence(
        self,
        candles: list[Candle],
        direction: CandleDirection,
        consecutive: int = 2,
    ) -> bool:
        if len(candles) < consecutive:
            return False
        for i in range(consecutive):
            candle = candles[-(i + 1)]
            if candle.direction != direction:
                return False
            if not candle.is_displacement(self.body_threshold):
                return False
        return True

    def strong_rejection_candle(
        self,
        candles: list[Candle],
        sweep: LiquiditySweep,
    ) -> bool:
        if len(candles) < 2:
            return False
        rejection = candles[-1]
        if sweep.direction == CandleDirection.BULLISH:
            return (
                rejection.is_bullish
                and rejection.lower_wick > rejection.body_size * 2
                and rejection.close > sweep.swept_level
            )
        return (
            rejection.is_bearish
            and rejection.upper_wick > rejection.body_size * 2
            and rejection.close < sweep.swept_level
        )


class OrderBlockDetector:
    def detect_bearish_ob(self, candles: list[Candle]) -> Optional[OrderBlock]:
        if len(candles) < 2:
            return None
        for i in range(len(candles) - 1, max(0, len(candles) - 10), -1):
            candle = candles[i]
            if candle.is_bearish:
                return OrderBlock(
                    timestamp=candle.timestamp,
                    direction=CandleDirection.BEARISH,
                    high=candle.high,
                    low=candle.low,
                )
        return None

    def detect_bullish_ob(self, candles: list[Candle]) -> Optional[OrderBlock]:
        if len(candles) < 2:
            return None
        for i in range(len(candles) - 1, max(0, len(candles) - 10), -1):
            candle = candles[i]
            if candle.is_bullish:
                return OrderBlock(
                    timestamp=candle.timestamp,
                    direction=CandleDirection.BULLISH,
                    high=candle.high,
                    low=candle.low,
                )
        return None
