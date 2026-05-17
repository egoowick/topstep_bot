from datetime import datetime, timedelta

import pytest

from detectors import (
    DisplacementDetector,
    FVGDetector,
    OrderBlockDetector,
    SweepDetector,
)
from models import Candle, CandleDirection


def candle(open_, high, low, close, t=0, volume=1.0):
    return Candle(
        timestamp=datetime(2026, 1, 1, 9, 30) + timedelta(minutes=t),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
    )


class TestSweepDetector:
    def test_bullish_sweep_below_level_with_long_lower_wick(self):
        det = SweepDetector()
        # Sweep below 100, wick goes to 95, body small near 99-100
        c1 = candle(102, 103, 101, 102, t=0)
        c2 = candle(100, 100.5, 95, 99.5, t=1)
        sweep = det.detect_sweep([c1, c2], level=100.0, direction=CandleDirection.BULLISH)
        assert sweep is not None
        assert sweep.direction == CandleDirection.BULLISH
        assert sweep.swept_level == 100.0
        assert sweep.sweep_depth == pytest.approx(5.0)

    def test_bearish_sweep_above_level_with_long_upper_wick(self):
        det = SweepDetector()
        c1 = candle(98, 99, 97, 98, t=0)
        c2 = candle(100, 105, 99.5, 100.5, t=1)
        sweep = det.detect_sweep([c1, c2], level=100.0, direction=CandleDirection.BEARISH)
        assert sweep is not None
        assert sweep.direction == CandleDirection.BEARISH
        assert sweep.sweep_depth == pytest.approx(5.0)

    def test_no_sweep_when_level_not_breached(self):
        det = SweepDetector()
        c1 = candle(102, 103, 101, 102, t=0)
        c2 = candle(101, 102, 100.5, 101, t=1)
        assert det.detect_sweep([c1, c2], 100.0, CandleDirection.BULLISH) is None

    def test_no_sweep_when_wick_too_small(self):
        det = SweepDetector()
        c1 = candle(102, 103, 101, 102, t=0)
        # large range candle with tiny dip below level: range=1.1, wick below level = 0.1 → ratio 0.09
        c2 = candle(101, 101, 99.9, 99.5, t=1)
        assert det.detect_sweep([c1, c2], 100.0, CandleDirection.BULLISH) is None

    def test_zero_range_candle_returns_none(self):
        det = SweepDetector()
        c1 = candle(100, 100, 100, 100, t=0)
        c2 = candle(100, 100, 100, 100, t=1)
        assert det.detect_sweep([c1, c2], 100.0, CandleDirection.BULLISH) is None

    def test_reclaim_bullish(self):
        det = SweepDetector()
        from models import LiquiditySweep
        sweep_candle = candle(100, 100.5, 95, 99, t=1)
        sweep = LiquiditySweep(
            timestamp=sweep_candle.timestamp,
            direction=CandleDirection.BULLISH,
            swept_level=100.0,
            sweep_depth=5.0,
            candle=sweep_candle,
            source_type="swing",
        )
        # Need len(candles)>=3; last candle must close above swept_level and be bullish
        c1 = candle(99, 99.5, 98, 99, t=0)
        c2 = sweep_candle
        c3 = candle(99, 102, 99, 101, t=2)
        assert det.is_sweep_retested_and_reclaimed([c1, c2, c3], sweep) is True


class TestFVGDetector:
    def test_bullish_fvg_simple(self):
        det = FVGDetector()
        # c1.high=100, c3.low=102 → gap [100, 102]
        c1 = candle(99, 100, 98, 99.5, t=0)
        c2 = candle(99.5, 103, 99, 102.5, t=1)
        c3 = candle(102.5, 103, 102, 102.8, t=2)
        fvg = det.detect_fvg([c1, c2, c3])
        assert fvg is not None
        assert fvg.direction == CandleDirection.BULLISH
        assert fvg.low == 100
        assert fvg.high == 102
        assert fvg.midpoint == 101

    def test_bearish_fvg_simple(self):
        det = FVGDetector()
        # c1.low=100, c3.high=98 → gap [98, 100]
        c1 = candle(101, 102, 100, 100.5, t=0)
        c2 = candle(100.5, 100, 97, 97.5, t=1)
        c3 = candle(97.5, 98, 97, 97.2, t=2)
        fvg = det.detect_fvg([c1, c2, c3])
        assert fvg is not None
        assert fvg.direction == CandleDirection.BEARISH
        assert fvg.low == 98
        assert fvg.high == 100
        assert fvg.midpoint == 99

    def test_no_fvg_when_overlap(self):
        det = FVGDetector()
        c1 = candle(99, 100, 98, 99.5, t=0)
        c2 = candle(99.5, 100.5, 99, 100.2, t=1)
        c3 = candle(100, 100.5, 99.8, 100.3, t=2)
        # c3.low (99.8) < c1.high (100) → no bullish FVG; c3.high (100.5) > c1.low (98) → no bearish
        assert det.detect_fvg([c1, c2, c3]) is None

    def test_fvg_independent_of_candle_color(self):
        """Regression: old code required c1.is_bullish && c3.is_bullish."""
        det = FVGDetector()
        # c1 bearish (close < open), but still creates a bullish FVG
        c1 = candle(100, 100, 98, 99, t=0)  # bearish, high=100
        c2 = candle(99, 103, 99, 102.5, t=1)
        c3 = candle(103, 103, 102, 102.5, t=2)  # bullish, low=102
        fvg = det.detect_fvg([c1, c2, c3])
        assert fvg is not None
        assert fvg.direction == CandleDirection.BULLISH
        assert fvg.low == 100
        assert fvg.high == 102

    def test_detect_all_fvgs_returns_multiple(self):
        det = FVGDetector()
        # craft a sequence with 2 bullish FVGs
        cs = [
            candle(99, 100, 98, 99, t=0),
            candle(99, 103, 99, 102, t=1),
            candle(102, 103, 102, 102, t=2),   # FVG #1: 100-102
            candle(102, 104, 102, 103, t=3),
            candle(103, 107, 103, 106, t=4),
            candle(106, 107, 106, 106, t=5),   # FVG #2: 104-106
        ]
        fvgs = det.detect_all_fvgs(cs)
        assert len(fvgs) >= 2


class TestDisplacementDetector:
    def test_bullish_displacement_sequence(self):
        det = DisplacementDetector(body_threshold=0.6)
        c1 = candle(100, 105, 99.5, 104.5, t=0)
        c2 = candle(104.5, 110, 104, 109.5, t=1)
        assert det.detect_displacement_sequence([c1, c2], CandleDirection.BULLISH, 2) is True

    def test_bearish_break_in_sequence(self):
        det = DisplacementDetector(body_threshold=0.6)
        c1 = candle(100, 105, 99.5, 104.5, t=0)
        c2 = candle(104.5, 105, 102, 103, t=1)  # bullish but small body → not displacement
        assert det.detect_displacement_sequence([c1, c2], CandleDirection.BULLISH, 2) is False


class TestOrderBlockDetector:
    def test_finds_recent_bullish_candle(self):
        det = OrderBlockDetector()
        cs = [
            candle(100, 101, 99, 100, t=0),    # bearish-ish (close==open neutral)
            candle(100, 100.5, 98, 98.5, t=1),  # bearish
            candle(98.5, 102, 98, 101.5, t=2),  # bullish ← most recent bullish
        ]
        ob = det.detect_bullish_ob(cs)
        assert ob is not None
        assert ob.direction == CandleDirection.BULLISH
        assert ob.high == 102
        assert ob.low == 98
