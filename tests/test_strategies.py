from datetime import datetime, timedelta

from models import Candle, CandleDirection
from strategies import STRATEGIES, get_strategy
from strategies.aplus_strategy import APlusStrategy
from strategies.base_strategy import BaseStrategy


def _candles(n: int) -> list[Candle]:
    base = datetime(2026, 1, 15, 9, 30)
    return [
        Candle(
            timestamp=base + timedelta(minutes=i),
            open=100 + i * 0.1, high=101 + i * 0.1,
            low=99 + i * 0.1, close=100.5 + i * 0.1, volume=1.0,
        )
        for i in range(n)
    ]


class TestAPlusStrategyInheritance:
    def test_is_basestrategy_subclass(self):
        assert issubclass(APlusStrategy, BaseStrategy)

    def test_instance_isinstance_base(self):
        assert isinstance(APlusStrategy(), BaseStrategy)

    def test_has_position_attribute(self):
        s = APlusStrategy()
        assert s.position is None

    def test_reset_state_works(self):
        s = APlusStrategy()
        s.current_sweep = "fake"
        s.current_fvg = "fake"
        s.pending_signal = "fake"
        s.reset_state()
        assert s.current_sweep is None
        assert s.current_fvg is None
        assert s.pending_signal is None

    def test_open_close_position_round_trip(self):
        from models import Signal
        s = APlusStrategy()
        sig = Signal(
            timestamp=datetime(2026, 1, 15, 9, 30),
            direction=CandleDirection.BULLISH,
            entry_price=20000.0, stop_loss=19990.0, target=20020.0,
            r_r_ratio=2.0, confidence=0.8, components={},
        )
        s.open_position(sig, 2)
        assert s.position is not None
        assert s.position.size == 2
        s.close_position()
        assert s.position is None

    def test_runs_without_signal_on_synthetic_candles(self):
        s = APlusStrategy()
        cs = _candles(50)
        assert s.on_candle(cs, "buy") is None
        assert s.on_candle(cs, "sell") is None


class TestBaseStrategyDefaults:
    def test_reset_state_default_no_op(self):
        class Dummy(BaseStrategy):
            def on_candle(self, candles, target):
                return None
        d = Dummy()
        d.reset_state()  # should not raise


class TestRegistry:
    def test_aplus_registered(self):
        assert "aplus" in STRATEGIES
        assert get_strategy("aplus") is APlusStrategy


class TestAPlusMultibarSetupCanForm:
    """Regression: P2.11 reset_state-between-passes prevented multi-bar setups.

    A+ requires the strategy to remember a sweep across bars until reclaim/FVG
    appear later. This test crafts a minimal sweep → reclaim sequence and
    verifies the strategy retains `current_sweep` from one on_candle call to
    the next.
    """
    def test_current_sweep_persists_across_bars(self):
        from models import CandleDirection, LiquiditySweep
        s = APlusStrategy()
        # Inject a fake sweep, simulating bar N
        sweep_candle = Candle(
            timestamp=datetime(2026, 1, 15, 9, 30),
            open=100, high=100.5, low=95, close=99, volume=1.0,
        )
        s.current_sweep = LiquiditySweep(
            timestamp=sweep_candle.timestamp,
            direction=CandleDirection.BULLISH,
            swept_level=100.0,
            sweep_depth=5.0,
            candle=sweep_candle,
            source_type="swing",
        )
        # Generate filler candles for bar N+1..N+9 and call on_candle for each
        cs = [sweep_candle]
        for i in range(1, 10):
            cs.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30 + i),
                open=99 + i * 0.1, high=100 + i * 0.1,
                low=98 + i * 0.1, close=99.5 + i * 0.1, volume=1.0,
            ))
            s.on_candle(cs, "buy")
        # If state was being wiped between calls, current_sweep would be None.
        assert s.current_sweep is not None


class TestNoSysPathHacks:
    """Phase 4: sys.path.insert lines were a workaround for missing pyproject.

    Now that the project is properly installed, these should be gone.
    """
    def test_strategies_modules_have_no_syspath_insert(self):
        import strategies.aplus_strategy as a
        import strategies.template as t
        import inspect
        for m in (a, t):
            src = inspect.getsource(m)
            assert "sys.path.insert" not in src, f"{m.__name__} still has sys.path hack"

    def test_backtest_engine_has_no_syspath_insert(self):
        import backtest.engine as e
        import inspect
        assert "sys.path.insert" not in inspect.getsource(e)
