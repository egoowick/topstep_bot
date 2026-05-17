import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from models import Candle, CandleDirection, Position, Signal
from topstep import Account, Order, OrderSide, OrderStatus, OrderType, PositionType
from topstep import Position as BrokerPosition
from trading_bot import (
    TradingBot,
    _floor_to_period,
    aggregate_tick,
)


CONTRACT = "CON.F.US.MNQ.M26"


def _new_deque():
    return deque(maxlen=200)


def _broker_order(
    order_id: int = 1,
    status: OrderStatus = OrderStatus.OPEN,
    side: OrderSide = OrderSide.BUY,
    size: int = 1,
    fill_volume: int = 0,
    filled_price: float | None = None,
) -> Order:
    return Order.model_validate({
        "id": order_id,
        "accountId": 999,
        "contractId": CONTRACT,
        "symbolId": "F.US.MNQ",
        "creationTimestamp": "2026-01-15T10:00:00Z",
        "updateTimestamp": "2026-01-15T10:00:01Z",
        "status": status.value,
        "type": OrderType.LIMIT.value,
        "side": side.value,
        "size": size,
        "fillVolume": fill_volume,
        "filledPrice": filled_price,
    })


def _broker_position(size: int = 1, ptype: PositionType = PositionType.LONG, avg: float = 20000.0) -> BrokerPosition:
    return BrokerPosition.model_validate({
        "id": 1,
        "accountId": 999,
        "contractId": CONTRACT,
        "creationTimestamp": "2026-01-15T10:00:01Z",
        "type": ptype.value,
        "size": size,
        "averagePrice": avg,
    })


def _make_bot() -> TradingBot:
    return TradingBot(username="u", api_key="k", account_id=999, contract_id=CONTRACT)


# ---------------------------------------------------------------------------
# Phase 1 regression tests (pre-existing logic that should still pass)
# ---------------------------------------------------------------------------

class TestFloorToPeriod:
    def test_minute_floor_naive(self):
        ts = datetime(2026, 1, 15, 9, 30, 47)
        assert _floor_to_period(ts, 60) == datetime(2026, 1, 15, 9, 30, 0)

    def test_five_minute_floor(self):
        ts = datetime(2026, 1, 15, 9, 33, 47)
        assert _floor_to_period(ts, 300) == datetime(2026, 1, 15, 9, 30, 0)

    def test_hour_floor(self):
        ts = datetime(2026, 1, 15, 9, 30, 47)
        assert _floor_to_period(ts, 3600) == datetime(2026, 1, 15, 9, 0, 0)

    def test_aware_datetime_preserves_tz(self):
        ts = datetime(2026, 1, 15, 9, 30, 47, tzinfo=timezone.utc)
        floored = _floor_to_period(ts, 60)
        assert floored.tzinfo == timezone.utc


class TestAggregateTick:
    def test_first_tick_creates_candle(self):
        cs = _new_deque()
        aggregate_tick(cs, 100.0, 1.5, datetime(2026, 1, 15, 9, 30, 15))
        assert len(cs) == 1
        assert cs[0].open == cs[0].high == cs[0].low == cs[0].close == 100.0
        assert cs[0].volume == 1.5

    def test_gap_of_hours_does_not_merge_same_minute(self):
        cs = _new_deque()
        aggregate_tick(cs, 100.0, 1.0, datetime(2026, 1, 15, 9, 30, 5))
        aggregate_tick(cs, 200.0, 2.0, datetime(2026, 1, 15, 10, 30, 5))
        assert len(cs) == 2
        assert cs[0].close == 100.0
        assert cs[1].open == 200.0


# ---------------------------------------------------------------------------
# P2.12 — constructor validation
# ---------------------------------------------------------------------------

class TestConstructorValidation:
    def test_missing_contract_id(self):
        with pytest.raises(ValueError, match="contract_id is required"):
            TradingBot(username="u", api_key="k", account_id=1, contract_id="")

    def test_unknown_instrument(self):
        with pytest.raises(KeyError, match="Unknown instrument"):
            TradingBot(username="u", api_key="k", account_id=1, contract_id="CON.F.US.XXX.M26")


# ---------------------------------------------------------------------------
# P2.10 — BrokerState updates from callbacks
# ---------------------------------------------------------------------------

class TestOrderCallback:
    def test_updates_broker_state(self):
        bot = _make_bot()
        order = _broker_order(order_id=42, status=OrderStatus.OPEN)
        bot._handle_order_update(order)
        assert bot.broker_state.orders[42] is order

    def test_overwrites_with_latest(self):
        bot = _make_bot()
        bot._handle_order_update(_broker_order(order_id=42, status=OrderStatus.OPEN))
        bot._handle_order_update(_broker_order(order_id=42, status=OrderStatus.FILLED, fill_volume=1, filled_price=20000.0))
        latest = bot.broker_state.orders[42]
        assert latest.status == OrderStatus.FILLED
        assert latest.filled_price == 20000.0


class TestPositionCallback:
    def test_open_position_added(self):
        bot = _make_bot()
        bot._handle_position_update(_broker_position(size=1, ptype=PositionType.LONG, avg=20000.5))
        assert CONTRACT in bot.broker_state.positions
        assert bot.broker_state.positions[CONTRACT].size == 1

    def test_close_removes_from_state(self):
        bot = _make_bot()
        bot._handle_position_update(_broker_position(size=1))
        bot._handle_position_update(_broker_position(size=0))
        assert CONTRACT not in bot.broker_state.positions

    def test_close_clears_local_position_and_records_trade(self):
        bot = _make_bot()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        bot.last_price = 20010.0
        bot.position = Position(
            entry_price=20000.0,
            direction=CandleDirection.BULLISH,
            size=1,
            stop_loss=19990.0,
            target=20020.0,
            opened_at=datetime(2026, 1, 15, 9, 30),
        )
        # Strategy has reset_state attr
        bot.strategy = MagicMock()

        bot._handle_position_update(_broker_position(size=0))

        assert bot.position is None
        # MNQ: 10 pt × $2/pt = $20 pnl
        assert bot.risk.state.trades_today == 1
        assert bot.risk.state.daily_pnl == pytest.approx(20.0)
        assert bot.risk.state.trades[0].outcome == "target_hit"
        bot.strategy.reset_state.assert_called_once()


# ---------------------------------------------------------------------------
# P2.10 — fill-driven entry flow
# ---------------------------------------------------------------------------

def _make_signal(direction=CandleDirection.BULLISH):
    return Signal(
        timestamp=datetime(2026, 1, 15, 9, 30),
        direction=direction,
        entry_price=20000.0,
        stop_loss=19990.0,
        target=20020.0,
        r_r_ratio=2.0,
        confidence=0.8,
        components={},
    )


class TestWaitForTerminal:
    @pytest.mark.asyncio
    async def test_returns_when_terminal_already_present(self):
        bot = _make_bot()
        bot.broker_state.orders[1] = _broker_order(order_id=1, status=OrderStatus.FILLED, fill_volume=1, filled_price=20000.0)
        order = await bot._wait_for_terminal(1, timeout=0.5)
        assert order is not None
        assert order.status == OrderStatus.FILLED

    @pytest.mark.asyncio
    async def test_returns_when_terminal_arrives(self):
        bot = _make_bot()
        async def deliver():
            await asyncio.sleep(0.05)
            bot.broker_state.orders[7] = _broker_order(order_id=7, status=OrderStatus.FILLED, fill_volume=1, filled_price=20000.0)
        asyncio.create_task(deliver())
        order = await bot._wait_for_terminal(7, timeout=1.0)
        assert order is not None
        assert order.status == OrderStatus.FILLED

    @pytest.mark.asyncio
    async def test_returns_none_on_timeout(self):
        bot = _make_bot()
        order = await bot._wait_for_terminal(999, timeout=0.2)
        assert order is None


class TestEnterPosition:
    @pytest.mark.asyncio
    async def test_happy_path_creates_local_position(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        bot.broker.place_bracket_order = AsyncMock(return_value=100)

        async def simulate_fill():
            await asyncio.sleep(0.05)
            bot._handle_position_update(_broker_position(size=1, avg=20000.25))
            bot._handle_order_update(_broker_order(
                order_id=100, status=OrderStatus.FILLED, fill_volume=1, filled_price=20000.25,
            ))

        asyncio.create_task(simulate_fill())
        await bot._enter_position("buy", 1, _make_signal())

        assert bot.position is not None
        assert bot.position.entry_price == 20000.25
        assert bot.position.size == 1
        assert bot.position.direction == CandleDirection.BULLISH

    @pytest.mark.asyncio
    async def test_no_position_on_rejected_order(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        bot.broker.place_bracket_order = AsyncMock(return_value=200)

        async def simulate_reject():
            await asyncio.sleep(0.05)
            bot._handle_order_update(_broker_order(order_id=200, status=OrderStatus.REJECTED))

        asyncio.create_task(simulate_reject())
        await bot._enter_position("buy", 1, _make_signal())

        assert bot.position is None

    @pytest.mark.asyncio
    async def test_cancels_on_fill_timeout(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        bot.broker.place_bracket_order = AsyncMock(return_value=300)
        bot.broker.cancel_order = AsyncMock()

        import trading_bot
        original_timeout = trading_bot.ENTRY_FILL_TIMEOUT_SECONDS
        trading_bot.ENTRY_FILL_TIMEOUT_SECONDS = 0.2
        try:
            await bot._enter_position("sell", 1, _make_signal(direction=CandleDirection.BEARISH))
        finally:
            trading_bot.ENTRY_FILL_TIMEOUT_SECONDS = original_timeout

        bot.broker.cancel_order.assert_awaited_once_with(300)
        assert bot.position is None

    @pytest.mark.asyncio
    async def test_handles_place_order_exception(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        bot.broker.place_bracket_order = AsyncMock(side_effect=RuntimeError("broker down"))

        await bot._enter_position("buy", 1, _make_signal())
        assert bot.position is None


class TestProcessCandle:
    @pytest.mark.asyncio
    async def test_skips_when_position_held(self):
        bot = _make_bot()
        bot.position = Position(
            entry_price=20000.0, direction=CandleDirection.BULLISH, size=1,
            stop_loss=19990.0, target=20020.0, opened_at=datetime(2026, 1, 15, 9, 30),
        )
        bot.strategy = MagicMock()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        for i in range(15):
            bot.candles.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i),
                open=100, high=101, low=99, close=100,
            ))
        await bot._process_candle()
        bot.strategy.on_candle.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_entry_in_flight(self):
        bot = _make_bot()
        bot._entry_in_flight = True
        bot.strategy = MagicMock()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        for i in range(15):
            bot.candles.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i),
                open=100, high=101, low=99, close=100,
            ))
        await bot._process_candle()
        bot.strategy.on_candle.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_reset_strategy_state_between_buy_and_sell_passes(self):
        """Regression: state must persist across passes/bars so multi-bar setups
        (e.g. A+: sweep on bar N → reclaim on bar N+5) can form. reset_state is
        only invoked on position close (verified separately)."""
        bot = _make_bot()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        bot.broker._user_connected = True
        bot.broker._market_connected = True

        strategy = MagicMock()
        strategy.reset_state = MagicMock()
        strategy.on_candle = MagicMock(return_value=None)
        bot.strategy = strategy
        for i in range(15):
            bot.candles.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i),
                open=100, high=101, low=99, close=100,
            ))
        await bot._process_candle()
        # both directions called, no resets between them
        assert strategy.on_candle.call_count == 2
        strategy.reset_state.assert_not_called()


# ---------------------------------------------------------------------------
# Metrics regression
# ---------------------------------------------------------------------------

class TestPrintMetrics:
    def test_no_position_no_crash(self, capsys):
        bot = _make_bot()
        bot._print_metrics()
        captured = capsys.readouterr()
        assert "BOT METRICS" in captured.out

    def test_with_position_no_crash(self, capsys):
        bot = _make_bot()
        bot.position = Position(
            entry_price=20000.0,
            direction=CandleDirection.BULLISH,
            size=1,
            stop_loss=19990.0,
            target=20020.0,
            opened_at=datetime(2026, 1, 15, 9, 30),
        )
        bot.last_price = 20005.50
        bot._print_metrics()
        captured = capsys.readouterr()
        assert "20005.50" in captured.out
        assert "(+5.50)" in captured.out
        # MNQ point_value=$2 → 5.5 pt × 1 contract × $2 = $11.00
        assert "$11.00" in captured.out


class TestPreExistingPositionGuard:
    """Phase 2 review fix: do not open a second position when broker already has one."""

    @pytest.mark.asyncio
    async def test_skips_when_broker_has_position_on_same_contract(self):
        bot = _make_bot()
        bot.strategy = MagicMock()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        for i in range(15):
            bot.candles.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i),
                open=100, high=101, low=99, close=100,
            ))
        # Broker reports we already have a position (eg. left over from prior run)
        bot._handle_position_update(_broker_position(size=1, avg=20000.0))
        assert bot.position is None  # but broker_state has it

        await bot._process_candle()
        bot.strategy.on_candle.assert_not_called()


class TestAccountUpdate:
    def _account(self, account_id: int, balance: float) -> Account:
        return Account.model_validate({
            "id": account_id, "name": "Eval-1", "balance": balance,
            "canTrade": True, "isVisible": True,
        })

    def test_updates_broker_state_balance(self):
        bot = _make_bot()
        bot.broker_state.account_balance = 10000.0
        bot._handle_account_update(self._account(999, 15500.75))
        assert bot.broker_state.account_balance == 15500.75

    def test_ignores_other_account(self):
        bot = _make_bot()  # account_id=999
        bot.broker_state.account_balance = 10000.0
        bot._handle_account_update(self._account(account_id=1234, balance=99999.0))
        assert bot.broker_state.account_balance == 10000.0

    def test_no_log_when_balance_unchanged(self, caplog):
        bot = _make_bot()
        bot.broker_state.account_balance = 10000.0
        with caplog.at_level("INFO"):
            bot._handle_account_update(self._account(999, 10000.0))
        assert not any("Account balance updated" in r.message for r in caplog.records)


class TestSmokeRiskProfile:
    def test_smoke_config_constants(self):
        from trading_bot import SMOKE_RISK_CONFIG
        assert SMOKE_RISK_CONFIG.max_position_size == 1
        assert SMOKE_RISK_CONFIG.max_daily_loss == 500.0
        assert SMOKE_RISK_CONFIG.max_trades_per_day == 2

    def test_tradingbot_accepts_risk_config(self):
        from trading_bot import SMOKE_RISK_CONFIG
        bot = TradingBot(
            username="u", api_key="k", account_id=999,
            contract_id=CONTRACT,
            risk_config=SMOKE_RISK_CONFIG,
        )
        assert bot.risk_config is SMOKE_RISK_CONFIG

    def test_smoke_sizing_caps_at_one_contract(self):
        """With smoke profile, even a huge balance + tiny stop should not exceed 1 contract."""
        from instruments import get_instrument
        from risk_manager import RiskManager
        from trading_bot import SMOKE_RISK_CONFIG
        rm = RiskManager(SMOKE_RISK_CONFIG, instrument=get_instrument("ENQ"))
        sig = Signal(
            timestamp=datetime(2026, 1, 15, 9, 30),
            direction=CandleDirection.BULLISH,
            entry_price=20000.0, stop_loss=19995.0, target=20010.0,
            r_r_ratio=2.0, confidence=0.8, components={},
        )
        # 5pt stop on ENQ = $100 risk per contract. Budget min($300, 1M*0.002)=$300
        # → 3 contracts uncapped. SMOKE caps to 1.
        size = rm.calculate_position_size(sig, account_balance=1_000_000)
        assert size == 1


class TestStopCancelsBackgroundTasks:
    @pytest.mark.asyncio
    async def test_pending_tasks_cancelled_immediately(self):
        bot = _make_bot()

        async def never_returns():
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise

        t1 = asyncio.create_task(never_returns())
        t2 = asyncio.create_task(never_returns())
        bot._background_tasks = [t1, t2]

        # mock broker so stop() doesn't try a real network close
        bot.broker = MagicMock()
        bot.broker.close = AsyncMock()
        bot.running = True

        await asyncio.wait_for(bot.stop(), timeout=2.0)

        assert t1.cancelled() or t1.done()
        assert t2.cancelled() or t2.done()
        assert bot._background_tasks == []


class TestEntryBlockedWhenDisconnected:
    @pytest.mark.asyncio
    async def test_no_entry_when_broker_disconnected(self):
        bot = _make_bot()
        bot.strategy = MagicMock()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        for i in range(15):
            bot.candles.append(Candle(
                timestamp=datetime(2026, 1, 15, 9, 30) + timedelta(minutes=i),
                open=100, high=101, low=99, close=100,
            ))
        # bot.broker.is_connected defaults to False
        assert bot.broker.is_connected is False
        await bot._process_candle()
        bot.strategy.on_candle.assert_not_called()


class TestResyncState:
    @pytest.mark.asyncio
    async def test_refreshes_positions_and_orders(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        fresh_position = _broker_position(size=2, avg=20005.0)
        fresh_order = _broker_order(order_id=77, status=OrderStatus.OPEN)
        bot.broker.get_open_positions = AsyncMock(return_value=[fresh_position])
        bot.broker.get_open_orders = AsyncMock(return_value=[fresh_order])

        await bot._resync_state()

        assert bot.broker_state.positions[CONTRACT] is fresh_position
        assert bot.broker_state.orders[77] is fresh_order

    @pytest.mark.asyncio
    async def test_records_trade_when_local_position_gone_from_broker(self):
        bot = _make_bot()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))

        # local position exists, broker has nothing
        bot.position = Position(
            entry_price=20000.0, direction=CandleDirection.BULLISH, size=1,
            stop_loss=19990.0, target=20020.0, opened_at=datetime(2026, 1, 15, 9, 30),
        )
        bot.last_price = 20010.0
        bot.strategy = MagicMock()

        bot.broker = MagicMock()
        bot.broker.get_open_positions = AsyncMock(return_value=[])  # broker says no positions
        bot.broker.get_open_orders = AsyncMock(return_value=[])
        bot.broker.instrument = get_instrument(CONTRACT)

        await bot._resync_state()

        assert bot.position is None
        assert bot.risk.state.trades_today == 1
        # MNQ 10pt × $2 = $20 — trade was a winner
        assert bot.risk.state.daily_pnl == pytest.approx(20.0)

    @pytest.mark.asyncio
    async def test_no_trade_recorded_when_local_position_still_at_broker(self):
        bot = _make_bot()
        from risk_manager import RiskConfig, RiskManager
        from instruments import get_instrument
        bot.risk = RiskManager(RiskConfig(), instrument=get_instrument(CONTRACT))
        bot.position = Position(
            entry_price=20000.0, direction=CandleDirection.BULLISH, size=1,
            stop_loss=19990.0, target=20020.0, opened_at=datetime(2026, 1, 15, 9, 30),
        )

        bot.broker = MagicMock()
        bot.broker.get_open_positions = AsyncMock(return_value=[_broker_position(size=1, avg=20000.0)])
        bot.broker.get_open_orders = AsyncMock(return_value=[])

        await bot._resync_state()

        assert bot.position is not None
        assert bot.risk.state.trades_today == 0

    @pytest.mark.asyncio
    async def test_handles_position_fetch_failure(self):
        bot = _make_bot()
        bot.broker = MagicMock()
        bot.broker.get_open_positions = AsyncMock(side_effect=RuntimeError("api down"))

        # should not raise
        await bot._resync_state()
