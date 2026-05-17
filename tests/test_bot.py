from unittest.mock import AsyncMock, MagicMock

import pytest

from bot import TopstepBroker, _extract_payload, _parse_market_tick
from topstep import (
    Account,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    PlaceOrderRequest,
    Position,
    PositionType,
)


SAMPLE_ORDER_DICT = {
    "id": 12345,
    "accountId": 999,
    "contractId": "CON.F.US.MNQ.M26",
    "symbolId": "F.US.MNQ",
    "creationTimestamp": "2026-01-15T10:00:00Z",
    "updateTimestamp": "2026-01-15T10:00:01Z",
    "status": OrderStatus.FILLED.value,
    "type": OrderType.MARKET.value,
    "side": OrderSide.BUY.value,
    "size": 1,
    "filledPrice": 20000.50,
    "fillVolume": 1,
}

SAMPLE_POSITION_DICT = {
    "id": 555,
    "accountId": 999,
    "contractId": "CON.F.US.MNQ.M26",
    "creationTimestamp": "2026-01-15T10:00:01Z",
    "type": PositionType.LONG.value,
    "size": 1,
    "averagePrice": 20000.50,
}


def _make_broker():
    return TopstepBroker(
        username="user@example.com",
        api_key="abc",
        account_id=999,
        contract_id="CON.F.US.MNQ.M26",
    )


class TestInit:
    def test_account_id_coerced_to_int(self):
        b = TopstepBroker(username="u", api_key="k", account_id="123", contract_id="CON.F.US.MNQ.M26")
        assert b.account_id == 123
        assert isinstance(b.account_id, int)

    def test_account_id_invalid_raises(self):
        with pytest.raises(ValueError, match="integer-like"):
            TopstepBroker(username="u", api_key="k", account_id="not-a-number", contract_id="CON.F.US.MNQ.M26")

    def test_missing_username(self):
        with pytest.raises(ValueError, match="required"):
            TopstepBroker(username="", api_key="k", account_id=1, contract_id="CON.F.US.MNQ.M26")

    def test_missing_contract(self):
        with pytest.raises(ValueError, match="contract_id is required"):
            TopstepBroker(username="u", api_key="k", account_id=1, contract_id="")

    def test_unknown_instrument_raises(self):
        with pytest.raises(KeyError, match="Unknown instrument"):
            TopstepBroker(username="u", api_key="k", account_id=1, contract_id="CON.F.US.XXX.M26")

    def test_instrument_resolved_from_contract_id(self):
        b = _make_broker()
        assert b.instrument.symbol == "MNQ"
        assert b.instrument.tick_size == 0.25


class TestPriceToTicks:
    def test_mnq_one_point(self):
        b = _make_broker()
        # MNQ tick=0.25; 1 point = 4 ticks
        assert b._price_to_ticks(20000.00, 20001.00) == 4

    def test_mnq_rounds_to_nearest(self):
        b = _make_broker()
        # 0.4 points = 1.6 ticks → rounds to 2
        assert b._price_to_ticks(20000.00, 20000.40) == 2

    def test_direction_agnostic(self):
        b = _make_broker()
        assert b._price_to_ticks(20000.0, 19990.0) == 40
        assert b._price_to_ticks(19990.0, 20000.0) == 40


class TestExtractPayload:
    def test_bare_dict(self):
        assert _extract_payload(({"id": 1, "accountId": 2},)) == {"id": 1, "accountId": 2}

    def test_wrapped_in_action(self):
        wrapped = {"action": "Insert", "data": {"id": 1, "accountId": 2}}
        assert _extract_payload((wrapped,)) == {"id": 1, "accountId": 2}

    def test_action_plus_data_as_separate_args(self):
        assert _extract_payload(("Insert", {"id": 1, "accountId": 2})) == {"id": 1, "accountId": 2}

    def test_none_when_no_dict(self):
        assert _extract_payload(("just", "strings")) is None
        assert _extract_payload(()) is None


class TestParseMarketTick:
    def test_dict_with_price(self):
        price, vol = _parse_market_tick(({"price": 20000.25, "volume": 3},))
        assert price == 20000.25
        assert vol == 3.0

    def test_dict_with_last_alias(self):
        price, vol = _parse_market_tick(({"last": 20000.5, "volume": 1},))
        assert price == 20000.5

    def test_tuple_with_contract_id_then_dict(self):
        price, vol = _parse_market_tick(("CON.F.US.MNQ.M26", {"price": 20000.0, "volume": 5}))
        assert price == 20000.0
        assert vol == 5.0

    def test_no_price_returns_none(self):
        price, vol = _parse_market_tick(({"volume": 5},))
        assert price is None

    def test_object_with_attrs(self):
        class Tick:
            price = 20001.0
            volume = 2
        price, vol = _parse_market_tick((Tick(),))
        assert price == 20001.0
        assert vol == 2.0


class TestDispatchOrder:
    def test_typed_callback_receives_parsed_order(self):
        b = _make_broker()
        received = []
        b.on_order(received.append)
        b._dispatch_order({"action": "Update", "data": SAMPLE_ORDER_DICT})
        assert len(received) == 1
        assert isinstance(received[0], Order)
        assert received[0].id == 12345
        assert received[0].status == OrderStatus.FILLED
        assert received[0].filled_price == 20000.50

    def test_no_callback_means_silent(self):
        b = _make_broker()
        # should not raise
        b._dispatch_order(SAMPLE_ORDER_DICT)

    def test_malformed_payload_logged_not_raised(self, caplog):
        b = _make_broker()
        received = []
        b.on_order(received.append)
        b._dispatch_order({"id": "not-an-int"})
        assert received == []


class TestDispatchPosition:
    def test_typed_callback_receives_parsed_position(self):
        b = _make_broker()
        received = []
        b.on_position(received.append)
        b._dispatch_position({"action": "Insert", "data": SAMPLE_POSITION_DICT})
        assert len(received) == 1
        assert isinstance(received[0], Position)
        assert received[0].type == PositionType.LONG
        assert received[0].average_price == 20000.50


class TestDispatchAccount:
    SAMPLE_ACCOUNT_DICT = {
        "id": 999,
        "name": "Eval-1",
        "balance": 50125.75,
        "canTrade": True,
        "isVisible": True,
    }

    def test_typed_callback_receives_parsed_account(self):
        b = _make_broker()
        received = []
        b.on_account(received.append)
        b._dispatch_account({"action": "Update", "data": self.SAMPLE_ACCOUNT_DICT})
        assert len(received) == 1
        assert isinstance(received[0], Account)
        assert received[0].id == 999
        assert received[0].balance == 50125.75

    def test_no_callback_silent(self):
        b = _make_broker()
        b._dispatch_account(self.SAMPLE_ACCOUNT_DICT)  # no raise

    def test_malformed_payload_logged_not_raised(self):
        b = _make_broker()
        received = []
        b.on_account(received.append)
        b._dispatch_account({"id": "not-an-int"})
        assert received == []


class TestPlaceBracketOrder:
    @pytest.mark.asyncio
    async def test_builds_correct_request(self):
        b = _make_broker()
        b._client = MagicMock()
        b._client.orders.place = AsyncMock(return_value=42)

        order_id = await b.place_bracket_order(
            side="BUY",
            size=2,
            stop_loss_price=19990.0,
            take_profit_price=20020.0,
            entry_type="LIMIT",
            entry_price=20000.0,
        )
        assert order_id == 42

        b._client.orders.place.assert_awaited_once()
        req: PlaceOrderRequest = b._client.orders.place.call_args.args[0]
        assert req.account_id == 999
        assert req.contract_id == "CON.F.US.MNQ.M26"
        assert req.type == OrderType.LIMIT
        assert req.side == OrderSide.BUY
        assert req.size == 2
        assert req.limit_price == 20000.0
        # MNQ tick 0.25: 10pt stop = 40 ticks, 20pt target = 80 ticks
        assert req.stop_loss_bracket.ticks == 40
        assert req.take_profit_bracket.ticks == 80
        assert req.stop_loss_bracket.type == int(OrderType.STOP)
        assert req.take_profit_bracket.type == int(OrderType.LIMIT)

    @pytest.mark.asyncio
    async def test_market_order_without_limit_price(self):
        b = _make_broker()
        b._client = MagicMock()
        b._client.orders.place = AsyncMock(return_value=1)

        await b.place_bracket_order(
            side="SELL",
            size=1,
            stop_loss_price=20010.0,
            take_profit_price=19990.0,
            entry_type="MARKET",
            entry_price=20000.0,
        )
        req: PlaceOrderRequest = b._client.orders.place.call_args.args[0]
        assert req.type == OrderType.MARKET
        assert req.limit_price is None
        assert req.side == OrderSide.SELL
        assert req.stop_loss_bracket.ticks == 40
        assert req.take_profit_bracket.ticks == 40

    @pytest.mark.asyncio
    async def test_zero_size_rejected(self):
        b = _make_broker()
        with pytest.raises(ValueError, match="positive"):
            await b.place_bracket_order(
                side="BUY", size=0,
                stop_loss_price=19990, take_profit_price=20020,
                entry_type="LIMIT", entry_price=20000,
            )

    @pytest.mark.asyncio
    async def test_unknown_side_rejected(self):
        b = _make_broker()
        with pytest.raises(ValueError, match="BUY or SELL"):
            await b.place_bracket_order(
                side="LONG", size=1,
                stop_loss_price=19990, take_profit_price=20020,
                entry_type="LIMIT", entry_price=20000,
            )

    @pytest.mark.asyncio
    async def test_limit_requires_entry_price(self):
        b = _make_broker()
        with pytest.raises(ValueError, match="LIMIT orders require"):
            await b.place_bracket_order(
                side="BUY", size=1,
                stop_loss_price=19990, take_profit_price=20020,
                entry_type="LIMIT", entry_price=None,
            )

    @pytest.mark.asyncio
    async def test_zero_stop_distance_rejected(self):
        b = _make_broker()
        with pytest.raises(ValueError, match="stop_loss_price must differ"):
            await b.place_bracket_order(
                side="BUY", size=1,
                stop_loss_price=20000.0, take_profit_price=20020.0,
                entry_type="LIMIT", entry_price=20000.0,
            )


class TestBrokerClose:
    @pytest.mark.asyncio
    async def test_close_uses_sdk_close_not_aclose(self):
        """Regression: previously called self._client.aclose() which doesn't exist on TopstepClient."""
        b = _make_broker()
        b._client = MagicMock()
        b._client.user.stop = AsyncMock()
        b._client.market.stop = AsyncMock()
        b._client.close = AsyncMock()
        # ensure there's no aclose so any reference to it would fail
        del b._client.aclose
        await b.close()
        b._client.close.assert_awaited_once()


class TestConnectionState:
    def test_initial_disconnected(self):
        b = _make_broker()
        assert b.is_connected is False

    @pytest.mark.asyncio
    async def test_initial_user_open_does_not_fire_reconnect(self):
        b = _make_broker()
        callback = AsyncMock()
        b.on_user_reconnect(callback)
        await b._handle_user_open()
        callback.assert_not_called()
        assert b._user_connected is True

    @pytest.mark.asyncio
    async def test_second_user_open_fires_reconnect(self):
        b = _make_broker()
        callback = AsyncMock()
        b.on_user_reconnect(callback)
        await b._handle_user_open()      # initial
        b._handle_user_close()
        await b._handle_user_open()      # reconnect
        callback.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sync_reconnect_callback_supported(self):
        b = _make_broker()
        calls = []
        b.on_user_reconnect(lambda: calls.append("called"))
        await b._handle_user_open()
        await b._handle_user_open()
        assert calls == ["called"]

    @pytest.mark.asyncio
    async def test_market_reconnect_independent(self):
        b = _make_broker()
        m_cb = AsyncMock()
        u_cb = AsyncMock()
        b.on_market_reconnect(m_cb)
        b.on_user_reconnect(u_cb)
        await b._handle_market_open()
        await b._handle_market_open()
        m_cb.assert_awaited_once()
        u_cb.assert_not_called()

    @pytest.mark.asyncio
    async def test_is_connected_requires_both_hubs(self):
        b = _make_broker()
        await b._handle_user_open()
        assert b.is_connected is False
        await b._handle_market_open()
        assert b.is_connected is True
        b._handle_user_close()
        assert b.is_connected is False

    @pytest.mark.asyncio
    async def test_callback_exception_swallowed(self):
        b = _make_broker()
        b.on_user_reconnect(MagicMock(side_effect=RuntimeError("boom")))
        await b._handle_user_open()  # initial
        # should not raise
        await b._handle_user_open()
