from models import Candle, SwingHigh, SwingLow


class SwingDetector:
    def __init__(self, lookback: int = 5):
        self.lookback = lookback

    def detect_swing_highs(self, candles: list[Candle]) -> list[SwingHigh]:
        highs = []
        for i in range(self.lookback, len(candles) - self.lookback):
            current_high = candles[i].high
            is_swing = all(candles[i].high >= candles[i + j].high for j in range(1, self.lookback + 1))
            is_swing = is_swing and all(candles[i].high >= candles[i - j].high for j in range(1, self.lookback + 1))
            if is_swing:
                swing = SwingHigh(timestamp=candles[i].timestamp, price=current_high, index=i)
                self._classify_swing(swing, candles, i)
                highs.append(swing)
        return highs

    def detect_swing_lows(self, candles: list[Candle]) -> list[SwingLow]:
        lows = []
        for i in range(self.lookback, len(candles) - self.lookback):
            current_low = candles[i].low
            is_swing = all(candles[i].low <= candles[i + j].low for j in range(1, self.lookback + 1))
            is_swing = is_swing and all(candles[i].low <= candles[i - j].low for j in range(1, self.lookback + 1))
            if is_swing:
                swing = SwingLow(timestamp=candles[i].timestamp, price=current_low, index=i)
                self._classify_swing(swing, candles, i)
                lows.append(swing)
        return lows

    def find_equal_highs(self, candles: list[Candle], tolerance: float = 0.5) -> list[SwingHigh]:
        swing_highs = self.detect_swing_highs(candles)
        equal_groups = []
        for swing in swing_highs:
            for group in equal_groups:
                if abs(swing.price - group[0].price) <= tolerance:
                    group.append(swing)
                    swing.is_equal = True
                    break
            else:
                equal_groups.append([swing])
        return [s for s in swing_highs if s.is_equal]

    def find_equal_lows(self, candles: list[Candle], tolerance: float = 0.5) -> list[SwingLow]:
        swing_lows = self.detect_swing_lows(candles)
        for i, low in enumerate(swing_lows):
            for j in range(i + 1, len(swing_lows)):
                if abs(swing_lows[i].price - swing_lows[j].price) <= tolerance:
                    swing_lows[i].is_equal = True
                    swing_lows[j].is_equal = True
        return [s for s in swing_lows if s.is_equal]

    def _classify_swing(self, swing, candles: list[Candle], index: int):
        pass


class MarketStructureAnalyzer:
    def __init__(self, swing_lookback: int = 5):
        self.swing_detector = SwingDetector(swing_lookback)

    def identify_key_levels(self, candles: list[Candle]) -> dict:
        swing_highs = self.swing_detector.detect_swing_highs(candles)
        swing_lows = self.swing_detector.detect_swing_lows(candles)
        equal_highs = self.swing_detector.find_equal_highs(candles)
        equal_lows = self.swing_detector.find_equal_lows(candles)
        return {
            "swing_highs": swing_highs,
            "swing_lows": swing_lows,
            "equal_highs": equal_highs,
            "equal_lows": equal_lows,
        }

    def recent_high(self, candles: list[Candle], n: int = 10) -> float:
        window = candles if len(candles) < n else candles[-n:]
        return max(c.high for c in window)

    def recent_low(self, candles: list[Candle], n: int = 10) -> float:
        window = candles if len(candles) < n else candles[-n:]
        return min(c.low for c in window)

    def range_high(self, candles: list[Candle]) -> float:
        return max(c.high for c in candles)

    def range_low(self, candles: list[Candle]) -> float:
        return min(c.low for c in candles)