from datetime import datetime

import pytest

from instruments import get_instrument
from models import CandleDirection, Signal
from risk_manager import RiskConfig, RiskManager


MNQ = get_instrument("MNQ")
ES = get_instrument("ES")


def make_signal(entry=20000.0, stop=19990.0, target=20020.0, r_r=2.0, direction=CandleDirection.BULLISH):
    return Signal(
        timestamp=datetime(2026, 1, 1, 9, 30),
        direction=direction,
        entry_price=entry,
        stop_loss=stop,
        target=target,
        r_r_ratio=r_r,
        confidence=0.8,
        components={},
    )


class FrozenClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class TestPositionSizing:
    def test_mnq_basic_size(self):
        # MNQ: $2/point. Entry 20000, stop 19990 → 10 pt risk → $20/contract.
        # Risk budget = min(200, 15000*0.01)=150 → 150//20 = 7 contracts
        rm = RiskManager(RiskConfig(max_position_size=100), MNQ)
        size = rm.calculate_position_size(make_signal(), account_balance=15000)
        assert size == 7

    def test_es_basic_size(self):
        # ES: $50/point. Entry 5000, stop 4995 → 5 pt risk → $250/contract.
        # Risk budget = min(200, 100000*0.01)=200 → 200//250 = 0 contracts (too risky)
        rm = RiskManager(RiskConfig(), ES)
        size = rm.calculate_position_size(make_signal(5000.0, 4995.0, 5010.0), 100000)
        assert size == 0

    def test_zero_stop_distance_returns_zero(self):
        rm = RiskManager(RiskConfig(), MNQ)
        size = rm.calculate_position_size(make_signal(20000.0, 20000.0, 20020.0), 50000)
        assert size == 0

    def test_capped_by_max_position_size(self):
        rm = RiskManager(RiskConfig(max_position_size=2), MNQ)
        # huge budget would size 7 but cap is 2
        size = rm.calculate_position_size(make_signal(), 15000)
        assert size == 2

    def test_capped_by_max_risk_per_trade(self):
        # max_risk_per_trade=$50 should cap even when balance allows more
        rm = RiskManager(RiskConfig(max_risk_per_trade=50, max_position_size=100), MNQ)
        size = rm.calculate_position_size(make_signal(), 100000)
        # 50 // 20 = 2 contracts
        assert size == 2


class TestValidateSignal:
    def test_passes_when_rr_sufficient(self):
        rm = RiskManager(RiskConfig(min_r_r_ratio=2.0), MNQ)
        assert rm.validate_signal(make_signal(r_r=2.0)) is True
        assert rm.validate_signal(make_signal(r_r=3.5)) is True

    def test_rejects_low_rr(self):
        rm = RiskManager(RiskConfig(min_r_r_ratio=2.0), MNQ)
        assert rm.validate_signal(make_signal(r_r=1.5)) is False


class TestCanOpenPosition:
    def test_passes_initially(self):
        rm = RiskManager(RiskConfig(), MNQ)
        assert rm.can_open_position() is True

    def test_blocks_when_daily_loss_exceeded(self):
        rm = RiskManager(RiskConfig(max_daily_loss=100), MNQ)
        rm.record_trade(-100.0, "stopped_out")
        assert rm.can_open_position() is False

    def test_blocks_when_daily_loss_within_limit(self):
        rm = RiskManager(RiskConfig(max_daily_loss=100), MNQ)
        rm.record_trade(-50.0, "stopped_out")
        assert rm.can_open_position() is True

    def test_blocks_when_trades_today_exceeded(self):
        rm = RiskManager(RiskConfig(max_trades_per_day=2), MNQ)
        rm.record_trade(10.0, "target_hit")
        rm.record_trade(10.0, "target_hit")
        assert rm.can_open_position() is False


class TestRecordTrade:
    def test_records_timestamp(self):
        now = datetime(2026, 1, 15, 10, 30)
        rm = RiskManager(RiskConfig(), MNQ, clock=FrozenClock(now))
        rm.record_trade(25.0, "target_hit")
        assert len(rm.state.trades) == 1
        assert rm.state.trades[0].timestamp == now
        assert rm.state.trades[0].pnl == 25.0
        assert rm.state.trades[0].outcome == "target_hit"

    def test_accumulates_pnl_and_count(self):
        rm = RiskManager(RiskConfig(), MNQ)
        rm.record_trade(20.0, "target_hit")
        rm.record_trade(-10.0, "stopped_out")
        rm.record_trade(5.0, "target_hit")
        assert rm.state.daily_pnl == 15.0
        assert rm.state.trades_today == 3


class TestDailyRollover:
    def test_state_rolls_when_date_changes(self):
        clock = FrozenClock(datetime(2026, 1, 15, 14, 0))
        rm = RiskManager(RiskConfig(), MNQ, clock=clock)
        rm.record_trade(-50.0, "stopped_out")
        rm.record_trade(-50.0, "stopped_out")
        assert rm.state.daily_pnl == -100
        assert rm.state.trades_today == 2

        # advance clock to next day
        clock.now = datetime(2026, 1, 16, 9, 0)
        # any can_open or record call triggers rollover
        rm.record_trade(10.0, "target_hit")
        assert rm.state.trading_date == clock.now.date()
        assert rm.state.daily_pnl == 10.0
        assert rm.state.trades_today == 1
        assert len(rm.state.trades) == 1

    def test_rollover_lifts_daily_loss_block(self):
        clock = FrozenClock(datetime(2026, 1, 15, 14, 0))
        rm = RiskManager(RiskConfig(max_daily_loss=100), MNQ, clock=clock)
        rm.record_trade(-100.0, "stopped_out")
        assert rm.can_open_position() is False

        clock.now = datetime(2026, 1, 16, 9, 0)
        assert rm.can_open_position() is True


class TestTickHelpers:
    def test_stop_loss_ticks_mnq(self):
        rm = RiskManager(RiskConfig(), MNQ)
        sig = make_signal(entry=20000.0, stop=19990.0, target=20020.0)
        # 10 points / 0.25 tick = 40 ticks
        assert rm.get_stop_loss_ticks(sig) == pytest.approx(40.0)

    def test_target_ticks_mnq(self):
        rm = RiskManager(RiskConfig(), MNQ)
        sig = make_signal(entry=20000.0, stop=19990.0, target=20020.0)
        # 20 points / 0.25 tick = 80 ticks
        assert rm.get_target_ticks(sig) == pytest.approx(80.0)
