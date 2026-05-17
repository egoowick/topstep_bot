import json

import pytest

from persistence import load_state, save_state


class TestSaveLoad:
    def test_roundtrip(self, tmp_path):
        path = tmp_path / "state.json"
        original = {"version": 1, "x": 42, "list": [1, 2, 3]}
        save_state(path, original)
        loaded = load_state(path)
        assert loaded == original

    def test_load_missing_returns_none(self, tmp_path):
        path = tmp_path / "does_not_exist.json"
        assert load_state(path) is None

    def test_load_empty_returns_none(self, tmp_path):
        path = tmp_path / "empty.json"
        path.write_text("")
        assert load_state(path) is None

    def test_load_malformed_returns_none(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text("{not valid json")
        assert load_state(path) is None

    def test_save_atomic_no_tmp_left_on_success(self, tmp_path):
        path = tmp_path / "state.json"
        save_state(path, {"x": 1})
        # tmp file should be gone (renamed to final)
        tmp = path.with_suffix(path.suffix + ".tmp")
        assert not tmp.exists()
        assert path.exists()

    def test_save_overwrites_existing(self, tmp_path):
        path = tmp_path / "state.json"
        save_state(path, {"x": 1})
        save_state(path, {"x": 2})
        assert load_state(path) == {"x": 2}

    def test_save_handles_datetime_via_default_str(self, tmp_path):
        from datetime import datetime
        path = tmp_path / "state.json"
        save_state(path, {"when": datetime(2026, 1, 15, 9, 30)})
        loaded = load_state(path)
        assert loaded["when"].startswith("2026-01-15")


class TestRiskManagerSerialization:
    def _make_rm(self):
        from instruments import get_instrument
        from risk_manager import RiskConfig, RiskManager
        return RiskManager(RiskConfig(), instrument=get_instrument("MNQ"))

    def test_to_dict_initial(self):
        rm = self._make_rm()
        d = rm.to_dict()
        assert "trading_date" in d
        assert d["daily_pnl"] == 0.0
        assert d["trades_today"] == 0
        assert d["trades"] == []

    def test_to_dict_after_trades(self):
        rm = self._make_rm()
        rm.record_trade(25.0, "target_hit")
        rm.record_trade(-10.0, "stopped_out")
        d = rm.to_dict()
        assert d["daily_pnl"] == 15.0
        assert d["trades_today"] == 2
        assert len(d["trades"]) == 2
        assert d["trades"][0]["pnl"] == 25.0
        assert d["trades"][0]["outcome"] == "target_hit"

    def test_load_from_dict_restores_state(self):
        rm = self._make_rm()
        rm.record_trade(20.0, "target_hit")
        rm.record_trade(-5.0, "stopped_out")
        snapshot = rm.to_dict()

        # fresh manager, load snapshot
        fresh = self._make_rm()
        fresh.load_from_dict(snapshot)
        assert fresh.state.daily_pnl == 15.0
        assert fresh.state.trades_today == 2
        assert len(fresh.state.trades) == 2

    def test_load_from_dict_old_day_rolls_forward(self):
        from datetime import datetime
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument

        class FrozenClock:
            def __init__(self, now):
                self.now = now
            def __call__(self):
                return self.now

        clock = FrozenClock(datetime(2026, 5, 16, 10, 0))
        rm = RiskManager(RiskConfig(), instrument=get_instrument("MNQ"), clock=clock)
        # Snapshot is from yesterday
        snapshot = {
            "trading_date": "2026-05-15",
            "daily_pnl": -100.0,
            "trades_today": 3,
            "trades": [],
        }
        rm.load_from_dict(snapshot)
        # _roll_day_if_needed should reset
        assert rm.state.trading_date == clock.now.date()
        assert rm.state.daily_pnl == 0.0
        assert rm.state.trades_today == 0

    def test_load_from_dict_is_atomic_on_partial_parse_failure(self):
        rm = self._make_rm()
        # Establish known state we expect to remain intact on failure
        rm.record_trade(10.0, "target_hit")
        original_pnl = rm.state.daily_pnl
        original_trades = rm.state.trades_today
        original_date = rm.state.trading_date

        bad_snapshot = {
            "trading_date": "2026-05-15",  # parses fine
            "daily_pnl": "not-a-number",   # raises ValueError on float()
            "trades_today": 0,
            "trades": [],
        }
        with pytest.raises(ValueError):
            rm.load_from_dict(bad_snapshot)

        # state must be untouched after the failed load
        assert rm.state.daily_pnl == original_pnl
        assert rm.state.trades_today == original_trades
        assert rm.state.trading_date == original_date

    def test_load_from_dict_same_day_preserved(self):
        from datetime import datetime
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument

        class FrozenClock:
            def __init__(self, now):
                self.now = now
            def __call__(self):
                return self.now

        clock = FrozenClock(datetime(2026, 5, 16, 14, 0))
        rm = RiskManager(RiskConfig(), instrument=get_instrument("MNQ"), clock=clock)
        snapshot = {
            "trading_date": "2026-05-16",
            "daily_pnl": -50.0,
            "trades_today": 2,
            "trades": [
                {"pnl": -50.0, "outcome": "stopped_out", "timestamp": "2026-05-16T10:00:00"}
            ],
        }
        rm.load_from_dict(snapshot)
        assert rm.state.daily_pnl == -50.0
        assert rm.state.trades_today == 2


class TestTradingBotPersistenceIntegration:
    @pytest.mark.asyncio
    async def test_save_called_after_position_close(self, tmp_path):
        from datetime import datetime
        from unittest.mock import MagicMock
        from models import CandleDirection, Position
        from topstep import PositionType
        from topstep import Position as BrokerPosition
        from trading_bot import TradingBot
        from instruments import get_instrument
        from risk_manager import RiskConfig, RiskManager

        state_path = tmp_path / "state.json"
        bot = TradingBot(
            username="u", api_key="k", account_id=999,
            contract_id="CON.F.US.MNQ.M26",
            state_path=state_path,
        )
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument("MNQ"))
        bot.strategy = MagicMock()
        bot.last_price = 20010.0
        bot.position = Position(
            entry_price=20000.0, direction=CandleDirection.BULLISH, size=1,
            stop_loss=19990.0, target=20020.0,
            opened_at=datetime(2026, 1, 15, 9, 30),
        )
        # Simulate broker closing the position
        broker_zero = BrokerPosition.model_validate({
            "id": 1, "accountId": 999, "contractId": "CON.F.US.MNQ.M26",
            "creationTimestamp": "2026-01-15T10:00:00Z",
            "type": PositionType.UNDEFINED.value, "size": 0, "averagePrice": 0,
        })
        bot._handle_position_update(broker_zero)

        assert state_path.exists()
        loaded = json.loads(state_path.read_text())
        assert loaded["version"] == 1
        assert loaded["risk_state"]["trades_today"] == 1
        assert loaded["risk_state"]["daily_pnl"] > 0

    @pytest.mark.asyncio
    async def test_load_preserves_daily_pnl_across_restart(self, tmp_path):
        from datetime import date, datetime
        from trading_bot import TradingBot
        from instruments import get_instrument
        from risk_manager import RiskConfig, RiskManager

        state_path = tmp_path / "state.json"
        # Write a saved state for today
        today_iso = date.today().isoformat()
        state_path.write_text(json.dumps({
            "version": 1,
            "saved_at": datetime.now().isoformat(),
            "risk_state": {
                "trading_date": today_iso,
                "daily_pnl": -75.0,
                "trades_today": 2,
                "trades": [
                    {"pnl": -50.0, "outcome": "stopped_out", "timestamp": "2026-05-16T09:00:00"},
                    {"pnl": -25.0, "outcome": "stopped_out", "timestamp": "2026-05-16T10:00:00"},
                ],
            },
        }))

        bot = TradingBot(
            username="u", api_key="k", account_id=999,
            contract_id="CON.F.US.MNQ.M26",
            state_path=state_path,
        )
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument("MNQ"))
        bot._load_persisted_state()

        assert bot.risk.state.daily_pnl == -75.0
        assert bot.risk.state.trades_today == 2

    def test_unknown_version_ignored(self, tmp_path):
        from trading_bot import TradingBot
        from instruments import get_instrument
        from risk_manager import RiskConfig, RiskManager

        state_path = tmp_path / "state.json"
        state_path.write_text(json.dumps({
            "version": 999,
            "risk_state": {"trading_date": "2026-01-01", "daily_pnl": -999, "trades_today": 99, "trades": []},
        }))
        bot = TradingBot(
            username="u", api_key="k", account_id=999,
            contract_id="CON.F.US.MNQ.M26", state_path=state_path,
        )
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument("MNQ"))
        bot._load_persisted_state()
        # state should be untouched (fresh)
        assert bot.risk.state.daily_pnl == 0.0
        assert bot.risk.state.trades_today == 0
