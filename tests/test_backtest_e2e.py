"""End-to-end pipeline test: CSV → Backtester → Reporter.

Replays one day of synthetic bars through the full pipeline and asserts the
output looks sane. Complements unit tests by exercising the integration path
the user actually invokes via `python -m backtest.run --csv ...`.
"""

import json
from datetime import datetime, timedelta

import pytest

from backtest.engine import Backtester, BacktestConfig
from backtest.reporter import Reporter
from models import CandleDirection, Signal
from risk_manager import RiskConfig


def _write_one_day_csv(path, bars: int = 60, base_price: float = 20000.0,
                      step: float = 0.5) -> None:
    """Write a CSV in the format the engine expects:
    timestamp,open,high,low,close,volume.
    Synthetic monotonic uptick suitable for triggering bullish target hits.
    """
    rows = ["timestamp,open,high,low,close,volume\n"]
    base = datetime(2026, 1, 15, 9, 30)
    price = base_price
    for i in range(bars):
        ts = (base + timedelta(minutes=i)).isoformat()
        o = price
        h = price + 1.0
        l = price - 0.5
        c = price + 0.5
        rows.append(f"{ts},{o},{h},{l},{c},100\n")
        price += step
    path.write_text("".join(rows))


def _signal(direction: CandleDirection, entry: float, stop: float, target: float,
            ts: datetime) -> Signal:
    return Signal(
        timestamp=ts, direction=direction,
        entry_price=entry, stop_loss=stop, target=target,
        r_r_ratio=abs(target - entry) / max(abs(entry - stop), 1e-9),
        confidence=0.8, components={},
    )


class FixedSignalStrategy:
    """Fires a single bullish signal at the first call, then stays silent.
    Used to deterministically exercise the entry/exit pipeline.
    """
    name = "Fixed"
    fired = False

    def __init__(self):
        FixedSignalStrategy.fired = False
        self.position = None

    def reset_state(self):
        pass

    def on_candle(self, candles, direction):
        if FixedSignalStrategy.fired or direction != "buy":
            return None
        FixedSignalStrategy.fired = True
        last = candles[-1]
        # Bullish entry at current close. R:R = 2.0 to pass validate_signal.
        return _signal(
            CandleDirection.BULLISH,
            entry=last.close,
            stop=last.close - 5.0,
            target=last.close + 10.0,
            ts=last.timestamp,
        )

    def open_position(self, signal, size):
        self.position = signal


class TestCsvEndToEnd:
    def test_load_csv_parses_all_bars(self, tmp_path):
        csv = tmp_path / "day.csv"
        _write_one_day_csv(csv, bars=60)

        cfg = BacktestConfig(strategy_name="fixed", csv_path=str(csv))
        bt = Backtester(cfg, FixedSignalStrategy)
        candles = bt.load_csv()

        assert len(candles) == 60
        assert candles[0].timestamp == datetime(2026, 1, 15, 9, 30)
        assert candles[-1].timestamp == datetime(2026, 1, 15, 10, 29)
        assert candles[0].close == pytest.approx(20000.5)

    def test_full_pipeline_produces_one_winning_trade(self, tmp_path):
        csv = tmp_path / "day.csv"
        _write_one_day_csv(csv, bars=60, step=0.5)  # monotonic up: TP will hit

        cfg = BacktestConfig(
            strategy_name="fixed",
            csv_path=str(csv),
            initial_balance=10000.0,
            commission_per_contract=0.0,
            slippage_ticks=0.0,
            risk_config=RiskConfig(max_position_size=100),
        )
        bt = Backtester(cfg, FixedSignalStrategy)
        bt.load_csv()
        result = bt.run()

        # Strategy fires once → 1 trade, TP hit (monotonic up) → winner
        assert result.total_trades == 1
        assert result.winning_trades == 1
        assert result.losing_trades == 0
        assert result.win_rate == 100.0
        assert result.net_pnl > 0
        assert result.ending_balance > result.starting_balance
        assert result.open_position_at_end is False
        # Equity curve has one entry per bar (excluding bar 0)
        assert len(result.equity_curve) == 59
        # Drawdown should be 0 (monotonic up, only one winner)
        assert result.max_drawdown == 0.0

    def test_reporter_print_does_not_crash(self, tmp_path, capsys):
        csv = tmp_path / "day.csv"
        _write_one_day_csv(csv, bars=60)
        cfg = BacktestConfig(
            strategy_name="fixed", csv_path=str(csv),
            initial_balance=10000.0,
            commission_per_contract=0.0, slippage_ticks=0.0,
            risk_config=RiskConfig(max_position_size=100),
        )
        bt = Backtester(cfg, FixedSignalStrategy)
        bt.load_csv()
        bt.run()
        Reporter(bt.result, "fixed").print_results()
        out = capsys.readouterr().out
        assert "BACKTEST RESULTS" in out
        assert "Win Rate" in out
        assert "Sharpe Ratio" in out

    def test_reporter_save_json_roundtrip(self, tmp_path):
        csv = tmp_path / "day.csv"
        _write_one_day_csv(csv, bars=60)
        out_path = tmp_path / "results.json"
        cfg = BacktestConfig(
            strategy_name="fixed", csv_path=str(csv),
            initial_balance=10000.0,
            commission_per_contract=0.0, slippage_ticks=0.0,
            risk_config=RiskConfig(max_position_size=100),
        )
        bt = Backtester(cfg, FixedSignalStrategy)
        bt.load_csv()
        bt.run()
        Reporter(bt.result, "fixed").save_json(str(out_path))
        assert out_path.exists()
        data = json.loads(out_path.read_text())
        assert data["strategy"] == "fixed"
        assert data["summary"]["total_trades"] == 1
        assert data["summary"]["winning_trades"] == 1
        assert len(data["trades"]) == 1
        assert data["trades"][0]["outcome"] == "target_hit"
        assert len(data["equity_curve"]) == 59

    def test_csv_with_malformed_lines_skipped(self, tmp_path):
        csv = tmp_path / "broken.csv"
        csv.write_text(
            "timestamp,open,high,low,close,volume\n"
            "2026-01-15T09:30:00,100,101,99,100.5,1\n"
            "this is junk\n"
            "2026-01-15T09:31:00,not-a-number,101,99,100.5,1\n"
            "2026-01-15T09:32:00,101,102,100,101.5,2\n"
        )
        cfg = BacktestConfig(strategy_name="fixed", csv_path=str(csv))
        bt = Backtester(cfg, FixedSignalStrategy)
        candles = bt.load_csv()
        assert len(candles) == 2  # malformed lines skipped, valid ones kept

    def test_csv_missing_file_raises(self, tmp_path):
        cfg = BacktestConfig(strategy_name="fixed", csv_path=str(tmp_path / "nope.csv"))
        bt = Backtester(cfg, FixedSignalStrategy)
        with pytest.raises(FileNotFoundError):
            bt.load_csv()

    def test_summary_dict(self, tmp_path):
        csv = tmp_path / "day.csv"
        _write_one_day_csv(csv, bars=60)
        cfg = BacktestConfig(
            strategy_name="fixed", csv_path=str(csv),
            initial_balance=10000.0,
            commission_per_contract=0.0, slippage_ticks=0.0,
            risk_config=RiskConfig(max_position_size=100),
        )
        bt = Backtester(cfg, FixedSignalStrategy)
        bt.load_csv()
        bt.run()
        s = bt.summary()
        assert s["strategy"] == "fixed"
        assert s["trades"] == 1
        assert s["win_rate"] == "100.0%"
        assert "$" in s["net_pnl"]
        assert s["open_at_end"] is False
