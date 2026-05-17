"""A+ Buy/Sell Setup Strategy.

Liquidity Sweep -> Fair Value Gap -> Displacement Confirmation -> Entry on retrace.

Steps:
1. Identify obvious lows/highs (equal lows, session lows, trendline lows).
2. Wait for the sweep (fast move past lows/highs, stops triggered).
3. Look for displacement back the other way (strong reclaiming candle).
4. Enter on retrace into the FVG/order block.
5. Stop beyond the sweep, target opposing liquidity.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from analyzer import MarketStructureAnalyzer
from detectors import (
    DisplacementDetector,
    FVGDetector,
    OrderBlockDetector,
    SweepDetector,
)
from models import (
    Candle,
    CandleDirection,
    FairValueGap,
    LiquiditySweep,
    OrderBlock,
    Signal,
)
from strategies.base_strategy import BaseStrategy

log = logging.getLogger(__name__)


@dataclass
class APlusConfig:
    sweep_wick_threshold: float = 0.7
    displacement_body_threshold: float = 0.6
    displacement_wick_threshold: float = 0.8
    min_fvg_size: float = 2.0
    equal_level_tolerance: float = 0.5
    swing_lookback: int = 5
    min_r_r: float = 2.0


class APlusStrategy(BaseStrategy):
    name: str = "A+ Buy Setup"

    def __init__(self, config: Optional[APlusConfig] = None):
        super().__init__()
        self.config = config or APlusConfig()
        self.sweep_detector = SweepDetector()
        self.fvg_detector = FVGDetector()
        self.displacement_detector = DisplacementDetector()
        self.ob_detector = OrderBlockDetector()
        self.msa = MarketStructureAnalyzer()
        self.current_sweep: Optional[LiquiditySweep] = None
        self.current_fvg: Optional[FairValueGap] = None
        self.pending_signal: Optional[Signal] = None
        self.sweeps: list[LiquiditySweep] = []
        self.fvgs: list[FairValueGap] = []
        self.bullish_ob: Optional[OrderBlock] = None
        self.bearish_ob: Optional[OrderBlock] = None

    def reset_state(self) -> None:
        self.current_sweep = None
        self.current_fvg = None
        self.pending_signal = None

    def on_candle(self, candles: list[Candle], target: str) -> Optional[Signal]:
        if len(candles) < 10:
            return None

        self._update_levels(candles)
        direction = CandleDirection.BULLISH if target == "buy" else CandleDirection.BEARISH

        sweep = self._detect_sweep(candles, direction)
        if sweep and not self.current_sweep:
            self.current_sweep = sweep
            self.sweeps.append(sweep)
            log.info(f"Sweep detected: {sweep.direction.value} sweep of {sweep.swept_level}")

        if not self.current_sweep:
            return None

        if not self.sweep_detector.is_sweep_retested_and_reclaimed(candles, self.current_sweep):
            return None

        log.info(f"Sweep reclaimed at {candles[-1].close}")
        fvg = self.fvg_detector.detect_fvg(candles)
        if fvg is None or fvg.range_size < self.config.min_fvg_size:
            return None

        self.current_fvg = fvg
        self.fvgs.append(fvg)
        log.info(f"FVG detected: {fvg.direction.value} {fvg.low}-{fvg.high}")

        if not self._check_displacement(candles, direction):
            return None

        signal = self._build_signal(candles, direction)
        if signal is not None:
            self.pending_signal = signal
        return signal

    def _detect_sweep(self, candles: list[Candle], direction: CandleDirection) -> Optional[LiquiditySweep]:
        for level in self._get_liquidity_levels(candles, direction):
            sweep = self.sweep_detector.detect_sweep(
                candles, level, direction, self.config.sweep_wick_threshold
            )
            if sweep:
                return sweep
        return None

    def _get_liquidity_levels(self, candles: list[Candle], direction: CandleDirection) -> list[float]:
        levels: list[float] = []
        key_levels = self.msa.identify_key_levels(candles)
        if direction == CandleDirection.BULLISH:
            for low in key_levels.get("equal_lows", []):
                levels.append(low.price)
            recent_low = self.msa.recent_low(candles)
            if recent_low not in levels:
                levels.append(recent_low)
            range_low = self.msa.range_low(candles[-50:])
            if range_low not in levels:
                levels.append(range_low)
        else:
            for high in key_levels.get("equal_highs", []):
                levels.append(high.price)
            recent_high = self.msa.recent_high(candles)
            if recent_high not in levels:
                levels.append(recent_high)
            range_high = self.msa.range_high(candles[-50:])
            if range_high not in levels:
                levels.append(range_high)
        return sorted(levels, reverse=(direction == CandleDirection.BEARISH))

    def _check_displacement(self, candles: list[Candle], direction: CandleDirection) -> bool:
        if len(candles) < 2:
            return False
        recent = candles[-1]
        if recent.direction != direction:
            return False
        if not recent.is_displacement(self.config.displacement_body_threshold):
            return False
        return self.sweep_detector.strong_rejection_candle(candles, self.current_sweep)

    def _build_signal(self, candles: list[Candle], direction: CandleDirection) -> Optional[Signal]:
        sweep = self.current_sweep
        fvg = self.current_fvg
        if not sweep or not fvg:
            return None

        entry_price = fvg.midpoint
        if direction == CandleDirection.BULLISH:
            stop_loss = sweep.swept_level - (fvg.range_size * 0.5)
            target = self._find_target(candles, CandleDirection.BULLISH)
        else:
            stop_loss = sweep.swept_level + (fvg.range_size * 0.5)
            target = self._find_target(candles, CandleDirection.BEARISH)

        risk = abs(entry_price - stop_loss)
        reward = abs(target - entry_price)
        r_r = reward / risk if risk > 0 else 0
        if r_r < self.config.min_r_r:
            log.info(f"Signal skipped: R:R {r_r:.2f} below minimum {self.config.min_r_r}")
            return None

        return Signal(
            timestamp=candles[-1].timestamp,
            direction=direction,
            entry_price=entry_price,
            stop_loss=stop_loss,
            target=target,
            r_r_ratio=r_r,
            confidence=self._calculate_confidence(candles, direction),
            components={
                "sweep_price": sweep.swept_level,
                "fvg_high": fvg.high,
                "fvg_low": fvg.low,
                "fvg_midpoint": fvg.midpoint,
            },
            sweep=sweep,
            fvg=fvg,
        )

    def _find_target(self, candles: list[Candle], direction: CandleDirection) -> float:
        levels = self.msa.identify_key_levels(candles)
        if direction == CandleDirection.BULLISH:
            targets = [h.price for h in levels.get("swing_highs", []) if h.price > candles[-1].close]
            session_high = self.msa.recent_high(candles, 30)
            if session_high not in targets:
                targets.append(session_high)
            return max(targets) if targets else candles[-1].close + 20
        targets = [l.price for l in levels.get("swing_lows", []) if l.price < candles[-1].close]
        session_low = self.msa.recent_low(candles, 30)
        if session_low not in targets:
            targets.append(session_low)
        return min(targets) if targets else candles[-1].close - 20

    def _calculate_confidence(self, candles: list[Candle], direction: CandleDirection) -> float:
        score = 0.0
        if self.sweeps:
            score += 0.3
        if self.current_fvg and self.current_fvg.range_size >= self.config.min_fvg_size * 2:
            score += 0.2
        if candles[-1].is_displacement(0.7):
            score += 0.2
        ob = self.bullish_ob if direction == CandleDirection.BULLISH else self.bearish_ob
        if ob:
            score += 0.15
        if len(candles) > 50:
            score += 0.15
        return min(score, 1.0)

    def _update_levels(self, candles: list[Candle]) -> None:
        self.bullish_ob = self.ob_detector.detect_bullish_ob(candles)
        self.bearish_ob = self.ob_detector.detect_bearish_ob(candles)

    def open_position(self, signal: Signal, size: int) -> None:
        super().open_position(signal, size)
        log.info(
            f"Position opened: {signal.direction.value} {size} @ {signal.entry_price}, "
            f"SL: {signal.stop_loss}, TP: {signal.target}"
        )
