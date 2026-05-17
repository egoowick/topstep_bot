import math
from datetime import datetime, timedelta

import pytest

from backtest.engine import BARS_PER_YEAR, Backtester, BacktestConfig
from models import Candle, CandleDirection, Signal


def _make_candles(n: int, base_price: float = 20000.0, step: float = 0.25) -> list[Candle]:
    base = datetime(2026, 1, 15, 9, 30)
    return [
        Candle(
            timestamp=base + timedelta(minutes=i),
            open=base_price + i * step,
            high=base_price + 1 + i * step,
            low=base_price - 1 + i * step,
            close=base_price + 0.5 + i * step,
            volume=1.0,
        )
        for i in range(n)
    ]


def _signal_at(direction: CandleDirection, entry: float, stop: float, target: float,
               ts: datetime = datetime(2026, 1, 15, 9, 30)) -> Signal:
    return Signal(
        timestamp=ts, direction=direction,
        entry_price=entry, stop_loss=stop, target=target,
        r_r_ratio=abs(target - entry) / max(abs(entry - stop), 1e-9),
        confidence=0.8, components={},
    )


class TestStrategyStateAcrossPasses:
    def test_no_reset_between_passes_or_bars_without_close(self):
        class FakeStrategyClass:
            calls = []
            def __init__(self):
                FakeStrategyClass.calls = []
                self.position = None
            def reset_state(self):
                FakeStrategyClass.calls.append("reset")
            def on_candle(self, candles, direction):
                FakeStrategyClass.calls.append(("on_candle", direction))
                return None
            def open_position(self, signal, size):
                pass

        bt = Backtester(BacktestConfig(strategy_name="fake"), FakeStrategyClass)
        bt.candles = _make_candles(5)
        bt.run()
        assert all(c != "reset" for c in FakeStrategyClass.calls)
        on_candle_calls = [c for c in FakeStrategyClass.calls if c[0] == "on_candle"]
        assert len(on_candle_calls) == 8  # 4 bars × 2 directions


# ---------------------------------------------------------------------------
# P5.20 — EOF: open positions must NOT be added to balance
# ---------------------------------------------------------------------------

class TestEOFOpenPosition:
    def _strategy_class_opens_once(self, direction: CandleDirection, entry: float, stop: float, target: float):
        """Strategy that emits one signal on first call, then nothing."""
        class S:
            fired = False
            def __init__(self):
                self.position = None
            def reset_state(self):
                pass
            def on_candle(self, candles, d):
                if S.fired:
                    return None
                if (direction == CandleDirection.BULLISH and d == "buy") or \
                   (direction == CandleDirection.BEARISH and d == "sell"):
                    S.fired = True
                    return _signal_at(direction, entry, stop, target)
                return None
            def open_position(self, signal, size):
                self.position = signal
        return S

    def test_open_at_end_not_added_to_balance(self):
        # Long entry at 20000, SL 19990, TP 99999 (never hit) — position stays open
        cs = _make_candles(20)  # prices stay near 20000-20005, never reach SL or huge TP
        S = self._strategy_class_opens_once(CandleDirection.BULLISH, 20000.0, 19990.0, 99999.0)
        bt = Backtester(BacktestConfig(strategy_name="fake", initial_balance=10000.0), S)
        bt.candles = cs
        result = bt.run()

        assert result.open_position_at_end is True
        assert result.unrealized_pnl_at_end != 0  # there IS unrealized PnL
        assert result.total_trades == 0           # but no realized trades
        # ending balance = starting balance (no realized PnL, no commissions deducted from open trade)
        assert result.ending_balance == pytest.approx(10000.0)
        assert result.net_pnl == pytest.approx(0.0)

    def test_closed_position_realized_into_balance(self):
        # Bullish entry that hits target → realized. R:R = 2.0 to pass validate_signal.
        cs = _make_candles(20, base_price=20000.0, step=2.0)  # price climbs 2pt/bar
        S = self._strategy_class_opens_once(CandleDirection.BULLISH, 20000.0, 19990.0, 20020.0)
        bt = Backtester(BacktestConfig(strategy_name="fake", initial_balance=10000.0,
                                       commission_per_contract=0.0, slippage_ticks=0.0), S)
        bt.candles = cs
        result = bt.run()

        assert result.open_position_at_end is False
        assert result.total_trades == 1
        assert result.winning_trades == 1
        # MNQ: 10pt × $2 × size = realized $ (size from risk manager)
        assert result.ending_balance > 10000.0
        assert result.net_pnl > 0


# ---------------------------------------------------------------------------
# P5.21 — Sharpe annualization by timeframe
# ---------------------------------------------------------------------------

class TestSharpeAnnualization:
    def test_bars_per_year_table(self):
        # Sanity-check the lookup values
        assert BARS_PER_YEAR["minute_1"] == 252 * 23 * 60
        assert BARS_PER_YEAR["minute_5"] == 252 * 23 * 12
        assert BARS_PER_YEAR["minute_15"] == 252 * 23 * 4
        assert BARS_PER_YEAR["hour_1"] == 252 * 23
        assert BARS_PER_YEAR["daily"] == 252

    def test_sharpe_uses_per_bar_annualization(self):
        # Build a Backtester with a known equity curve and timeframe.
        class NullStrategy:
            def __init__(self):
                self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d): return None
            def open_position(self, *_): pass

        cfg = BacktestConfig(timeframe="minute_1")
        bt = Backtester(cfg, NullStrategy)
        # Inject equity curve: alternating +0.0001 / -0.0001 returns
        curve = []
        balance = 100000.0
        for i in range(100):
            balance *= (1 + (0.0001 if i % 2 == 0 else -0.0001))
            curve.append({"time": datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i), "balance": balance})
        sharpe = bt._compute_sharpe(curve)
        # mean ~ 0, std ~ 0.0001, so Sharpe ≈ 0 × sqrt(very large) = ~0
        assert isinstance(sharpe, float)

    def test_different_timeframes_yield_different_sharpe(self):
        class NullStrategy:
            def __init__(self):
                self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d): return None
            def open_position(self, *_): pass

        # Build the SAME equity curve, compute Sharpe under different timeframes
        curve = []
        balance = 100000.0
        for i in range(50):
            balance *= (1 + 0.001 * (1 if i % 2 == 0 else -1) + 0.0005)  # slightly positive drift
            curve.append({"time": datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i), "balance": balance})

        bt_1m = Backtester(BacktestConfig(timeframe="minute_1"), NullStrategy)
        bt_daily = Backtester(BacktestConfig(timeframe="daily"), NullStrategy)
        s_1m = bt_1m._compute_sharpe(curve)
        s_daily = bt_daily._compute_sharpe(curve)
        # 1m annualizes by much larger factor than daily
        assert abs(s_1m) > abs(s_daily)
        ratio = math.sqrt(BARS_PER_YEAR["minute_1"] / BARS_PER_YEAR["daily"])
        assert abs(s_1m / s_daily) == pytest.approx(ratio, rel=1e-6)

    def test_unknown_timeframe_falls_back_to_252(self):
        class NullStrategy:
            def __init__(self): self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d): return None
            def open_position(self, *_): pass
        bt_unknown = Backtester(BacktestConfig(timeframe="weekly_made_up"), NullStrategy)
        bt_daily = Backtester(BacktestConfig(timeframe="daily"), NullStrategy)
        curve = [
            {"time": datetime(2026, 1, 15), "balance": 100000.0},
            {"time": datetime(2026, 1, 16), "balance": 100100.0},
            {"time": datetime(2026, 1, 17), "balance": 100200.0},
        ]
        assert bt_unknown._compute_sharpe(curve) == pytest.approx(bt_daily._compute_sharpe(curve))


# ---------------------------------------------------------------------------
# P5.22 — backtest uses RiskManager for sizing/validation/can_open
# ---------------------------------------------------------------------------

class TestRiskParityWithLive:
    def test_position_size_uses_riskmanager_with_correct_instrument(self):
        # MNQ: $2/point. Risk budget 1% of $10000 = $100. Stop 10pt = $20/contract → 5 contracts.
        from risk_manager import RiskConfig
        cs = _make_candles(20, base_price=20000.0, step=2.0)
        sized: list[int] = []

        class S:
            fired = False
            def __init__(self): self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d):
                if S.fired or d != "buy":
                    return None
                S.fired = True
                return _signal_at(CandleDirection.BULLISH, 20000.0, 19990.0, 20020.0)
            def open_position(self, signal, size):
                sized.append(size)
                self.position = signal

        cfg = BacktestConfig(
            strategy_name="fake",
            initial_balance=10000.0,
            commission_per_contract=0.0,
            slippage_ticks=0.0,
            risk_config=RiskConfig(max_position_size=100),
        )
        bt = Backtester(cfg, S)
        bt.candles = cs
        bt.run()
        # Expected: 5 contracts (matches what RiskManager would compute live)
        assert sized == [5]

    def test_signal_rejected_when_below_min_rr(self):
        from risk_manager import RiskConfig
        cs = _make_candles(20)

        class S:
            attempts = 0
            def __init__(self): self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d):
                if d != "buy":
                    return None
                S.attempts += 1
                # R:R = 5/10 = 0.5 — below default min_r_r_ratio=2.0
                return _signal_at(CandleDirection.BULLISH, 20000.0, 19990.0, 20005.0)
            def open_position(self, signal, size):
                self.position = signal

        bt = Backtester(BacktestConfig(strategy_name="fake", risk_config=RiskConfig()), S)
        bt.candles = cs
        result = bt.run()
        assert S.attempts > 0
        assert result.total_trades == 0  # all signals rejected
        assert result.open_position_at_end is False

    def test_daily_trade_limit_blocks_further_entries(self):
        from risk_manager import RiskConfig
        cs = _make_candles(40, base_price=20000.0, step=2.0)

        class S:
            def __init__(self): self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d):
                if d == "buy":
                    return _signal_at(CandleDirection.BULLISH, 20000.0, 19990.0, 20020.0)
                return None
            def open_position(self, signal, size):
                self.position = signal

        cfg = BacktestConfig(
            strategy_name="fake",
            initial_balance=100000.0,
            commission_per_contract=0.0,
            slippage_ticks=0.0,
            risk_config=RiskConfig(max_trades_per_day=2, max_position_size=10),
        )
        bt = Backtester(cfg, S)
        bt.candles = cs
        result = bt.run()
        # Should never exceed the daily limit of 2 trades
        assert result.total_trades <= 2

    def test_daily_limit_resets_across_trading_days(self):
        """Regression: RiskManager must use BAR time, not wall-clock, so daily
        caps reset per trading day across a multi-day backtest."""
        from risk_manager import RiskConfig

        # 3 days, 5 bars each. Per-day price path 100, 110, 100, 90, 100 so a
        # bullish entry at bar 1 hits TP on bar 2 within the same day.
        base = datetime(2026, 1, 15, 9, 30)
        per_day_prices = [100.0, 110.0, 100.0, 90.0, 100.0]
        cs = []
        for day in range(3):
            day_start = base + timedelta(days=day)
            for i, price in enumerate(per_day_prices):
                cs.append(Candle(
                    timestamp=day_start + timedelta(minutes=i),
                    open=price, high=price + 0.5, low=price - 0.5, close=price,
                    volume=1.0,
                ))

        class S:
            def __init__(self): self.position = None
            def reset_state(self): pass
            def on_candle(self, candles, d):
                if d != "buy":
                    return None
                last = candles[-1].close
                # R:R = 10/5 = 2.0, passes validate_signal
                return _signal_at(
                    CandleDirection.BULLISH, last, last - 5.0, last + 10.0,
                    ts=candles[-1].timestamp,
                )
            def open_position(self, signal, size):
                self.position = signal

        cfg = BacktestConfig(
            strategy_name="fake",
            initial_balance=100000.0,
            commission_per_contract=0.0,
            slippage_ticks=0.0,
            risk_config=RiskConfig(max_trades_per_day=1, max_position_size=10),
        )
        bt = Backtester(cfg, S)
        bt.candles = cs
        result = bt.run()
        # 1 trade/day × 3 days. Pre-fix (wall-clock): cap=1 applied across whole
        # backtest → ≤ 1 trade. Post-fix (bar-time): cap resets daily → 3.
        assert result.total_trades >= 2, (
            f"Expected ≥ 2 trades across 3 days (daily cap 1), got "
            f"{result.total_trades} — RiskManager is using wall-clock not bar time"
        )
