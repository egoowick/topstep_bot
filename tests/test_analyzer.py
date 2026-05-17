from datetime import datetime, timedelta

from analyzer import MarketStructureAnalyzer, SwingDetector
from models import Candle


def make_candles(highs_lows):
    base = datetime(2026, 1, 1, 9, 30)
    return [
        Candle(
            timestamp=base + timedelta(minutes=i),
            open=(h + l) / 2,
            high=h,
            low=l,
            close=(h + l) / 2,
            volume=1.0,
        )
        for i, (h, l) in enumerate(highs_lows)
    ]


class TestRecentHighLow:
    def test_recent_high_uses_last_n(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([
            (100, 90),
            (110, 95),
            (120, 100),
            (105, 95),
            (108, 98),
        ])
        # last 3: highs 120, 105, 108 → 120
        assert msa.recent_high(candles, n=3) == 120

    def test_recent_low_uses_last_n(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([
            (100, 90),
            (110, 95),
            (120, 100),
            (105, 85),
            (108, 92),
        ])
        # last 3: lows 100, 85, 92 → 85
        assert msa.recent_low(candles, n=3) == 85

    def test_recent_high_uses_all_when_fewer_than_n(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100, 90), (110, 95)])
        assert msa.recent_high(candles, n=10) == 110

    def test_recent_low_uses_all_when_fewer_than_n(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100, 90), (110, 85)])
        assert msa.recent_low(candles, n=10) == 85

    def test_recent_high_n_equals_len(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100, 90), (110, 95), (105, 92)])
        assert msa.recent_high(candles, n=3) == 110

    def test_no_crash_on_long_series(self):
        """Regression: previous code raised AttributeError on list slicing."""
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100 + i, 90 + i) for i in range(50)])
        # would previously crash with AttributeError: 'list' has no attribute 'high'
        assert msa.recent_high(candles, n=10) == 149
        assert msa.recent_low(candles, n=10) == 130


class TestRangeHighLow:
    def test_range_high(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100, 90), (110, 95), (105, 85)])
        assert msa.range_high(candles) == 110

    def test_range_low(self):
        msa = MarketStructureAnalyzer()
        candles = make_candles([(100, 90), (110, 95), (105, 85)])
        assert msa.range_low(candles) == 85


class TestSwingDetector:
    def test_detects_obvious_swing_high(self):
        det = SwingDetector(lookback=2)
        # peak in the middle: ... 100 105 110 105 100 ...
        candles = make_candles([
            (95, 85),
            (100, 90),
            (105, 95),
            (110, 100),
            (105, 95),
            (100, 90),
            (95, 85),
        ])
        highs = det.detect_swing_highs(candles)
        assert len(highs) == 1
        assert highs[0].price == 110

    def test_detects_obvious_swing_low(self):
        det = SwingDetector(lookback=2)
        candles = make_candles([
            (105, 95),
            (100, 90),
            (95, 85),
            (90, 80),
            (95, 85),
            (100, 90),
            (105, 95),
        ])
        lows = det.detect_swing_lows(candles)
        assert len(lows) == 1
        assert lows[0].price == 80
